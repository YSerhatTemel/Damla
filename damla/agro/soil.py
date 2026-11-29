"""Soil hydraulic presets for the Harran Plain.

Values are chosen inside the ranges of FAO-56 Table 19 ("typical soil water
characteristics for different soil types").  Harran soils are predominantly
heavy-textured (clay), which is why all presets are clayey.
"""
from __future__ import annotations

from dataclasses import dataclass, replace


@dataclass(frozen=True)
class Soil:
    key: str
    label: str
    theta_fc: float  # field capacity [m3/m3]
    theta_wp: float  # wilting point [m3/m3]
    theta_sat: float  # saturation [m3/m3]

    def taw(self, zr_m: float) -> float:
        """FAO-56 Eq. 82: total available water [mm] in a layer of depth zr."""
        return 1000.0 * (self.theta_fc - self.theta_wp) * zr_m

    def awc(self) -> float:
        """Available water capacity [mm per m]."""
        return 1000.0 * (self.theta_fc - self.theta_wp)

    def perturbed(self, d_fc: float = 0.0, d_wp: float = 0.0) -> "Soil":
        return replace(self, theta_fc=self.theta_fc + d_fc, theta_wp=self.theta_wp + d_wp)


SOILS: dict[str, Soil] = {
    # FAO-56 Table 19, clay: theta_fc 0.32-0.40, theta_wp 0.20-0.24
    "harran_kil": Soil("harran_kil", "Ağır kil (Harran serisi)", 0.38, 0.24, 0.50),
    # silty clay: 0.30-0.42 / 0.17-0.29
    "siltli_kil": Soil("siltli_kil", "Siltli kil", 0.37, 0.22, 0.49),
    # silty clay loam: 0.30-0.37 / 0.17-0.24
    "siltli_killi_tin": Soil("siltli_killi_tin", "Siltli killi tın", 0.34, 0.20, 0.47),
}
