"""Stochastic daily weather generator and a synthetic forecast service.

The generator follows the classic WGEN idea (Richardson, 1981): rain
occurrence is a first-order two-state Markov chain, wet-day amounts follow a
gamma distribution and temperature anomalies are an autoregressive process.
All monthly parameters come from :mod:`damla.climate`, so long-run means
reproduce MGM's Şanlıurfa normals and Kum (2022)'s monthly ET0.

Summer heat waves (3-6 days, +3.5 degC) are added explicitly because they are
the events in which forecast-aware irrigation matters most.
"""
from __future__ import annotations

import calendar
import datetime as dt
from dataclasses import dataclass
from functools import lru_cache

import numpy as np

from ..agro import et0 as fao
from ..climate import ClimateProfile, harmonic_interpolator, linear_periodic_interpolator, mid_month_doy


@dataclass
class DayWeather:
    date: dt.date
    doy: int
    tmax: float
    tmin: float
    tdew: float
    rh_mean: float
    u2: float
    sunshine: float
    rs: float
    rain: float
    et0: float
    heatwave: bool = False

    def to_dict(self) -> dict:
        d = {k: (round(v, 3) if isinstance(v, float) else v) for k, v in vars(self).items()}
        d["date"] = self.date.isoformat()
        return d


@dataclass
class ForecastDay:
    date: dt.date
    lead: int
    et0: float
    rain: float
    rain_prob: float
    tmax: float

    def to_dict(self) -> dict:
        return {"date": self.date.isoformat(), "lead": self.lead, "et0": round(self.et0, 2),
                "rain": round(self.rain, 1), "rain_prob": round(self.rain_prob, 2), "tmax": round(self.tmax, 1)}


class Climatology:
    """Smooth daily climatology built from the 12 monthly values of a profile.

    Every quantity is a function of the day of year only, so each day is evaluated once and then looked
    up: the MPC's seasonal look-ahead alone asks for ET0 some 7,000 times per season.
    """

    def __init__(self, profile: ClimateProfile):
        self.profile = profile
        days_in_month = [calendar.monthrange(2026, m)[1] for m in range(1, 13)]
        p_wet = [min(0.95, rd / dm) for rd, dm in zip(profile.rain_days, days_in_month)]
        wet_mean = [r / max(rd, 0.05) for r, rd in zip(profile.rain_mm, profile.rain_days)]
        ratio = []
        for m in range(1, 13):
            big_n = fao.daylight_hours(profile.lat, mid_month_doy(m))
            ratio.append(min(0.97, profile.sunshine[m - 1] / big_n))
        self.tmax = _daily(harmonic_interpolator(profile.tmax))
        self.tmin = _daily(harmonic_interpolator(profile.tmin))
        self.sunshine_ratio = _daily(harmonic_interpolator(ratio), 0.1, 0.97)
        self.ko = _daily(harmonic_interpolator(profile.ko))
        self.u2 = _daily(harmonic_interpolator(profile.u2), lo=0.5)
        self.p_wet = _daily(linear_periodic_interpolator(p_wet), 0.002, 0.9)
        self.wet_mean = _daily(linear_periodic_interpolator(wet_mean), 2.0, 25.0)
        self.et0 = _daily(harmonic_interpolator(profile.et0_reference), lo=0.3)


def _daily(curve, lo: float = -np.inf, hi: float = np.inf):
    """``f(doy) -> float`` for a periodic curve limited to ``lo..hi``; remembers the days it has computed."""
    @lru_cache(maxsize=None)
    def value(doy: int) -> float:
        return min(hi, max(lo, float(curve(doy))))
    return value


@lru_cache(maxsize=None)
def get_climatology(profile: ClimateProfile) -> Climatology:
    """The climatology of a profile, built once and shared by all simulations (it never changes)."""
    return Climatology(profile)


