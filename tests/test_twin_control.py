"""Digital twin (EnKF) and controllers."""
import datetime as dt

import numpy as np
import pytest

from damla.agro.crop import COTTON
from damla.agro.soil import SOILS
from damla.agro.water_balance import DRIP, GroundwaterParams
from damla.control.base import DecisionContext, ZoneView, allocate_capacity
from damla.control.mpc import MPCController
from damla.control.rules import ThresholdDrip, TraditionalFurrow
from damla.engine import ScenarioConfig, Simulation
from damla.sim.sensors import ProbeReading
from damla.sim.weather import ForecastDay
from damla.twin.enkf import ZoneEnKF


@pytest.fixture(scope="module")
def damla_season():
    sim = Simulation(ScenarioConfig(seed=21, strategy="damla"))
    sim.run()
    return sim


def test_enkf_beats_raw_probes(damla_season):
    farm = damla_season.summary()["farm"]
    assert farm["rmse_twin"] < 0.75 * farm["rmse_raw"]


def test_enkf_learns_parameters_within_reported_uncertainty(damla_season):
    for z in damla_season.zones:
        s = z.enkf.summary()
        true_offset = (z.params_true.soil.theta_fc - z.params_nominal.soil.theta_fc
                       + np.mean([p.bias + p.drift for p in z.instruments.probes]))
        assert abs(s["bias"] - true_offset) <= 3 * s["bias_sd"] + 0.005
        assert s["kc_mult"] == pytest.approx(z.params_true.kc_mult, abs=0.04)


def test_enkf_rejects_spike():
    soil = SOILS["harran_kil"]
    f = ZoneEnKF(soil, COTTON, GroundwaterParams(), 1.2, das0=60, dr0=40, dsub0=0, seed=1)
    theta = soil.theta_fc - f.dr.mean() / (1000 * f.zr)
    info = f.analyze([ProbeReading(0.2, theta), ProbeReading(0.4, theta + 0.15, "spike"), ProbeReading(0.6, None)])
    assert info.rejected == [0.4]
    assert info.used == 1


def _ctx(das=80, caps=(1500.0,) * 7, dr=(60.0, 60.0, 60.0), et0=8.0, rain=0.0):
    soil = SOILS["harran_kil"]
    zones = [ZoneView(key=k, name=f"Parsel {k}", area_ha=5.0, soil=soil, zs=1.2, dr=d, dr_sd=3.0, dsub=0.0,
                      kc_mult=1.0, zr=1.2, ece=3.0, wt=2.5, dr_raw=d) for k, d in zip("ABC", dr)]
    date = dt.date(2026, 7, 20)
    fc = [ForecastDay(date=date + dt.timedelta(days=k), lead=k, et0=et0, rain=rain if k == 0 else 0.0,
                      rain_prob=0.1, tmax=38) for k in range(7)]
    return DecisionContext(t=0, date=date, das=das, crop=COTTON, zones=zones, forecast=fc, capacity_m3=list(caps),
                           method=DRIP, et0_climatology=lambda doy: et0)


def test_mpc_respects_farm_capacity():
    ctx = _ctx(dr=(90.0, 90.0, 90.0), caps=(1000.0,) * 7)
    dec = MPCController().decide(ctx)
    for k in range(7):
        used = sum(dec.plan_gross_mm[z][k] * 5.0 * 10.0 for z in range(3))
        assert used <= 1000.0 + 1e-3


def test_mpc_never_irrigates_on_days_without_delivery():
    caps = (1500.0, 0.0, 0.0, 1500.0, 1500.0, 1500.0, 1500.0)
    dec = MPCController().decide(_ctx(caps=caps))
    for z in range(3):
        assert dec.plan_gross_mm[z][1] == 0 and dec.plan_gross_mm[z][2] == 0


def test_mpc_pre_irrigates_before_delivery_outage():
    """With water unavailable on days 1-3, today's irrigation must be larger than with free delivery."""
    free = MPCController().decide(_ctx(dr=(50.0, 50.0, 50.0), caps=(3000.0,) * 7))
    outage = MPCController().decide(_ctx(dr=(50.0, 50.0, 50.0), caps=(3000.0, 0.0, 0.0, 0.0, 3000.0, 3000.0, 3000.0)))
    assert sum(outage.gross_mm) > sum(free.gross_mm)


def test_mpc_skips_irrigation_when_soil_is_wet():
    dec = MPCController().decide(_ctx(dr=(5.0, 5.0, 5.0), et0=4.0))
    assert sum(dec.gross_mm) == 0


def test_mpc_leaching_mode_keeps_soil_wetter():
    ctx = _ctx(dr=(40.0, 40.0, 40.0), caps=(6000.0,) * 7, et0=5.0)
    ctx.et0_climatology = lambda doy: 5.0
    normal = MPCController().decide(ctx)
    for z in ctx.zones:
        z.ece = 6.0
    leach = MPCController().decide(ctx)
    total = lambda d: sum(sum(row) for row in d.plan_gross_mm)  # noqa: E731
    assert total(leach) > total(normal)
    assert any("yıkama" in n for n in leach.notes)


def test_mpc_builds_storage_before_a_capacity_shortfall():
    """Seasonal look-ahead: a pump that cannot meet peak demand makes the plan fill the soil earlier."""
    roomy = _ctx(dr=(40.0, 40.0, 40.0), caps=(3000.0,) * 7, et0=3.0)
    roomy.et0_climatology = lambda doy: 3.0  # demand later in the season stays below capacity
    tight = _ctx(dr=(40.0, 40.0, 40.0), caps=(3000.0,) * 7, et0=3.0)
    tight.et0_climatology = lambda doy: 18.0  # coming weeks exceed the zone's pump share
    a, b = MPCController().decide(roomy), MPCController().decide(tight)
    total = lambda d: sum(sum(row) for row in d.plan_gross_mm)  # noqa: E731
    assert total(b) > total(a)
    assert any("yedek su" in n for n in b.notes)


def test_threshold_rule_and_capacity_allocation():
    granted = allocate_capacity([30, 30, 30], [5, 5, 5], 2000, priority=[0.1, 0.9, 0.5])
    assert granted[1] == pytest.approx(30) and granted[2] == pytest.approx(10) and granted[0] == 0
    dec = ThresholdDrip().decide(_ctx(dr=(20.0, 120.0, 20.0)))
    assert dec.gross_mm[1] > 0 and dec.gross_mm[0] == 0


def test_traditional_reproduces_field_measurements():
    """Akın & Şimşek (2021): 7 irrigations, ~2,000 mm, application efficiency 35-43 %."""
    sim = Simulation(ScenarioConfig(seed=3, strategy="geleneksel"))
    sim.run()
    farm = sim.summary()["farm"]
    assert farm["irrigation_mm"] == pytest.approx(1980)
    assert farm["events"] == 7
    assert 0.22 <= farm["application_efficiency"] <= 0.45
    assert 4800 <= farm["yield_kg_ha"] <= 6000


def test_traditional_calendar():
    s = TraditionalFurrow()
    ctx = _ctx(das=-7)
    assert s.decide(ctx).gross_mm == [270.0] * 3
