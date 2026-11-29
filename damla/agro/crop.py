"""Cotton crop parameters and the FAO-56 crop coefficient curve.

Parameter sources (Allen et al., 1998 - FAO-56):
* stage lengths 30/50/55/45 days (Table 11, cotton planted in April, Texas)
* Kc_ini 0.35, Kc_mid 1.15-1.20, Kc_end 0.70-0.50 (Table 12); the upper
  Kc_mid value is used because Harran summers are arid (FAO-56 Eq. 62 raises
  Kc_mid when RHmin < 45 %)
* maximum root depth 1.0-1.7 m and depletion fraction p = 0.65 (Table 22)
* salinity threshold ECe 7.7 dS/m and slope b = 5.2 %/(dS/m) (Table 23)
* seasonal yield response factor Ky = 0.85 (Table 24)

Potential seed-cotton yield (6,000 kg/ha) is a modelling assumption set
slightly above the 5,500 kg/ha farmer average measured in the Harran Plain by
Akın & Şimşek (2021).
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Crop:
    name: str = "Pamuk (Gossypium hirsutum)"
    l_ini: int = 30
    l_dev: int = 50
    l_mid: int = 55
    l_late: int = 45
    kc_ini: float = 0.35
    kc_mid: float = 1.20
    kc_end: float = 0.60
    zr_min: float = 0.30
    zr_max: float = 1.20
    p_table: float = 0.65
    ky: float = 0.85
    ece_threshold: float = 7.7
    ece_slope_b: float = 5.2
    y_max: float = 6000.0  # kg/ha seed cotton
    sowing_doy: int = 121  # 1 May

    # fallow (bare soil) parameters outside the season
    kc_fallow: float = 0.30
    zr_fallow: float = 0.30

    @property
    def season_length(self) -> int:
        return self.l_ini + self.l_dev + self.l_mid + self.l_late

    def in_season(self, das: int) -> bool:
        return 0 <= das < self.season_length

    def stage(self, das: int) -> str:
        if das < 0 or das >= self.season_length:
            return "nadas"
        if das < self.l_ini:
            return "başlangıç"
        if das < self.l_ini + self.l_dev:
            return "gelişme"
        if das < self.l_ini + self.l_dev + self.l_mid:
            return "orta mevsim"
        return "geç mevsim"

    def kc(self, das: int) -> float:
        """FAO-56 piecewise-linear Kc curve (Fig. 25); das = days after sowing."""
        if not self.in_season(das):
            return self.kc_fallow
        a = self.l_ini
        b = a + self.l_dev
        c = b + self.l_mid
        if das < a:
            return self.kc_ini
        if das < b:
            return self.kc_ini + (das - a) / self.l_dev * (self.kc_mid - self.kc_ini)
        if das < c:
            return self.kc_mid
        return self.kc_mid + (das - c) / self.l_late * (self.kc_end - self.kc_mid)

    def root_depth(self, das: int) -> float:
        """Effective root depth [m]: grows linearly to Zr_max by the end of development."""
        if not self.in_season(das):
            return self.zr_fallow
        grow = self.l_ini + self.l_dev
        if das >= grow:
            return self.zr_max
        return self.zr_min + (self.zr_max - self.zr_min) * das / grow

    def depletion_fraction(self, etc: float) -> float:
        """FAO-56 Table 22 note: p = p_table + 0.04 (5 - ETc), limited to 0.1-0.8."""
        if etc <= 0:
            return self.p_table
        return min(0.8, max(0.1, self.p_table + 0.04 * (5.0 - etc)))

    def salinity_factor(self, ece: float) -> float:
        """FAO-56 Eq. 91 salinity reduction of Ks (1 when ECe <= threshold)."""
        if ece <= self.ece_threshold:
            return 1.0
        return max(0.0, 1.0 - self.ece_slope_b / (self.ky * 100.0) * (ece - self.ece_threshold))

    def relative_yield(self, eta_season: float, etc_season: float) -> float:
        """FAO-56 Eq. 90: Ya/Ym = 1 - Ky (1 - ETa/ETc)."""
        if etc_season <= 0:
            return 1.0
        return max(0.0, 1.0 - self.ky * (1.0 - eta_season / etc_season))


COTTON = Crop()
