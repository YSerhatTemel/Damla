"""Ensemble Kalman Filter for one field zone (state + parameter estimation).

State vector of each member::

    x = [Dr, Dsub, kc_mult, bias]

* ``Dr``, ``Dsub`` - root-zone and subsoil depletion [mm]
* ``kc_mult`` - field-specific multiplier on the FAO Kc curve (learned from
  how fast the soil dries)
* ``bias`` - additive offset of the probe readings relative to the nominal
  field capacity (absorbs both soil variability and probe calibration error)

The forecast step propagates every member through the same water-balance
equations the field model uses (``damla.agro.water_balance.step_ensemble``)
with perturbed forcing.  The analysis step is the stochastic EnKF with
perturbed observations (Evensen, 2003).  Probe readings that fall outside a
4-sigma innovation gate are rejected and reported as anomalies.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from ..agro.crop import Crop
from ..agro.soil import Soil
from ..agro.water_balance import EnsembleForcing, GroundwaterParams, limit, step_ensemble
from ..sim.sensors import ProbeReading


@dataclass
class EnKFConfig:
    members: int = 48
    obs_sd: float = 0.016  # probe noise + representativeness [m3/m3]
    et0_noise: float = 0.10
    irr_noise: float = 0.05
    state_noise: float = 1.0  # mm/day
    kc_walk: float = 0.004
    bias_walk: float = 0.0006
    gate_sigma: float = 4.0
    kc_prior_sd: float = 0.08
    bias_prior_sd: float = 0.02
    init_frac_sd: float = 0.15  # prior uncertainty of the initial depletion, fraction of TAW


@dataclass
class AnalysisInfo:
    used: int = 0
    rejected: list = field(default_factory=list)  # depths of rejected probes
    innovation: list = field(default_factory=list)


# Ensemble statistics.  Same result, bit for bit, as x.mean() and x.std(ddof=1) without the per-call overhead
# of those methods, which is several times the arithmetic for ~50 members.

def mean(x: np.ndarray) -> float:
    return float(np.add.reduce(x) / x.shape[0])


def mean_sd(x: np.ndarray) -> tuple[float, float]:
    m = mean(x)
    dev = x - m
    return m, float(np.sqrt(np.add.reduce(dev * dev) / (x.shape[0] - 1)))


class ZoneEnKF:
    def __init__(self, soil: Soil, crop: Crop, gw: GroundwaterParams, zs: float, *, das0: int, dr0: float,
                 dsub0: float, config: EnKFConfig | None = None, seed: int = 0):
        self.soil, self.crop, self.gw, self.zs = soil, crop, gw, zs
        self.cfg = config or EnKFConfig()
        self.rng = np.random.default_rng([seed, 99])
        n = self.cfg.members
        self.zr = crop.root_depth(das0)
        taw, taw_sub = soil.taw(self.zr), soil.taw(zs - self.zr)
        sd = self.cfg.init_frac_sd
        self.dr = np.clip(dr0 + sd * taw * self.rng.standard_normal(n), 0, taw)
        self.dsub = np.clip(dsub0 + sd * taw_sub * self.rng.standard_normal(n), 0, taw_sub)
        self.kc = np.clip(1.0 + self.cfg.kc_prior_sd * self.rng.standard_normal(n), 0.6, 1.4)
        self.bias = self.cfg.bias_prior_sd * self.rng.standard_normal(n)
        self.last_info = AnalysisInfo()
        # ensemble means of the last forecast day
        self.last_perc = self.last_dp = self.last_cr = self.last_eta = self.last_etc = self.last_raw = 0.0
        self.last_taw = taw

    # --- forecast -------------------------------------------------------------
    def forecast(self, forcing: EnsembleForcing) -> None:
        c = self.cfg
        res = step_ensemble(self.dr, self.dsub, self.kc, self.zr, forcing, self.soil, self.crop, self.gw, self.zs,
                            rng=self.rng, et0_noise=c.et0_noise, irr_noise=c.irr_noise, state_noise=c.state_noise)
        self.dr, self.dsub, self.zr = res["dr"], res["dsub"], res["zr"]
        self.last_perc = mean(res["perc"])
        self.last_dp = mean(res["dp"])
        self.last_cr = mean(res["cr"])
        self.last_eta = mean(res["eta"])
        self.last_etc = mean(res["etc"])
        self.last_raw, self.last_taw = mean(res["raw"]), res["taw"]
        n = c.members
        self.kc = limit(self.kc + c.kc_walk * self.rng.standard_normal(n), 0.6, 1.4)
        self.bias = limit(self.bias + c.bias_walk * self.rng.standard_normal(n), -0.08, 0.08)

    # --- analysis -------------------------------------------------------------
    def _predict_obs(self, depths: np.ndarray) -> np.ndarray:
        """H(x): predicted probe readings for every member (N x m)."""
        theta_rz = self.soil.theta_fc + self.bias[:, None] - self.dr[:, None] / (1000.0 * self.zr)
        theta_sub = self.soil.theta_fc + self.bias[:, None] - self.dsub[:, None] / (1000.0 * max(self.zs - self.zr, 1e-6))
        in_rz = depths[None, :] < self.zr
        return np.where(in_rz, theta_rz, theta_sub)

    def analyze(self, readings: list[ProbeReading]) -> AnalysisInfo:
        info = self.last_info = AnalysisInfo()
        valid = [r for r in readings if r.value is not None]
        if not valid:
            return info
        depths = np.array([r.depth for r in valid])
        y = np.array([r.value for r in valid])
        hx = self._predict_obs(depths)
        n = hx.shape[0]
        r_var = self.cfg.obs_sd ** 2
        hx_mean = hx.mean(axis=0)
        dev = hx - hx_mean
        innov = y - hx_mean
        spread = np.sqrt(np.add.reduce(dev * dev, axis=0) / (n - 1) + r_var)
        keep = np.abs(innov) <= self.cfg.gate_sigma * spread
        info.rejected = depths[~keep].tolist()
        info.innovation = innov.tolist()
        if not keep.any():
            return info
        y, hx = y[keep], hx[:, keep]
        m = hx.shape[1]
        x = np.stack([self.dr, self.dsub, self.kc, self.bias], axis=1)
        xa = x - x.mean(axis=0)
        ya = hx - hx.mean(axis=0)
        pxy = xa.T @ ya / (n - 1)
        pyy = ya.T @ ya / (n - 1) + r_var * np.eye(m)
        gain = np.linalg.solve(pyy.T, pxy.T).T  # (4 x m)
        y_pert = y[None, :] + self.cfg.obs_sd * self.rng.standard_normal((n, m))
        x = x + (y_pert - hx) @ gain.T
        taw, taw_sub = self.soil.taw(self.zr), self.soil.taw(self.zs - self.zr)
        self.dr = limit(x[:, 0], 0.0, taw)
        self.dsub = limit(x[:, 1], 0.0, taw_sub)
        self.kc = limit(x[:, 2], 0.6, 1.4)
        self.bias = limit(x[:, 3], -0.08, 0.08)
        info.used = m
        return info

    # --- summaries ------------------------------------------------------------
    def summary(self) -> dict:
        (dr, dr_sd), (dsub, dsub_sd) = mean_sd(self.dr), mean_sd(self.dsub)
        (kc, kc_sd), (bias, bias_sd) = mean_sd(self.kc), mean_sd(self.bias)
        return {"dr": dr, "dr_sd": dr_sd, "dsub": dsub, "dsub_sd": dsub_sd, "kc_mult": kc, "kc_sd": kc_sd,
                "bias": bias, "bias_sd": bias_sd, "zr": float(self.zr)}


class SalinityTracker:
    """Deterministic twin-side salt balance driven by measured quantities."""

    def __init__(self, soil: Soil, zs: float, ece0: float, ec_iw: float, leach_eff: float = 0.8):
        self.soil, self.zs, self.ec_iw, self.leach_eff = soil, zs, ec_iw, leach_eff
        self.salt = ece0 * 1000.0 * zs * soil.theta_sat

    @property
    def ece(self) -> float:
        return self.salt / (1000.0 * self.zs * self.soil.theta_sat)

    def assimilate_sample(self, ece_measured: float, weight: float = 0.7) -> float:
        """Nudge the estimate towards a laboratory soil-salinity sample (saturation extract)."""
        target = ece_measured * 1000.0 * self.zs * self.soil.theta_sat
        self.salt += weight * (target - self.salt)
        return self.ece

    def update(self, infil_irr: float, cr: float, ec_gw: float, dp: float, dr: float, dsub: float) -> float:
        salt_in = infil_irr * self.ec_iw + cr * ec_gw
        water = 1000.0 * self.zs * self.soil.theta_fc - dr - dsub
        ec_sw = (self.salt + salt_in) / max(water + dp, 1.0)
        self.salt = max(0.0, self.salt + salt_in - dp * ec_sw * self.leach_eff)
        return self.ece
