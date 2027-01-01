"""Virtual field instruments: soil-moisture probes, piezometer, weather station, flow meter.

The probes model the error sources that make raw soil-moisture readings hard
to use directly: a fixed calibration bias per probe, white noise, a slow
random-walk drift, occasional missing packets and spikes.  The measured
quantity is volumetric water content at the probe depth; whether a probe sits
in the root zone or in the subsoil changes during the season as roots grow.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from statistics import median

import numpy as np

from ..agro.soil import Soil


@dataclass
class ProbeReading:
    depth: float
    value: float | None
    flag: str = "ok"  # ok | missing | spike

    def to_dict(self) -> dict:
        return {"depth": self.depth, "value": None if self.value is None else round(self.value, 4), "flag": self.flag}


@dataclass
class SoilMoistureProbe:
    depth: float
    bias: float
    noise: float = 0.012
    drift_sd: float = 0.0004
    p_missing: float = 0.03
    p_spike: float = 0.01
    drift: float = 0.0

    def read(self, theta_true: float, rng: np.random.Generator) -> ProbeReading:
        self.drift += self.drift_sd * rng.standard_normal()
        if rng.random() < self.p_missing:
            return ProbeReading(self.depth, None, "missing")
        value = theta_true + self.bias + self.drift + self.noise * rng.standard_normal()
        flag = "ok"
        if rng.random() < self.p_spike:
            value += rng.choice([-1.0, 1.0]) * rng.uniform(0.06, 0.12)
            flag = "spike"
        return ProbeReading(self.depth, float(min(0.60, max(0.02, value))), flag)


def theta_at_depth(depth: float, dr: float, dsub: float, zr: float, zs: float, soil: Soil, profile: float = 0.0) -> float:
    """Volumetric water content implied by the two-bucket state at a given depth.

    With ``profile`` > 0 the depletion of the root zone is smaller near the surface and larger near the bottom,
    in proportion to the depth; its mean over the root zone stays ``dr``.
    """
    if depth < zr:
        return soil.theta_fc - dr * (1.0 + profile * (2.0 * depth / zr - 1.0)) / (1000.0 * zr)
    return soil.theta_fc - dsub / (1000.0 * max(zs - zr, 1e-6))


@dataclass
class ZoneInstruments:
    probes: list[SoilMoistureProbe]
    representativeness: float = 0.008  # heterogeneity of the real profile around the bucket mean
    piezometer_sd: float = 0.03
    flow_meter_sd: float = 0.02
    profile: float = 0.0  # see theta_at_depth()

    @classmethod
    def default(cls, rng: np.random.Generator, depths=(0.2, 0.4, 0.6), bias_sd: float = 0.015) -> "ZoneInstruments":
        return cls(probes=[SoilMoistureProbe(depth=d, bias=float(bias_sd * rng.standard_normal())) for d in depths])

    def read_probes(self, dr, dsub, zr, zs, soil_true: Soil, rng) -> list[ProbeReading]:
        out = []
        for probe in self.probes:
            theta = theta_at_depth(probe.depth, dr, dsub, zr, zs, soil_true, self.profile)
            theta += self.representativeness * rng.standard_normal()
            out.append(probe.read(theta, rng))
        return out

    def read_piezometer(self, wt: float, ec_gw: float, rng) -> tuple[float, float]:
        return float(wt + self.piezometer_sd * rng.standard_normal()), float(ec_gw * (1 + 0.03 * rng.standard_normal()))

    def read_flow(self, gross_mm: float, rng) -> float:
        if gross_mm <= 0:
            return 0.0
        return float(gross_mm * (1 + self.flow_meter_sd * rng.standard_normal()))


def raw_sensor_depletion(readings: list[ProbeReading], zr: float, soil_nominal: Soil) -> float | None:
    """What a simple threshold controller computes: depletion from root-zone probes only."""
    vals = [r.value for r in readings if r.value is not None and r.depth < zr]
    if not vals:
        vals = [r.value for r in readings if r.value is not None][:1]
    if not vals:
        return None
    theta = median(vals)
    return max(0.0, (soil_nominal.theta_fc - theta) * 1000.0 * zr)