class WeatherGenerator:
    PERSISTENCE = 0.30  # r in p11 = p + r (1 - p)
    GAMMA_SHAPE = 0.75
    PHI_T = 0.70
    SD_TMAX, SD_TMIN, RHO_T = 2.3, 1.8, 0.6
    HEATWAVE_P, HEATWAVE_DT = 0.03, 3.5

    def __init__(self, profile: ClimateProfile, seed: int = 0, heatwaves: bool = True):
        self.profile = profile
        self.clim = get_climatology(profile)
        self.seed = seed
        self.heatwaves = heatwaves

    def generate(self, start: dt.date, n_days: int) -> list[DayWeather]:
        rng = np.random.default_rng([self.seed, 1729])
        prof = self.profile
        out: list[DayWeather] = []
        wet = False
        a_tmax = a_tmin = 0.0
        a_sun = 0.0
        hw_left = 0
        cov = np.array([[1.0, self.RHO_T], [self.RHO_T, 1.0]])
        chol = np.linalg.cholesky(cov)
        k = np.sqrt(1 - self.PHI_T ** 2)
        for i in range(n_days):
            date = start + dt.timedelta(days=i)
            doy = date.timetuple().tm_yday
            p = self.clim.p_wet(doy)
            p11 = p + self.PERSISTENCE * (1 - p)
            p01 = p * (1 - p11) / (1 - p)
            wet = rng.random() < (p11 if wet else p01)
            rain = float(rng.gamma(self.GAMMA_SHAPE, self.clim.wet_mean(doy) / self.GAMMA_SHAPE)) if wet else 0.0
            if wet and rain < 0.3:
                rain = 0.3

            e = chol @ rng.standard_normal(2)
            a_tmax = self.PHI_T * a_tmax + k * e[0]
            a_tmin = self.PHI_T * a_tmin + k * e[1]
            if self.heatwaves and hw_left == 0 and date.month in (6, 7, 8) and rng.random() < self.HEATWAVE_P:
                hw_left = int(rng.integers(3, 7))
            heat = hw_left > 0
            if hw_left > 0:
                hw_left -= 1

            # wet-day effects are applied so that the climatological mean is preserved
            d_tmax = -2.5 * (1 - p) if wet else 2.5 * p
            d_tmin = 0.8 * (1 - p) if wet else -0.8 * p
            tmax = self.clim.tmax(doy) + self.SD_TMAX * a_tmax + (self.HEATWAVE_DT if heat else 0.0) + d_tmax
            tmin = self.clim.tmin(doy) + self.SD_TMIN * a_tmin + (2.0 if heat else 0.0) + d_tmin
            if tmin > tmax - 2.0:
                tmin = tmax - 2.0

            a_sun = 0.5 * a_sun + np.sqrt(0.75) * rng.standard_normal()
            base = self.clim.sunshine_ratio(doy) / (1.0 - 0.6 * p)  # mean-preserving wet-day dimming
            ratio = base + 0.06 * a_sun
            if wet:
                ratio *= 0.4
            ratio = float(min(0.98, max(0.05, ratio)))
            big_n = fao.daylight_hours(prof.lat, doy)
            sunshine = ratio * big_n

            ko = self.clim.ko(doy) + (2.0 if heat else 0.0)
            if wet:
                ko *= 0.3
            tdew = min(tmin, tmin - ko + 1.5 * rng.standard_normal())
            ea = fao.sat_vapour_pressure(tdew)
            u2 = self.clim.u2(doy) * float(np.exp(0.25 * rng.standard_normal() - 0.25 ** 2 / 2))

            ra = fao.extraterrestrial_radiation(prof.lat, doy)
            rs = fao.solar_radiation_from_sunshine(sunshine, big_n, ra)
            res = fao.penman_monteith_et0(tmax=tmax, tmin=tmin, ea=ea, u2=u2, rs=rs, lat_deg=prof.lat, doy=doy,
                                          elevation_m=prof.elevation)
            rh = 100.0 * ea / fao.mean_sat_vapour_pressure(tmax, tmin)
            out.append(DayWeather(date=date, doy=doy, tmax=tmax, tmin=tmin, tdew=tdew, rh_mean=min(rh, 100.0), u2=u2,
                                  sunshine=sunshine, rs=rs, rain=rain, et0=res.et0, heatwave=heat))
        return out


class ForecastService:
    """Synthetic numerical-weather-prediction product issued every morning.

    ``error_scale`` = 0 gives a perfect forecast, 1 the nominal skill, 2 a
    forecast twice as noisy.  Errors grow with lead time and are correlated
    across lead days.
    """

    def __init__(self, truth: list[DayWeather], clim: Climatology, seed: int = 0, error_scale: float = 1.0):
        self.truth = truth
        self.clim = clim
        self.seed = seed
        self.error_scale = error_scale

    def issue(self, t: int, horizon: int) -> list[ForecastDay]:
        rng = np.random.default_rng([self.seed, t, 4242])
        s = self.error_scale
        out = []
        eps = 0.0
        for k in range(horizon):
            idx = t + k
            if idx < len(self.truth):
                w = self.truth[idx]
                date, doy, et0_true, rain_true, tmax_true = w.date, w.doy, w.et0, w.rain, w.tmax
            else:  # beyond the simulated period: climatology
                date = self.truth[-1].date + dt.timedelta(days=idx - len(self.truth) + 1)
                doy = date.timetuple().tm_yday
                et0_true, rain_true, tmax_true = self.clim.et0(doy), 0.0, self.clim.tmax(doy)
            eps = 0.6 * eps + 0.8 * rng.standard_normal()
            sigma = s * (0.05 + 0.025 * k)
            et0_f = et0_true * float(np.exp(sigma * eps - 0.5 * sigma ** 2))
            tmax_f = tmax_true + s * (1.0 + 0.3 * k) * rng.standard_normal()
            p_clim = self.clim.p_wet(doy)
            if rain_true >= 1.0:
                detect = 1.0 if s == 0 else max(0.3, 0.9 - 0.08 * k)
                if rng.random() < detect:
                    rain_f = rain_true * float(np.exp(0.4 * s * rng.standard_normal()))
                    prob = min(0.95, 0.6 + 0.3 * detect)
                else:
                    rain_f, prob = 0.0, p_clim
            else:
                if s > 0 and rng.random() < min(0.4, 0.5 * s * p_clim * (1 + 0.1 * k)):
                    rain_f = float(rng.gamma(0.75, self.clim.wet_mean(doy) / 0.75))
                    prob = 0.5
                else:
                    rain_f, prob = 0.0, p_clim * 0.5
            out.append(ForecastDay(date=date, lead=k, et0=et0_f, rain=rain_f, rain_prob=prob, tmax=tmax_f))
        return out
