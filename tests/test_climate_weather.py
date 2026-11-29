"""Climate calibration and the stochastic weather generator."""
import collections
import datetime as dt

import numpy as np
import pytest

from damla.climate import ET0_REFERENCE, MGM_NORMALS, calibrate, get_profile, monthly_et0
from damla.sim.weather import Climatology, ForecastService, WeatherGenerator


def test_calibration_reproduces_kum_2022_monthly_et0():
    cal = calibrate()
    for m in range(1, 13):
        et0 = monthly_et0(m, cal["ko"][m - 1], 2.0)
        assert et0 == pytest.approx(ET0_REFERENCE["sanliurfa"][m - 1], abs=0.02)
        et0_a = monthly_et0(m, cal["ko"][m - 1], cal["u2_akcakale"][m - 1])
        assert et0_a == pytest.approx(ET0_REFERENCE["akcakale"][m - 1], abs=0.02)


def test_implied_humidity_is_physical():
    prof = get_profile("sanliurfa")
    rh = [prof.implied_rh_mean(m) for m in range(1, 13)]
    assert all(10 < v < 95 for v in rh)
    assert rh[6] < rh[0]  # July drier than January


@pytest.fixture(scope="module")
def forty_years():
    gen = WeatherGenerator(get_profile("sanliurfa"), seed=3)
    days = gen.generate(dt.date(2000, 1, 1), 365 * 40)
    by = collections.defaultdict(list)
    for d in days:
        by[d.date.month].append(d)
    return by


def test_generator_reproduces_temperature_normals(forty_years):
    for m in range(1, 13):
        assert np.mean([d.tmax for d in forty_years[m]]) == pytest.approx(MGM_NORMALS["tmax"][m - 1], abs=1.0)
        assert np.mean([d.tmin for d in forty_years[m]]) == pytest.approx(MGM_NORMALS["tmin"][m - 1], abs=1.0)


def test_generator_reproduces_growing_season_et0(forty_years):
    for m in range(5, 10):  # May-September, the cotton irrigation season
        mean = np.mean([d.et0 for d in forty_years[m]])
        assert mean == pytest.approx(ET0_REFERENCE["sanliurfa"][m - 1], rel=0.06)


def test_generator_reproduces_annual_rain(forty_years):
    annual = sum(d.rain for m in forty_years for d in forty_years[m]) / 40
    assert annual == pytest.approx(sum(MGM_NORMALS["rain_mm"]), rel=0.12)
    summer = sum(d.rain for m in (7, 8) for d in forty_years[m]) / 40
    assert summer < 10


def test_generator_is_deterministic():
    g1 = WeatherGenerator(get_profile("sanliurfa"), seed=9).generate(dt.date(2026, 4, 21), 30)
    g2 = WeatherGenerator(get_profile("sanliurfa"), seed=9).generate(dt.date(2026, 4, 21), 30)
    assert [d.et0 for d in g1] == [d.et0 for d in g2]


def test_forecast_error_grows_with_lead_time_and_vanishes_when_perfect():
    prof = get_profile("sanliurfa")
    truth = WeatherGenerator(prof, seed=1).generate(dt.date(2026, 5, 1), 200)
    clim = Climatology(prof)
    noisy = ForecastService(truth, clim, seed=1, error_scale=1.0)
    perfect = ForecastService(truth, clim, seed=1, error_scale=0.0)
    err = collections.defaultdict(list)
    for t in range(0, 150):
        for f in noisy.issue(t, 7):
            err[f.lead].append(abs(f.et0 / truth[t + f.lead].et0 - 1))
        for f in perfect.issue(t, 7):
            assert f.et0 == pytest.approx(truth[t + f.lead].et0)
    assert np.mean(err[6]) > np.mean(err[0])
