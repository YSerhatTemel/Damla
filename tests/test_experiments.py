"""Statistics of the experiment script and the offline demo built from its recordings."""
import csv
import json
from pathlib import Path

import pytest

from damla.engine import STRATEGIES, ScenarioConfig
from scripts import build_demo
from scripts.run_experiments import (MISMATCHES, OPEN_LOOP, add_holm, jobs_e5, jobs_e6, mismatch_summary, paired_tests,
                                     recorded_runs, rival_summary, same_water)

RESULTS = Path(__file__).resolve().parents[1] / "results"


def rows(strategy, irrigation, yields):
    return [{"strategy": strategy, "seed": s, "irrigation_mm": w, "yield_kg_ha": y, "deep_percolation_mm": 1.0,
             "irrigation_water_productivity": y / w, "stress_days": 2.0}
            for s, (w, y) in enumerate(zip(irrigation, yields), 1)]


def test_paired_tests_cover_variants_that_are_not_strategies():
    """E2 compares Damla with its open-loop variant; looping over STRATEGIES used to leave that comparison empty."""
    water = [900.0, 950.0, 1000.0, 1050.0]
    runs = rows("damla", water, [5900.0] * 4) + rows("damla_acik_dongu", [w + 20 + k for k, w in enumerate(water)], [5800.0] * 4)
    out = paired_tests(runs)
    assert list(out) == ["damla_acik_dongu"]
    assert out["damla_acik_dongu"]["irrigation_mm"]["mean_diff"] == pytest.approx(-21.5)
    assert out["damla_acik_dongu"]["yield_kg_ha"]["relative"] == pytest.approx(100 / 5800)
    assert all(t["holm_p"] >= t["wilcoxon_p"] for t in out["damla_acik_dongu"].values())


def test_holm_correction():
    tests = [{"wilcoxon_p": p} for p in (0.01, 0.04, 0.03, 0.005)]
    add_holm(tests)
    assert [t["holm_p"] for t in tests] == pytest.approx([0.03, 0.06, 0.06, 0.02])


def test_gain_at_equal_water_is_interpolated_per_season():
    rule = [{"seed": s, "setting": k, "irrigation_mm": 800.0 + 100 * k, "yield_kg_ha": 5000.0 + 100 * s + 200 * k}
            for s in (1, 2, 3) for k in (0, 1, 2)]  # +200 kg/ha per 100 mm
    damla = [{"seed": 1, "irrigation_mm": 850.0, "yield_kg_ha": 5230.0},  # the rule gives 5200 with this water
             {"seed": 2, "irrigation_mm": 1000.0, "yield_kg_ha": 5610.0},  # 5600
             {"seed": 3, "irrigation_mm": 1100.0, "yield_kg_ha": 5720.0}]  # more than any setting uses: 5700
    out = same_water(damla, rule)
    assert out["mean_diff"] == pytest.approx((30 + 10 + 20) / 3)
    assert out["setting"] == pytest.approx((0.5 + 2 + 2) / 3) and out["outside"] == 1


def test_every_e5_setting_is_a_scenario_field():
    """ScenarioConfig.from_dict() drops unknown keys: a misspelt name would run the default rule ten times."""
    jobs = jobs_e5([1], [1])
    assert len(jobs) == 4 * 3 * 10
    for job in jobs:
        config = ScenarioConfig.from_dict(job["config"]).to_dict()
        assert all(config[name] == value for name, value in job["config"].items())


def test_every_e6_field_is_a_scenario_field():
    jobs = jobs_e6([1, 2])
    assert len(jobs) == 6 * 2 * (2 + 3 * 10)
    assert {json.dumps(j["config"]["field_mismatch"]) for j in jobs} == {json.dumps(m) for m in MISMATCHES.values()}
    for job in jobs:
        config = ScenarioConfig.from_dict(job["config"])
        config.validate()
        assert all(config.to_dict()[name] == value for name, value in job["config"].items())


@pytest.mark.skipif(not (RESULTS / "e6_mismatch.json").exists(), reason="results/e6_mismatch.json is not present")
def test_recorded_e6_summary_matches_the_recorded_runs():
    with (RESULTS / "e6_mismatch_runs.csv").open(encoding="utf-8") as f:
        runs = [{k: v if k in ("label", "rule") else float(v or "nan") for k, v in r.items()} for r in csv.DictReader(f)]
    recorded = json.loads((RESULTS / "e6_mismatch.json").read_text(encoding="utf-8"))["scenarios"]
    again = mismatch_summary(runs)["scenarios"]
    assert recorded.keys() == again.keys() == MISMATCHES.keys()
    for label, scenario in recorded.items():
        assert scenario["mismatch"] == MISMATCHES[label] and len([r for r in runs if (r["label"], r["rule"]) == (label, OPEN_LOOP)]) == scenario["n"]
        for m, t in scenario["closed_minus_open"].items():
            assert again[label]["closed_minus_open"][m] == pytest.approx(t, rel=1e-3, abs=1e-3)
        for rule, r in scenario["rules"].items():
            assert again[label]["rules"][rule]["same_water"] == pytest.approx(r["same_water"], rel=1e-3, abs=1e-3)


@pytest.mark.skipif(not (RESULTS / "e5_rival.json").exists(), reason="results/e5_rival.json is not present")
def test_recorded_e5_summary_matches_the_recorded_runs():
    """The summary also contains the Damla runs of E1 and E3: it must not be left behind when those change."""
    recorded = json.loads((RESULTS / "e5_rival.json").read_text(encoding="utf-8"))
    again = rival_summary(*recorded_runs(RESULTS))
    for label, scenario in recorded["scenarios"].items():
        for rule, r in scenario["rules"].items():
            assert again["scenarios"][label]["rules"][rule]["same_water"] == pytest.approx(r["same_water"], rel=1e-3, abs=1e-3)


@pytest.mark.skipif(not (RESULTS / "demo" / "damla.json").exists(), reason="results/demo is not present")
def test_offline_demo_has_every_recorded_season(tmp_path, monkeypatch):
    monkeypatch.setattr(build_demo, "DIST", tmp_path)
    page = build_demo.main().read_text(encoding="utf-8")
    bundle = json.loads((tmp_path / "artifact" / "demo-data.json").read_text(encoding="utf-8"), parse_constant=pytest.fail)
    assert bundle["strategies"].keys() == STRATEGIES.keys()
    assert all(s["history"]["zones"]["A"].keys() == build_demo.ZONE_COLUMNS for s in bundle["strategies"].values())
    assert "e1_summary" in bundle["experiments"]
    assert "window.DAMLA_DEMO = {" in page and 'src="app.js"' not in page  # one file, without requests


def test_demo_refuses_a_recording_without_the_twins_estimates(tmp_path, monkeypatch):
    """The dashboard would show empty cards: seasons recorded by older versions have to be recorded again."""
    (tmp_path / "demo").mkdir()
    (tmp_path / "demo" / "esik.json").write_text('{"history": [{"zones": [{"dr_est": 1.0}]}]}', encoding="utf-8")
    monkeypatch.setattr(build_demo, "RESULTS", tmp_path)
    with pytest.raises(SystemExit, match="taw_est"):
        build_demo.main()
