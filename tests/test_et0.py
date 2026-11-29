"""FAO-56 Penman-Monteith implementation against the worked examples of the paper."""
import pytest

from damla.agro import et0 as fao


def test_example_18_daily_et0_uccle():
    """FAO-56 Example 18: Uccle (Brussels), 6 July -> ETo = 3.9 mm/day."""
    ea = fao.actual_vapour_pressure_from_rh(21.5, 12.3, 84, 63)
    u2 = fao.wind_speed_at_2m(10 / 3.6, 10)
    res = fao.et0_from_sunshine(tmax=21.5, tmin=12.3, ea=ea, u2=u2, sunshine_h=9.25,
                                lat_deg=50 + 48 / 60, doy=187, elevation_m=100)
    t = res.terms
    assert res.et0 == pytest.approx(3.9, abs=0.05)
    assert u2 == pytest.approx(2.078, abs=0.002)
    assert t["P"] == pytest.approx(100.1, abs=0.05)
    assert t["delta"] == pytest.approx(0.122, abs=0.001)
    assert t["gamma"] == pytest.approx(0.0666, abs=0.0001)
    assert t["es"] == pytest.approx(1.997, abs=0.002)
    assert t["ea"] == pytest.approx(1.409, abs=0.002)
    assert t["Ra"] == pytest.approx(41.09, abs=0.02)
    assert t["Rs"] == pytest.approx(22.07, abs=0.02)
    assert t["Rso"] == pytest.approx(30.90, abs=0.02)
    assert t["Rns"] == pytest.approx(17.00, abs=0.02)
    assert t["Rnl"] == pytest.approx(3.71, abs=0.02)
    assert t["Rn"] == pytest.approx(13.28, abs=0.02)
    assert t["radiation_term"] == pytest.approx(2.81, abs=0.01)
    assert t["aero_term"] == pytest.approx(1.07, abs=0.01)


def test_example_8_and_9_radiation_and_daylight():
    """FAO-56 Examples 8-9: 3 September, 20 S -> Ra = 32.2 MJ/m2/day, N = 11.7 h."""
    assert fao.extraterrestrial_radiation(-20, 246) == pytest.approx(32.2, abs=0.05)
    assert fao.daylight_hours(-20, 246) == pytest.approx(11.7, abs=0.05)


def test_example_10_and_11_solar_and_longwave():
    lat = -(22 + 54 / 60)  # Rio de Janeiro
    ra = fao.extraterrestrial_radiation(lat, 135)
    n_max = fao.daylight_hours(lat, 135)
    assert ra == pytest.approx(25.1, abs=0.05)
    assert n_max == pytest.approx(10.9, abs=0.05)
    assert fao.solar_radiation_from_sunshine(7.1, n_max, ra) == pytest.approx(14.5, abs=0.05)
    assert fao.net_longwave_radiation(25.1, 19.1, 2.1, 14.5, 18.8) == pytest.approx(3.5, abs=0.05)


def test_examples_3_and_5_vapour_pressure():
    assert fao.sat_vapour_pressure(24.5) == pytest.approx(3.075, abs=0.002)
    assert fao.sat_vapour_pressure(15.0) == pytest.approx(1.705, abs=0.002)
    assert fao.mean_sat_vapour_pressure(24.5, 15.0) == pytest.approx(2.39, abs=0.01)
    assert fao.actual_vapour_pressure_from_rh(25, 18, 82, 54) == pytest.approx(1.70, abs=0.01)
    assert fao.actual_vapour_pressure_from_rh_mean(25, 18, 68) == pytest.approx(1.78, abs=0.01)


def test_dewpoint_inverse_roundtrip():
    for td in (-5.0, 0.0, 12.3, 25.0):
        assert fao.dewpoint_from_ea(fao.sat_vapour_pressure(td)) == pytest.approx(td, abs=1e-6)


def test_et0_increases_with_vapour_pressure_deficit():
    kw = dict(tmax=35, tmin=20, u2=2.0, sunshine_h=12, lat_deg=37.1, doy=196, elevation_m=549)
    humid = fao.et0_from_sunshine(ea=2.5, **kw).et0
    dry = fao.et0_from_sunshine(ea=1.0, **kw).et0
    assert dry > humid > 0
