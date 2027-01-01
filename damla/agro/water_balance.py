"""Daily soil water, salt and shallow groundwater balance for one field zone.

The root zone follows the FAO-56 single-coefficient water balance (Eq. 85):

    Dr,i = Dr,i-1 - (P - RO)i - Ii - CRi + ETc,adj,i + DPi

extended in three ways that matter in the Harran Plain:

1. **Two buckets.**  Below the growing root zone (depth Zr) a subsoil bucket
   reaches the maximum root depth Zs.  Roots that grow into the subsoil
   inherit its depletion, and percolation from the root zone first refills the
   subsoil before it recharges the groundwater.  This reproduces why farmers
   give a 226-323 mm pre-sowing irrigation to a dry profile.
2. **Salinity.**  Salt is tracked in the control volume 0..Zs.  Irrigation
   water and capillary rise bring salt in, deep percolation leaches it out.
   ECe reduces transpiration with the FAO-56 Eq. 91/92 stress coefficient.
3. **Shallow groundwater.**  Deep percolation raises the water table, which
   relaxes back towards a drained equilibrium depth.  A shallow water table
   feeds capillary rise of saline groundwater into the root zone.

The core update is written with NumPy so the same code advances a single
"true" zone and an ensemble of digital-twin members.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace

import numpy as np

from .crop import Crop
from .soil import Soil


@dataclass(frozen=True)
class IrrigationMethod:
    key: str
    label: str
    runoff_fraction: float  # tail-water runoff as a fraction of the gross depth
    loss_fraction: float  # evaporation, drift and distribution losses

    @property
    def efficiency(self) -> float:
        """Upper bound of application efficiency (no deep percolation)."""
        return 1.0 - self.runoff_fraction - self.loss_fraction


FURROW = IrrigationMethod("furrow", "Karık (geleneksel)", runoff_fraction=0.20, loss_fraction=0.03)
DRIP = IrrigationMethod("drip", "Damla sulama", runoff_fraction=0.0, loss_fraction=0.10)
METHODS = {"furrow": FURROW, "drip": DRIP}


@dataclass(frozen=True)
class GroundwaterParams:
    wt_eq: float = 3.0  # drained equilibrium depth [m]
    tau_days: float = 60.0  # relaxation time towards wt_eq [day]
    specific_yield: float = 0.10
    wt_min: float = 0.30
    wt_max: float = 6.0
    cr_max: float = 3.0  # capillary rise when the water table touches the root zone [mm/day]
    cr_decay: float = 2.0  # exponential decay with distance below the root zone [1/m]
    ec_gw0: float = 3.0  # regional groundwater salinity [dS/m]
    mix_mm: float = 1000.0  # water volume of the aquifer mixing layer [mm]
    tau_ec_days: float = 365.0


@dataclass(frozen=True)
class ZoneParams:
    """Physical parameters of one zone (true or nominal)."""

    soil: Soil
    kc_mult: float = 1.0  # field-specific multiplier on the FAO Kc curve
    ec_iw: float = 0.5  # irrigation water salinity [dS/m]
    leach_eff: float = 0.8  # leaching efficiency of percolating water
    zs: float = 1.2  # depth of the subsoil bucket / salinity control volume [m]
    area_ha: float = 5.0
    bypass: float = 0.0  # share of the infiltrated irrigation that runs past the root zone through cracks


@dataclass
class ZoneState:
    dr: float  # root-zone depletion [mm]
    dsub: float  # subsoil depletion [mm]
    salt: float  # salt store [dS/m x mm]
    wt: float  # water table depth [m]
    ec_gw: float  # groundwater salinity [dS/m]
    zr: float  # current root depth [m]

    def copy(self) -> "ZoneState":
        return replace(self)


def ece_from_salt(salt, soil: Soil, zs: float):
    """Saturation-extract EC [dS/m]: salt dissolved in the saturated control volume."""
    return salt / (1000.0 * zs * soil.theta_sat)


def salt_from_ece(ece: float, soil: Soil, zs: float) -> float:
    return ece * 1000.0 * zs * soil.theta_sat


def initial_state(params: ZoneParams, crop: Crop, das: int, *, dr_frac: float, dsub_frac: float,
                  ece: float, wt: float, ec_gw: float) -> ZoneState:
    zr = crop.root_depth(das)
    return ZoneState(
        dr=dr_frac * params.soil.taw(zr),
        dsub=dsub_frac * params.soil.taw(params.zs - zr),
        salt=salt_from_ece(ece, params.soil, params.zs),
        wt=wt, ec_gw=ec_gw, zr=zr,
    )


def regrow_roots(dr, dsub, zr_old, zr_new, zs):
    """Move depletion between buckets when the root depth changes (vectorised)."""
    dr = np.asarray(dr, dtype=float).copy()
    dsub = np.asarray(dsub, dtype=float).copy()
    if zr_new > zr_old:
        thick = zs - zr_old
        frac = (zr_new - zr_old) / thick if thick > 1e-9 else 0.0
        moved = dsub * frac
        dr += moved
        dsub -= moved
    elif zr_new < zr_old:
        frac = (zr_old - zr_new) / zr_old
        moved = dr * frac
        dr -= moved
        dsub += moved
    return dr, dsub


def limit(x, lo, hi):
    """``np.clip`` for the daily update, where its call overhead dominates (one zone or ~50 members)."""
    return np.minimum(np.maximum(x, lo), hi)


def capillary_rise(dr, raw, wt: float, zr: float, gw: GroundwaterParams):
    """Upward flux from a shallow water table [mm/day]; zero for a wet root zone."""
    dist = max(0.0, wt - zr)
    demand = limit(dr / np.maximum(raw, 1e-6), 0.0, 1.0)
    return gw.cr_max * np.exp(-gw.cr_decay * dist) * demand


def water_stress(dr, taw, p):
    """FAO-56 Eq. 84 soil-water stress coefficient Ks."""
    raw = p * taw
    ks = np.where(dr <= raw, 1.0, (taw - dr) / np.maximum((1.0 - p) * taw, 1e-9))
    return limit(ks, 0.0, 1.0)


def effective_rain(rain: float) -> float:
    """Rain minus surface runoff [mm]; heavy clay crusts after ~15 mm (assumption)."""
    return float(rain - 0.2 * max(0.0, rain - 15.0))


def step(state: ZoneState, params: ZoneParams, crop: Crop, gw: GroundwaterParams, *, das: int,
         et0: float, rain: float, gross_irrigation: float, method: IrrigationMethod,
         et_error: float = 0.0) -> tuple[ZoneState, dict]:
    """Advance one zone by one day.  Returns the new state and the day's fluxes."""
    soil = params.soil
    zr = crop.root_depth(das)
    dr, dsub = regrow_roots(state.dr, state.dsub, state.zr, zr, params.zs)
    dr, dsub = float(dr), float(dsub)

    in_season = crop.in_season(das)
    kc = crop.kc(das) * (params.kc_mult if in_season else 1.0)
    etc = max(0.0, kc * et0 * (1.0 + et_error))
    taw = soil.taw(zr)
    p = crop.depletion_fraction(etc)
    raw = p * taw

    p_eff = effective_rain(rain)
    ro_rain = rain - p_eff
    ro_irr = gross_irrigation * method.runoff_fraction
    loss_irr = gross_irrigation * method.loss_fraction
    infil_irr = gross_irrigation - ro_irr - loss_irr

    cr = float(capillary_rise(dr, raw, state.wt, zr, gw))
    cr = min(cr, etc)

    ece = float(ece_from_salt(state.salt, soil, params.zs))
    ks_w = float(water_stress(dr, taw, p))
    ks_s = crop.salinity_factor(ece) if in_season else 1.0
    ks = ks_w * ks_s
    eta = ks * etc

    perc = params.bypass * infil_irr
    dr_new = dr - p_eff - (infil_irr - perc) - cr + eta
    if dr_new < 0.0:
        perc -= dr_new
        dr_new = 0.0
    if dr_new > taw:
        eta -= dr_new - taw
        dr_new = taw

    to_sub = min(perc, dsub)
    dsub_new = dsub - to_sub
    dp = perc - to_sub  # recharge below the control volume

    # salt balance in the 0..Zs control volume
    salt_in = infil_irr * params.ec_iw + cr * state.ec_gw
    water_cv = 1000.0 * params.zs * soil.theta_fc - dr_new - dsub_new
    ec_sw = (state.salt + salt_in) / max(water_cv + dp, 1.0)
    salt_out = dp * ec_sw * params.leach_eff
    salt_new = max(0.0, state.salt + salt_in - salt_out)

    # shallow groundwater
    wt_new = state.wt - (dp - cr) / (1000.0 * gw.specific_yield) + (gw.wt_eq - state.wt) / gw.tau_days
    wt_new = min(gw.wt_max, max(gw.wt_min, wt_new))
    ec_leach = salt_out / dp if dp > 0 else 0.0
    ec_gw_new = (state.ec_gw * gw.mix_mm + dp * ec_leach) / (gw.mix_mm + dp)
    ec_gw_new += (gw.ec_gw0 - ec_gw_new) / gw.tau_ec_days

    new_state = ZoneState(dr=dr_new, dsub=dsub_new, salt=salt_new, wt=wt_new, ec_gw=ec_gw_new, zr=zr)
    fluxes = {
        "das": das, "zr": zr, "kc": kc, "et0": et0, "etc": etc, "eta": eta, "ks": ks, "ks_w": ks_w, "ks_s": ks_s,
        "taw": taw, "raw": raw, "p": p, "rain": rain, "p_eff": p_eff, "ro_rain": ro_rain,
        "gross_irr": gross_irrigation, "ro_irr": ro_irr, "loss_irr": loss_irr, "infil_irr": infil_irr,
        "cr": cr, "perc": perc, "dp": dp, "ece": float(ece_from_salt(salt_new, soil, params.zs)),
        "salt_in": salt_in, "salt_out": salt_out, "dr": dr_new, "dsub": dsub_new, "wt": wt_new,
        "ec_gw": ec_gw_new, "in_season": in_season,
    }
    return new_state, fluxes


