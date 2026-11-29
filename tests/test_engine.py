"""End-to-end behaviour of the simulation engine."""
import math

import pytest

from damla.engine import STRATEGIES, ScenarioConfig, Simulation


def test_same_seed_same_result():
    a = Simulation(ScenarioConfig(seed=4, strategy="esik")); a.run()
    b = Simulation(ScenarioConfig(seed=4, strategy="esik")); b.run()
    fa, fb = a.summary()["farm"], b.summary()["farm"]
    assert fa.keys() == fb.keys()
    for k in fa:
        assert (math.isnan(fa[k]) and math.isnan(fb[k])) or fa[k] == fb[k], k


@pytest.mark.parametrize("strategy", list(STRATEGIES))
def test_every_strategy_runs_a_season(strategy):
    sim = Simulation(ScenarioConfig(seed=2, strategy=strategy))
    sim.run()
    assert sim.done and len(sim.history) == sim.n_days
    farm = sim.summary()["farm"]
    for key in ("irrigation_mm", "yield_kg_ha", "deep_percolation_mm", "relative_yield"):
        assert math.isfinite(farm[key])
    assert 0 < farm["relative_yield"] <= 1


def test_smart_irrigation_saves_water_against_farmer_practice():
    trad = Simulation(ScenarioConfig(seed=8, strategy="geleneksel")); trad.run()
    mpc = Simulation(ScenarioConfig(seed=8, strategy="damla")); mpc.run()
    t, m = trad.summary()["farm"], mpc.summary()["farm"]
    assert m["irrigation_mm"] < 0.6 * t["irrigation_mm"]
    assert m["deep_percolation_mm"] < 0.1 * t["deep_percolation_mm"]
    assert m["yield_kg_ha"] >= t["yield_kg_ha"]


def test_snapshot_and_ingest():
    sim = Simulation(ScenarioConfig(seed=1, strategy="damla"))
    sim.run(5)
    sim.ingest("A", [{"depth": 0.2, "value": 0.33}, {"depth": 0.4, "value": 0.34}, {"depth": 0.6, "value": None}])
    rec = sim.step()
    probes = rec["zones"][0]["probes"]
    assert probes[0]["flag"] == "ingested" and probes[0]["value"] == pytest.approx(0.33)
    snap = sim.snapshot()
    assert snap["t"] == 6 and snap["last"]["date"] == rec["date"]
    assert snap["plan"] is None or len(snap["plan"]["gross"]) == 3


def test_config_roundtrip():
    cfg = ScenarioConfig(seed=7, strategy="takvim", capacity_m3_day=1200)
    again = ScenarioConfig.from_dict(cfg.to_dict())
    assert again == cfg


def test_multi_year_runs_track_seasons():
    sim = Simulation(ScenarioConfig(seed=1, strategy="takvim", years=2))
    sim.run()
    assert {r["season"] for r in sim.history} == {0, 1}
    assert math.isfinite(sim.summary(season=1)["farm"]["yield_kg_ha"])
