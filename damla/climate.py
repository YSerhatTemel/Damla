"""Climate normals for the Harran Plain and the humidity/wind calibration.

Sources
-------
* Monthly temperature, sunshine and rainfall normals: Turkish State
  Meteorological Service (MGM), Şanlıurfa official climate statistics,
  measurement period 1929-2025.
  https://www.mgm.gov.tr/Veridegerlendirme/Il-Ve-Ilceler-Istatistik.Aspx?m=SANLIURFA
* Station coordinates (WMO 17270): 37.13 N, 38.77 E, 549 m (JMA normals list).
* Reference ET0 used for calibration/validation: Kum, G. (2022), Türk Coğrafya
  Dergisi 80, 87-96, Table 1 (FAO Penman-Monteith via CROPWAT, 1980-2020),
  https://doi.org/10.17211/tcd.1116059

MGM's open tables do not publish humidity or wind normals.  Following FAO-56,
wind is set to the global default u2 = 2 m/s ("can be used as a temporary
estimate") and humidity is expressed as a monthly dewpoint depression
Ko = Tmin - Tdew (FAO-56, Annex 6 approach).  Ko is calibrated month by month
so that our own Penman-Monteith implementation reproduces Kum (2022)'s monthly
ET0 for Şanlıurfa.  For the hotter southern part of the plain (Akçakale) the
monthly wind speed is calibrated instead, keeping Şanlıurfa's Ko.
"""
from __future__ import annotations

import calendar
import json
import math
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from scipy.optimize import brentq

from .agro import et0 as fao

DATA_DIR = Path(__file__).parent / "data"
CALIBRATION_FILE = DATA_DIR / "climate_calibration.json"

MONTHS_TR = ["Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık"]

SANLIURFA_STATION = {"name": "Şanlıurfa (MGM 17270)", "lat": 37.13, "lon": 38.77, "elevation": 549.0}

# MGM official normals, 1929-2025
MGM_NORMALS = {
    "tmax": [10.0, 12.0, 16.5, 22.4, 28.8, 34.8, 38.8, 38.4, 34.0, 27.1, 18.8, 12.1],
    "tmin": [2.2, 3.0, 5.9, 10.4, 15.4, 20.7, 24.4, 24.1, 20.1, 14.7, 8.6, 4.1],
    "tmean": [5.7, 7.1, 11.0, 16.4, 22.3, 28.2, 32.1, 31.6, 27.2, 20.6, 13.2, 7.7],
    "sunshine": [4.1, 5.1, 6.3, 7.8, 10.0, 12.1, 12.3, 11.2, 10.0, 7.9, 5.8, 4.0],
    "rain_days": [11.84, 10.37, 10.43, 8.71, 6.01, 1.31, 0.26, 0.23, 0.80, 4.64, 7.42, 10.68],
    "rain_mm": [85.4, 68.2, 64.9, 48.5, 26.8, 4.2, 2.0, 3.0, 4.6, 25.3, 44.6, 78.7],
}

# Kum (2022) Table 1, mean daily ET0 [mm/day], 1980-2020
ET0_REFERENCE = {
    "sanliurfa": [0.94, 1.32, 2.48, 3.74, 5.48, 7.10, 7.76, 7.19, 5.77, 3.01, 1.68, 1.00],
    "akcakale": [1.17, 1.59, 2.49, 4.19, 6.17, 9.14, 10.20, 9.60, 6.99, 4.00, 2.25, 1.30],
}

FAO_DEFAULT_U2 = 2.0  # m/s


def mid_month_doy(month: int, year: int = 2026) -> int:
    """Day of year of the 15th of ``month`` (1-12)."""
    days_before = sum(calendar.monthrange(year, m)[1] for m in range(1, month))
    return days_before + 15


def monthly_et0(month: int, ko: float, u2: float, station: dict = SANLIURFA_STATION) -> float:
    """Penman-Monteith ET0 [mm/day] for a mid-month day built from the normals."""
    i = month - 1
    tmax, tmin = MGM_NORMALS["tmax"][i], MGM_NORMALS["tmin"][i]
    ea = fao.sat_vapour_pressure(tmin - ko)
    return fao.et0_from_sunshine(
        tmax=tmax, tmin=tmin, ea=ea, u2=u2, sunshine_h=MGM_NORMALS["sunshine"][i],
        lat_deg=station["lat"], doy=mid_month_doy(month), elevation_m=station["elevation"],
    ).et0


@dataclass(frozen=True)
class ClimateProfile:
    """Monthly parameters that drive the stochastic weather generator."""

    key: str
    label: str
    tmax: tuple
    tmin: tuple
    sunshine: tuple
    rain_days: tuple
    rain_mm: tuple
    ko: tuple  # dewpoint depression Tmin - Tdew [degC]
    u2: tuple  # wind speed at 2 m [m/s]
    et0_reference: tuple
    lat: float = SANLIURFA_STATION["lat"]
    elevation: float = SANLIURFA_STATION["elevation"]

    def implied_rh_mean(self, month: int) -> float:
        """Mean relative humidity [%] implied by the calibrated dewpoint (FAO-56 Eq. 19)."""
        i = month - 1
        ea = fao.sat_vapour_pressure(self.tmin[i] - self.ko[i])
        return 100.0 * ea / fao.mean_sat_vapour_pressure(self.tmax[i], self.tmin[i])


