"""End-to-end behaviour of the simulation engine."""
import math

import pytest

from damla.agro.soil import SOILS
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


@pytest.mark.parametrize("horizon", [1, 3, 5, 10])
def test_mpc_runs_with_any_planning_horizon(horizon):
    """The seasonal look-ahead used to index a 7-day list and crashed for horizons shorter than a week."""
    sim = Simulation(ScenarioConfig(seed=1, strategy="damla", horizon=horizon, delivery_pattern="1111100"))
    recs = sim.run(20)
    assert len(recs) == 20
    assert all(len(row) == horizon for row in recs[-1]["decision"]["plan"])


def test_rival_settings_reach_the_strategy():
    """from_dict() ignores unknown keys, so a misspelt setting would silently test the default rule."""
    rule = Simulation(ScenarioConfig.from_dict({"strategy": "esik", "threshold_trigger": 0.4, "threshold_source": "ikiz"})).strategy
    assert (rule.trigger, rule.source) == (0.4, "ikiz")
    assert Simulation(ScenarioConfig.from_dict({"strategy": "takvim", "calendar_factor": 1.3})).strategy.factor == 1.3


def test_records_hold_the_twins_own_estimates():
    """The dashboard shows these: they come from the nominal soil and the ensemble, not from the hidden field."""
    sim = Simulation(ScenarioConfig(seed=3, strategy="esik"))
    days = sim.run(100)
    for spec, last in zip(sim.cfg.zones, days[-1]["zones"]):
        assert last["taw_est"] == pytest.approx(SOILS[spec.soil_key].taw(last["zr"]), abs=0.2)
        assert last["taw_est"] != last["taw"]  # the true soil differs
        assert 0 < last["raw_est"] < last["taw_est"] and 0 < last["eta_est"] <= last["etc_est"]
    etc, etc_est = (sum(z[k] for d in days for z in d["zones"]) for k in ("etc", "etc_est"))
    assert etc_est == pytest.approx(etc, rel=0.1)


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


def test_a_zone_with_real_probes_never_falls_back_to_the_virtual_ones():
    """A day without readings used to be filled, without a word, with readings of the virtual field."""
    sim = Simulation(ScenarioConfig(seed=1, strategy="esik"))
    sim.run(5)
    sim.ingest("A", [{"depth": 0.2, "value": 0.33}])
    first, *silent = sim.run(5)
    assert [p["flag"] for p in first["zones"][0]["probes"]] == ["ingested"]
    for day in silent:
        a, b = day["zones"][0], day["zones"][1]
        assert a["probes"] == [] and any("okuması gelmedi" in alert for alert in a["alerts"])
        assert len(b["probes"]) == 3  # the other zones keep their virtual probes
    assert silent[-1]["zones"][0]["dr_raw"] is None  # the raw-probe rule does not act on an old reading for ever
    assert silent[-1]["zones"][0]["dr_sd"] > first["zones"][0]["dr_sd"]  # and the twin says that it knows less


def test_field_mismatch_changes_the_field_but_not_the_nominal_model():
    """Experiment E6: the hidden field gets other equations, the twin keeps its own and is not told."""
    plain = Simulation(ScenarioConfig(seed=1, strategy="takvim"))
    base = plain.run(120)
    for settings, column, smaller in (({"root_depth": 0.75}, "zr", True), ({"p_shift": -0.15}, "raw", True),
                                      ({"early_days": 10}, "kc", False), ({"bypass": 0.15}, "perc", False)):
        sim = Simulation(ScenarioConfig(seed=1, strategy="takvim", field_mismatch=settings))
        day, was = sim.run(70)[-1]["zones"][0], base[69]["zones"][0]
        if column == "perc":
            day, was = ({column: sum(z["perc"] for r in s.history[:70] for z in r["zones"])} for s in (sim, plain))
        assert (day[column] < was[column]) if smaller else (day[column] > was[column]), settings
        assert sim.zones[0].enkf.crop == plain.zones[0].enkf.crop
        assert sim.zones[0].enkf.zr == pytest.approx(base[69]["zones"][0]["zr"], abs=1e-3)
    probes = Simulation(ScenarioConfig(seed=1, strategy="takvim", field_mismatch={"profile": 0.5})).run(120)[-1]["zones"][0]
    assert probes["dr_true"] == base[-1]["zones"][0]["dr_true"]  # the same field, read differently:
    for wet, even in zip(probes["probes"][:2], base[-1]["zones"][0]["probes"][:2]):
        assert wet["value"] is None or wet["value"] > even["value"]  # above the middle of the root zone


def test_settings_are_validated():
    with pytest.raises(ValueError, match="bypas"):
        Simulation(ScenarioConfig(field_mismatch={"bypas": 0.1}))
    with pytest.raises(ValueError, match="kahin"):  # the oracle knows the field, so the field must follow its model
        Simulation(ScenarioConfig(strategy="kahin", field_mismatch={"bypass": 0.1}))
    with pytest.raises(ValueError, match="key"):
        Simulation(ScenarioConfig(zones=[ScenarioConfig().zones[0]] * 2))
    with pytest.raises(ValueError, match="capacity_m3_day"):
        Simulation(ScenarioConfig(capacity_m3_day=float("nan")))


def test_config_roundtrip():
    cfg = ScenarioConfig(seed=7, strategy="takvim", capacity_m3_day=1200)
    again = ScenarioConfig.from_dict(cfg.to_dict())
    assert again == cfg


def test_multi_year_runs_track_seasons():
    sim = Simulation(ScenarioConfig(seed=1, strategy="takvim", years=2))
    sim.run()
    assert {r["season"] for r in sim.history} == {0, 1}
    assert math.isfinite(sim.summary(season=1)["farm"]["yield_kg_ha"])