# --- vectorised version for the digital twin ensemble -------------------------

@dataclass
class EnsembleForcing:
    """Inputs the twin knows for one day (measured, not true)."""

    das: int
    et0: float
    rain: float
    net_irrigation: float  # infiltrated depth estimated from the flow meter
    wt: float  # piezometer reading [m]
    ece: float  # twin's own salinity estimate [dS/m]


def step_ensemble(dr: np.ndarray, dsub: np.ndarray, kc_mult: np.ndarray, zr_old: float, forcing: EnsembleForcing,
                  soil: Soil, crop: Crop, gw: GroundwaterParams, zs: float, rng: np.random.Generator | None = None,
                  et0_noise: float = 0.0, irr_noise: float = 0.0, state_noise: float = 0.0) -> dict:
    """Propagate N ensemble members one day.  Returns arrays (dr, dsub, eta, etc, perc)."""
    n = dr.shape[0]
    zr = crop.root_depth(forcing.das)
    dr, dsub = regrow_roots(dr, dsub, zr_old, zr, zs)
    in_season = crop.in_season(forcing.das)
    kc = crop.kc(forcing.das) * (kc_mult if in_season else np.ones(n))
    et0 = forcing.et0 * (1.0 + (et0_noise * rng.standard_normal(n) if rng is not None and et0_noise else 0.0))
    etc = np.maximum(0.0, kc * et0)
    taw = soil.taw(zr)
    p = limit(crop.p_table + 0.04 * (5.0 - etc), 0.1, 0.8)
    raw = p * taw
    irr = forcing.net_irrigation * (1.0 + (irr_noise * rng.standard_normal(n) if rng is not None and irr_noise else 0.0))
    p_eff = effective_rain(forcing.rain)
    cr = np.minimum(capillary_rise(dr, raw, forcing.wt, zr, gw), etc)
    ks = water_stress(dr, taw, p) * (crop.salinity_factor(forcing.ece) if in_season else 1.0)
    eta = ks * etc
    dr_new = dr - p_eff - irr - cr + eta
    if rng is not None and state_noise:
        dr_new = dr_new + state_noise * rng.standard_normal(n)
    perc = np.maximum(0.0, -dr_new)
    dr_new = limit(dr_new, 0.0, taw)
    to_sub = np.minimum(perc, dsub)
    dsub_new = dsub - to_sub
    return {"dr": dr_new, "dsub": dsub_new, "eta": eta, "etc": etc, "perc": perc, "dp": perc - to_sub, "cr": cr,
            "zr": zr, "taw": taw, "raw": raw}