def calibrate() -> dict:
    """Solve, month by month, Ko (Şanlıurfa) and u2 (Akçakale) so ET0 matches Kum (2022)."""
    ko, u2_akc = [], []
    for m in range(1, 13):
        target = ET0_REFERENCE["sanliurfa"][m - 1]
        f = lambda k: monthly_et0(m, k, FAO_DEFAULT_U2) - target  # noqa: E731
        lo, hi = -6.0, 30.0
        if f(lo) > 0:
            k = lo
        elif f(hi) < 0:
            k = hi
        else:
            k = brentq(f, lo, hi, xtol=1e-4)
        ko.append(round(k, 3))
        target_a = ET0_REFERENCE["akcakale"][m - 1]
        g = lambda u: monthly_et0(m, k, u) - target_a  # noqa: E731
        u_lo, u_hi = 0.3, 8.0
        if g(u_lo) > 0:
            u = u_lo
        elif g(u_hi) < 0:
            u = u_hi
        else:
            u = brentq(g, u_lo, u_hi, xtol=1e-4)
        u2_akc.append(round(u, 3))
    return {"ko": ko, "u2_sanliurfa": [FAO_DEFAULT_U2] * 12, "u2_akcakale": u2_akc}


@lru_cache(maxsize=1)
def load_calibration() -> dict:
    if CALIBRATION_FILE.exists():
        return json.loads(CALIBRATION_FILE.read_text(encoding="utf-8"))
    cal = calibrate()
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        CALIBRATION_FILE.write_text(json.dumps(cal, indent=2), encoding="utf-8")
    except OSError:
        pass
    return cal


PROFILES = ("sanliurfa", "akcakale")


def get_profile(key: str = "sanliurfa") -> ClimateProfile:
    cal = load_calibration()
    base = dict(
        tmax=tuple(MGM_NORMALS["tmax"]), tmin=tuple(MGM_NORMALS["tmin"]),
        sunshine=tuple(MGM_NORMALS["sunshine"]), rain_days=tuple(MGM_NORMALS["rain_days"]),
        rain_mm=tuple(MGM_NORMALS["rain_mm"]), ko=tuple(cal["ko"]),
    )
    if key == "sanliurfa":
        return ClimateProfile(key=key, label="Şanlıurfa (MGM normalleri)", u2=tuple(cal["u2_sanliurfa"]),
                              et0_reference=tuple(ET0_REFERENCE["sanliurfa"]), **base)
    if key == "akcakale":
        return ClimateProfile(key=key, label="Güney ova / Akçakale (sıcak-kurak)", u2=tuple(cal["u2_akcakale"]),
                              et0_reference=tuple(ET0_REFERENCE["akcakale"]), **base)
    raise KeyError(f"unknown climate profile: {key}")


def linear_periodic_interpolator(monthly: list | tuple, year: int = 2026):
    """Piecewise-linear periodic interpolation between mid-month values.

    Used for rain statistics, whose sharp spring/autumn transitions a Fourier
    fit would overshoot.
    """
    import numpy as np

    t = np.array([mid_month_doy(m, year) for m in range(1, 13)], dtype=float)
    y = np.asarray(monthly, dtype=float)
    tt = np.concatenate([t - 365.0, t, t + 365.0])
    yy = np.concatenate([y, y, y])

    def f(doy):
        return np.interp(np.asarray(doy, dtype=float), tt, yy)

    return f


def harmonic_interpolator(monthly: list | tuple, n_harmonics: int = 4, year: int = 2026):
    """Smooth periodic daily curve that passes close to 12 mid-month values.

    Returns ``f(doy) -> value``.  Uses a least-squares Fourier fit, which keeps
    the annual cycle smooth (no steps at month boundaries).
    """
    import numpy as np

    t = np.array([mid_month_doy(m, year) for m in range(1, 13)], dtype=float)
    y = np.asarray(monthly, dtype=float)
    cols = [np.ones_like(t)]
    for h in range(1, n_harmonics + 1):
        cols += [np.cos(2 * math.pi * h * t / 365.0), np.sin(2 * math.pi * h * t / 365.0)]
    a = np.stack(cols, axis=1)
    coef, *_ = np.linalg.lstsq(a, y, rcond=None)

    def f(doy):
        d = np.asarray(doy, dtype=float)
        out = coef[0] * np.ones_like(d)
        for h in range(1, n_harmonics + 1):
            out = out + coef[2 * h - 1] * np.cos(2 * math.pi * h * d / 365.0) + coef[2 * h] * np.sin(2 * math.pi * h * d / 365.0)
        return out

    return f
