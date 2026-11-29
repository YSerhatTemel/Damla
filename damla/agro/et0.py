"""FAO-56 Penman-Monteith reference evapotranspiration (daily time step).

Equation numbers refer to Allen, Pereira, Raes & Smith (1998), *Crop
evapotranspiration - Guidelines for computing crop water requirements*,
FAO Irrigation and Drainage Paper 56.

All functions are pure and work on plain floats so that they can be unit
tested against the worked examples printed in FAO-56.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

SIGMA = 4.903e-9  # Stefan-Boltzmann constant [MJ K-4 m-2 day-1]
GSC = 0.0820  # solar constant [MJ m-2 min-1]
ALBEDO = 0.23  # hypothetical grass reference crop
MJ_TO_MM = 0.408  # 1 MJ m-2 day-1 = 0.408 mm day-1 (equivalent evaporation)


# --- Atmospheric parameters -------------------------------------------------

def atmospheric_pressure(elevation_m: float) -> float:
    """Eq. 7: atmospheric pressure [kPa] from elevation above sea level [m]."""
    return 101.3 * ((293.0 - 0.0065 * elevation_m) / 293.0) ** 5.26


def psychrometric_constant(pressure_kpa: float) -> float:
    """Eq. 8: psychrometric constant gamma [kPa degC-1]."""
    return 0.665e-3 * pressure_kpa


# --- Vapour pressure ---------------------------------------------------------

def sat_vapour_pressure(t: float) -> float:
    """Eq. 11: saturation vapour pressure e°(T) [kPa] at air temperature T [degC]."""
    return 0.6108 * math.exp(17.27 * t / (t + 237.3))


def mean_sat_vapour_pressure(tmax: float, tmin: float) -> float:
    """Eq. 12: mean saturation vapour pressure es [kPa]."""
    return 0.5 * (sat_vapour_pressure(tmax) + sat_vapour_pressure(tmin))


def slope_vapour_pressure_curve(t: float) -> float:
    """Eq. 13: slope of the saturation vapour pressure curve Delta [kPa degC-1]."""
    return 4098.0 * sat_vapour_pressure(t) / (t + 237.3) ** 2


def actual_vapour_pressure_from_tdew(tdew: float) -> float:
    """Eq. 14: actual vapour pressure ea [kPa] from dewpoint temperature."""
    return sat_vapour_pressure(tdew)


def actual_vapour_pressure_from_rh(tmax: float, tmin: float, rh_max: float, rh_min: float) -> float:
    """Eq. 17: ea [kPa] from daily maximum and minimum relative humidity [%]."""
    return 0.5 * (sat_vapour_pressure(tmin) * rh_max / 100.0 + sat_vapour_pressure(tmax) * rh_min / 100.0)


def actual_vapour_pressure_from_rh_mean(tmax: float, tmin: float, rh_mean: float) -> float:
    """Eq. 19: ea [kPa] from mean relative humidity [%]."""
    return rh_mean / 100.0 * mean_sat_vapour_pressure(tmax, tmin)


def dewpoint_from_ea(ea: float) -> float:
    """Inverse of Eq. 14: dewpoint temperature [degC] for a vapour pressure [kPa]."""
    x = math.log(ea / 0.6108)
    return 237.3 * x / (17.27 - x)


# --- Radiation ---------------------------------------------------------------

def inverse_relative_distance(doy: int) -> float:
    """Eq. 23: inverse relative Earth-Sun distance dr."""
    return 1.0 + 0.033 * math.cos(2.0 * math.pi * doy / 365.0)


def solar_declination(doy: int) -> float:
    """Eq. 24: solar declination delta [rad]."""
    return 0.409 * math.sin(2.0 * math.pi * doy / 365.0 - 1.39)


def sunset_hour_angle(lat_rad: float, decl_rad: float) -> float:
    """Eq. 25: sunset hour angle omega_s [rad]."""
    arg = -math.tan(lat_rad) * math.tan(decl_rad)
    return math.acos(max(-1.0, min(1.0, arg)))


def extraterrestrial_radiation(lat_deg: float, doy: int) -> float:
    """Eq. 21: extraterrestrial radiation Ra [MJ m-2 day-1]."""
    phi = math.radians(lat_deg)
    dr = inverse_relative_distance(doy)
    delta = solar_declination(doy)
    ws = sunset_hour_angle(phi, delta)
    return (24.0 * 60.0 / math.pi) * GSC * dr * (
        ws * math.sin(phi) * math.sin(delta) + math.cos(phi) * math.cos(delta) * math.sin(ws)
    )


def daylight_hours(lat_deg: float, doy: int) -> float:
    """Eq. 34: maximum possible duration of sunshine N [hour]."""
    ws = sunset_hour_angle(math.radians(lat_deg), solar_declination(doy))
    return 24.0 / math.pi * ws


def solar_radiation_from_sunshine(n: float, big_n: float, ra: float, a_s: float = 0.25, b_s: float = 0.50) -> float:
    """Eq. 35 (Angstrom): solar radiation Rs [MJ m-2 day-1] from sunshine hours n."""
    return (a_s + b_s * n / big_n) * ra


def clear_sky_radiation(ra: float, elevation_m: float) -> float:
    """Eq. 37: clear-sky solar radiation Rso [MJ m-2 day-1]."""
    return (0.75 + 2e-5 * elevation_m) * ra


def net_shortwave_radiation(rs: float, albedo: float = ALBEDO) -> float:
    """Eq. 38: net shortwave radiation Rns [MJ m-2 day-1]."""
    return (1.0 - albedo) * rs


def net_longwave_radiation(tmax: float, tmin: float, ea: float, rs: float, rso: float) -> float:
    """Eq. 39: net outgoing longwave radiation Rnl [MJ m-2 day-1]."""
    rs_rso = min(rs / rso, 1.0) if rso > 0 else 1.0
    tmax_k4 = (tmax + 273.16) ** 4
    tmin_k4 = (tmin + 273.16) ** 4
    return SIGMA * 0.5 * (tmax_k4 + tmin_k4) * (0.34 - 0.14 * math.sqrt(max(ea, 0.0))) * (1.35 * rs_rso - 0.35)


def wind_speed_at_2m(uz: float, z_m: float) -> float:
    """Eq. 47: wind speed at 2 m height from a measurement at height z [m]."""
    return uz * 4.87 / math.log(67.8 * z_m - 5.42)


# --- Reference evapotranspiration -------------------------------------------

@dataclass
class ET0Result:
    """ET0 together with the intermediate terms (shown in the dashboard)."""

    et0: float
    terms: dict = field(default_factory=dict)


def penman_monteith_et0(
    *,
    tmax: float,
    tmin: float,
    ea: float,
    u2: float,
    rs: float,
    lat_deg: float,
    doy: int,
    elevation_m: float,
    g: float = 0.0,
) -> ET0Result:
    """Eq. 6: FAO Penman-Monteith grass reference evapotranspiration [mm day-1].

    ``rs`` is incoming solar radiation [MJ m-2 day-1]; ``ea`` actual vapour
    pressure [kPa]; ``u2`` wind speed at 2 m [m s-1]; ``g`` soil heat flux
    (zero for daily steps, Eq. 42).
    """
    tmean = 0.5 * (tmax + tmin)
    p = atmospheric_pressure(elevation_m)
    gamma = psychrometric_constant(p)
    delta = slope_vapour_pressure_curve(tmean)
    es = mean_sat_vapour_pressure(tmax, tmin)
    ea = min(ea, es)
    ra = extraterrestrial_radiation(lat_deg, doy)
    rso = clear_sky_radiation(ra, elevation_m)
    rns = net_shortwave_radiation(rs)
    rnl = net_longwave_radiation(tmax, tmin, ea, rs, rso)
    rn = rns - rnl
    radiation_term = MJ_TO_MM * delta * (rn - g) / (delta + gamma * (1.0 + 0.34 * u2))
    aero_term = gamma * (900.0 / (tmean + 273.0)) * u2 * (es - ea) / (delta + gamma * (1.0 + 0.34 * u2))
    et0 = max(0.0, radiation_term + aero_term)
    return ET0Result(
        et0=et0,
        terms={
            "P": p, "gamma": gamma, "delta": delta, "es": es, "ea": ea, "vpd": es - ea,
            "Ra": ra, "Rso": rso, "Rs": rs, "Rns": rns, "Rnl": rnl, "Rn": rn,
            "radiation_term": radiation_term, "aero_term": aero_term,
        },
    )


def et0_from_sunshine(
    *,
    tmax: float,
    tmin: float,
    ea: float,
    u2: float,
    sunshine_h: float,
    lat_deg: float,
    doy: int,
    elevation_m: float,
) -> ET0Result:
    """Convenience wrapper: Rs estimated from sunshine hours with Eq. 35."""
    ra = extraterrestrial_radiation(lat_deg, doy)
    n_max = daylight_hours(lat_deg, doy)
    rs = solar_radiation_from_sunshine(min(sunshine_h, n_max), n_max, ra)
    return penman_monteith_et0(tmax=tmax, tmin=tmin, ea=ea, u2=u2, rs=rs, lat_deg=lat_deg, doy=doy, elevation_m=elevation_m)


def hargreaves_et0(tmax: float, tmin: float, ra: float) -> float:
    """Eq. 52: Hargreaves ET0 [mm day-1]; fallback when only temperature is measured."""
    tmean = 0.5 * (tmax + tmin)
    return max(0.0, 0.0023 * (tmean + 17.8) * math.sqrt(max(tmax - tmin, 0.0)) * MJ_TO_MM * ra)
