"""The code must still reproduce the recorded experiment results (results/*.csv)."""
import csv
from pathlib import Path

import pytest

from damla.engine import ScenarioConfig, Simulation
from scripts.run_experiments import MISMATCHES, RIVAL_RULES, RIVAL_SCENARIOS

RESULTS = Path(__file__).resolve().parents[1] / "results"
E1, E5, E6 = RESULTS / "e1_runs.csv", RESULTS / "e5_rival_runs.csv", RESULTS / "e6_mismatch_runs.csv"

# Rule strategies are deterministic for a seed.  The MPC solves a MILP with the HiGHS version bundled with SciPy,
# and another version may return another, equally good plan: over 30 seasons the irrigation of a single season
# moved by up to 5.6 % and its yield by up to 0.5 %.
TOLERANCE = {"takvim": (1e-6, 1e-6), "esik": (1e-6, 1e-6), "damla": (0.06, 0.005)}


def season(**config) -> dict:
    """Farm totals of one season; the solver gets enough time even on a slow computer."""
    sim = Simulation(ScenarioConfig(mpc_weights={"time_limit": 60.0}, **config))
    sim.run()
    return sim.summary()["farm"]


@pytest.mark.skipif(not E1.exists(), reason="results/e1_runs.csv is not present")
@pytest.mark.parametrize("strategy", list(TOLERANCE))
def test_recorded_e1_run_is_reproduced(strategy):
    with E1.open(encoding="utf-8") as f:
        recorded = next(r for r in csv.DictReader(f) if (r["strategy"], r["seed"]) == (strategy, "1"))
    farm = season(seed=1, strategy=strategy)
    irr_tol, yield_tol = TOLERANCE[strategy]
    assert farm["irrigation_mm"] == pytest.approx(float(recorded["irrigation_mm"]), rel=irr_tol, abs=1e-3)
    assert farm["yield_kg_ha"] == pytest.approx(float(recorded["yield_kg_ha"]), rel=yield_tol, abs=1e-3)


@pytest.mark.skipif(not E5.exists(), reason="results/e5_rival_runs.csv is not present")
@pytest.mark.parametrize("rule, setting, label", [("takvim", 1.35, "kapasite_1000"), ("esik_sonda", 0.5, "teslim_5_7"),
                                                  ("esik_ikiz", 0.7, "temel")])
def test_recorded_e5_run_is_reproduced(rule, setting, label):
    with E5.open(encoding="utf-8") as f:
        recorded = next(r for r in csv.DictReader(f)
                        if (r["rule"], float(r["setting"]), r["label"], r["seed"]) == (rule, setting, label, "2"))
    config, name, _ = RIVAL_RULES[rule]
    farm = season(seed=2, **config, **{name: setting}, **RIVAL_SCENARIOS[label])
    for metric in ("irrigation_mm", "yield_kg_ha", "deep_percolation_mm"):
        assert farm[metric] == pytest.approx(float(recorded[metric]), rel=1e-6, abs=1e-3), metric


@pytest.mark.skipif(not E6.exists(), reason="results/e6_mismatch_runs.csv is not present")
@pytest.mark.parametrize("label", list(MISMATCHES))
def test_recorded_e6_run_is_reproduced(label):
    with E6.open(encoding="utf-8") as f:
        recorded = next(r for r in csv.DictReader(f)
                        if (r["rule"], r["setting"], r["label"], r["seed"]) == ("esik_ikiz", "0.5", label, "3"))
    farm = season(seed=3, strategy="esik", threshold_source="ikiz", threshold_trigger=0.5, field_mismatch=MISMATCHES[label])
    for metric in ("irrigation_mm", "yield_kg_ha", "deep_percolation_mm", "rmse_twin"):
        assert farm[metric] == pytest.approx(float(recorded[metric]), rel=1e-6, abs=1e-3), metric
