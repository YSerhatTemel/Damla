"""Field model: mass conservation, stress coefficients and salinity."""
import numpy as np
import pytest

from damla.agro.crop import COTTON
from damla.agro.soil import SOILS
from damla.agro.water_balance import (DRIP, FURROW, GroundwaterParams, ZoneParams, ZoneState, initial_state,
                                      regrow_roots, step, water_stress)

GW = GroundwaterParams()
PARAMS = ZoneParams(soil=SOILS["harran_kil"])


def _state(das=20, dr_frac=0.4, dsub_frac=0.4, ece=3.0, wt=2.0):
    return initial_state(PARAMS, COTTON, das, dr_frac=dr_frac, dsub_frac=dsub_frac, ece=ece, wt=wt, ec_gw=3.0)


@pytest.mark.parametrize("gross,rain,method", [(0, 0, DRIP), (25, 0, DRIP), (300, 0, FURROW), (0, 40, DRIP)])
def test_water_mass_balance(gross, rain, method):
    s0 = _state()
    s1, f = step(s0, PARAMS, COTTON, GW, das=21, et0=7.0, rain=rain, gross_irrigation=gross, method=method)
    storage_change = -((s1.dr + s1.dsub) - (s0.dr + s0.dsub))
    inputs = f["p_eff"] + f["infil_irr"] + f["cr"]
    outputs = f["eta"] + f["dp"]
    assert storage_change == pytest.approx(inputs - outputs, abs=1e-9)
    assert f["gross_irr"] == pytest.approx(f["infil_irr"] + f["ro_irr"] + f["loss_irr"])


def test_salt_mass_balance():
    s0 = _state(dr_frac=0.05)
    s1, f = step(s0, PARAMS, COTTON, GW, das=21, et0=6.0, rain=0, gross_irrigation=300, method=FURROW)
    assert s1.salt - s0.salt == pytest.approx(f["salt_in"] - f["salt_out"], abs=1e-9)
    assert f["dp"] > 0 and f["salt_out"] > 0


def test_root_growth_moves_depletion_without_losing_water():
    dr, dsub = regrow_roots(np.array([30.0]), np.array([60.0]), 0.5, 0.7, 1.2)
    assert float(dr[0] + dsub[0]) == pytest.approx(90.0)
    assert float(dr[0]) == pytest.approx(30 + 60 * 0.2 / 0.7)


def test_ks_is_one_below_raw_and_zero_at_taw():
    taw, p = 150.0, 0.6
    assert water_stress(0.5 * p * taw, taw, p) == 1.0
    assert water_stress(taw, taw, p) == pytest.approx(0.0)
    mid = p * taw + 0.5 * (1 - p) * taw
    assert water_stress(mid, taw, p) == pytest.approx(0.5)


def test_depletion_fraction_adjustment():
    assert COTTON.depletion_fraction(5.0) == pytest.approx(0.65)
    assert COTTON.depletion_fraction(10.0) == pytest.approx(0.45)
    assert COTTON.depletion_fraction(1.0) == pytest.approx(0.8)


def test_cotton_salinity_factor_matches_fao56_eq91():
    assert COTTON.salinity_factor(7.7) == 1.0
    # 1 - b / (Ky * 100) * (ECe - ECe_threshold) = 1 - 5.2 / 85 * 2.0
    assert COTTON.salinity_factor(9.7) == pytest.approx(1 - 5.2 / 85 * 2.0)


def test_relative_yield_fao56_eq90():
    assert COTTON.relative_yield(800, 1000) == pytest.approx(1 - 0.85 * 0.2)
    assert COTTON.relative_yield(1000, 1000) == 1.0


def test_kc_curve_shape():
    assert COTTON.kc(0) == pytest.approx(0.35)
    assert COTTON.kc(COTTON.l_ini + COTTON.l_dev) == pytest.approx(1.20)
    assert COTTON.kc(COTTON.season_length - 1) == pytest.approx(0.60, abs=0.02)
    assert COTTON.kc(-5) == COTTON.kc_fallow
    assert COTTON.root_depth(COTTON.l_ini + COTTON.l_dev) == pytest.approx(1.2)


def test_over_irrigation_raises_water_table_and_drip_does_not():
    s0 = _state(dr_frac=0.1, dsub_frac=0.0)
    s_f, f_f = step(s0, PARAMS, COTTON, GW, das=60, et0=7.0, rain=0, gross_irrigation=285, method=FURROW)
    s_d, f_d = step(s0, PARAMS, COTTON, GW, das=60, et0=7.0, rain=0, gross_irrigation=10, method=DRIP)
    assert f_f["dp"] > 100 and s_f.wt < s0.wt - 1.0
    assert f_d["dp"] == 0 and s_d.wt >= s0.wt


def test_shallow_water_table_feeds_saline_capillary_rise():
    dry_shallow = _state(das=90, dr_frac=0.6, wt=1.3)
    _, f = step(dry_shallow, PARAMS, COTTON, GW, das=91, et0=7.0, rain=0, gross_irrigation=0, method=DRIP)
    assert f["cr"] > 1.0 and f["salt_in"] > 0
    dry_deep = _state(das=90, dr_frac=0.6, wt=4.0)
    _, f2 = step(dry_deep, PARAMS, COTTON, GW, das=91, et0=7.0, rain=0, gross_irrigation=0, method=DRIP)
    assert f2["cr"] < 0.2 * f["cr"]
