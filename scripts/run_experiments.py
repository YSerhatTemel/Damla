"""Run every experiment reported in the thesis and write the results to ``results/``.

    python scripts/run_experiments.py            # all experiments (4,063 runs)
    python scripts/run_experiments.py --quick    # fewer seeds, for a smoke test; writes to results/quick/

E1  30 seasons x 5 strategies, paired weather (same seeds)          -> e1_runs.csv, e1_summary.json
E2  digital-twin accuracy and the open-loop ablation                 -> e2_twin.json
E3  sensitivity: pump capacity, delivery days, hot-dry climate,
    forecast quality                                                  -> e3_sensitivity.csv/json
E4  six consecutive years, drained vs poorly drained saline land     -> e4_multiyear.json
E5  Damla against well-tuned rules at equal water: the calendar
    with 10 factors, the threshold rule with 10 triggers, read from
    the raw probes or from the twin                                   -> e5_rival_runs.csv, e5_rival.json
E6  the same comparison, and the open-loop twin, in fields that do not
    follow the twin's equations (shallow roots, cracks, ...)          -> e6_mismatch_runs.csv, e6_mismatch.json
Demo histories for the dashboard (one season per strategy)          -> demo/*.json
Environment of every run (git commit, Python, NumPy/SciPy versions)  -> provenance.json

The MPC solves a MILP with HiGHS (bundled with SciPy).  Different SciPy
versions can return different near-optimal plans: the irrigation depth of a
single season moves by up to about 6 %, 30-season means by about 0.1 %.
Install requirements-lock.txt to reproduce numbers exactly.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import math
import os
import platform
import subprocess
import sys
import time
from dataclasses import replace
from importlib import metadata
from multiprocessing import Pool
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from damla.engine import STRATEGIES, ScenarioConfig, Simulation  # noqa: E402

RESULTS = ROOT / "results"
SOLVER_LIMIT_S = 60.0  # instead of the controller's 1 s: a slow or busy computer must not change the results
METRICS = ["irrigation_mm", "yield_kg_ha", "relative_yield", "deep_percolation_mm", "application_efficiency",
           "irrigation_water_productivity", "stress_days", "events", "ece_end", "wt_min", "rmse_twin", "rmse_raw",
           "runoff_mm", "mpc_solve_ms"]
SCENARIOS = {  # what differs from the base case of E1
    "kapasite_1000": {"capacity_m3_day": 1000.0},
    "kapasite_2200": {"capacity_m3_day": 2200.0},
    "teslim_5_7": {"delivery_pattern": "1111100"},
    "akcakale": {"climate": "akcakale"},
}
RIVAL_SCENARIOS = {"temel": {}, **{k: SCENARIOS[k] for k in ("teslim_5_7", "kapasite_1000", "akcakale")}}
TRIGGERS = [k / 10 for k in range(1, 11)]  # fraction of RAW
RIVAL_RULES = {  # rule: configuration, the setting that is varied, its values
    "takvim": ({"strategy": "takvim"}, "calendar_factor", [0.8, 0.9, 1.0, 1.1, 1.2, 1.35, 1.5, 1.75, 2.0, 2.5]),
    "esik_sonda": ({"strategy": "esik", "threshold_source": "sonda"}, "threshold_trigger", TRIGGERS),
    "esik_ikiz": ({"strategy": "esik", "threshold_source": "ikiz"}, "threshold_trigger", TRIGGERS),
}
RIVAL_METRICS = ["irrigation_mm", "yield_kg_ha", "deep_percolation_mm", "stress_days", "events"]
# E6: errors in the model of the twin, the MPC and the rules.  The sizes were fixed before the first run.
MISMATCHES = {
    "kok": {"root_depth": 0.75},  # roots stop at 0.9 m (compacted layer) instead of 1.2 m
    "stres": {"p_shift": -0.15},  # stress starts at a depletion fraction of 0.50 instead of 0.65
    "gelisim": {"early_days": 10},  # the canopy closes ten days before the FAO-56 calendar
    "kacak": {"bypass": 0.15},  # 15 % of the irrigation runs past the roots through cracks in the clay
    "profil": {"profile": 0.5},  # the root zone is wetter at the top, where the probes are, than at the bottom
}
MISMATCHES["hepsi"] = {k: v for m in MISMATCHES.values() for k, v in m.items()}
OPEN_LOOP = "damla_acik_dongu"
TWIN_METRICS = ["rmse_twin", "rmse_raw"]


def run_one(job: dict) -> dict:
    cfg = ScenarioConfig.from_dict(job["config"])
    t0 = time.perf_counter()
    sim = Simulation(replace(cfg, mpc_weights={"time_limit": SOLVER_LIMIT_S, **cfg.mpc_weights}))
    sim.run()
    out = {"experiment": job["experiment"], "label": job.get("label", ""), "seed": cfg.seed,
           "strategy": cfg.strategy, "rule": job.get("rule", ""), "setting": job.get("setting", ""),
           "runtime_s": time.perf_counter() - t0}
    if cfg.years > 1:
        years = []
        for y in range(cfg.years):
            s = sim.summary(season=y)["farm"]
            recs = [r for r in sim.history if r["season"] == y]
            years.append({"year": y + 1, **{k: s[k] for k in ("irrigation_mm", "yield_kg_ha", "deep_percolation_mm",
                                                               "wt_min", "ece_end")},
                          "ece_max": max(np.mean([z["ece"] for z in r["zones"]]) for r in recs),
                          "wt_mean": float(np.mean([np.mean([z["wt"] for z in r["zones"]]) for r in recs])),
                          "rain_mm": float(sum(r["weather"]["rain"] for r in recs))})
        weekly = []
        for i in range(0, len(sim.history), 7):
            r = sim.history[i]
            weekly.append({"date": r["date"], "wt": round(float(np.mean([z["wt"] for z in r["zones"]])), 3),
                           "ece": round(float(np.mean([z["ece"] for z in r["zones"]])), 3)})
        out.update({"years": years, "weekly": weekly})
    else:
        farm = sim.summary()["farm"]
        out.update({k: farm.get(k, float("nan")) for k in METRICS})
        if job.get("keep_history"):
            out["history"] = sim.history
            out["zones"] = sim.snapshot()["zones"]
            out["summary"] = sim.summary()
            out["config"] = cfg.to_dict()
    return out


def jobs_e1(seeds):
    return [{"experiment": "E1", "config": {"seed": s, "strategy": k}} for s in seeds for k in STRATEGIES]


def jobs_e2(seeds):
    return [{"experiment": "E2", "label": "acik_dongu", "config": {"seed": s, "strategy": "damla", "assimilate": False}}
            for s in seeds]


def jobs_e3(seeds):
    jobs = [{"experiment": "E3", "label": label, "config": {"seed": s, "strategy": k, **extra}}
            for label, extra in SCENARIOS.items() for k in ("takvim", "esik", "damla") for s in seeds]
    for scale in (0.0, 2.0):
        jobs += [{"experiment": "E3", "label": f"tahmin_hata_{scale:g}",
                  "config": {"seed": s, "strategy": "damla", "forecast_error_scale": scale}} for s in seeds]
    return jobs


def jobs_e4(seeds):
    jobs = []
    for label, extra in (("iyi_drenaj", {"drainage": "iyi", "wt0": 2.0, "ec_gw0": 3.0}),
                         ("zayif_drenaj_tuzlu", {"drainage": "zayif", "wt0": 1.6, "ec_gw0": 6.0})):
        for k in ("geleneksel", "takvim", "damla"):
            jobs += [{"experiment": "E4", "label": label, "config": {"seed": s, "strategy": k, "years": 6, **extra}}
                     for s in seeds]
    return jobs


def jobs_e5(seeds_base, seeds_other):
    return [{"experiment": "E5", "label": label, "rule": rule, "setting": value,
             "config": {"seed": s, **config, name: value, **extra}}
            for label, extra in RIVAL_SCENARIOS.items() for rule, (config, name, values) in RIVAL_RULES.items()
            for value in values for s in (seeds_base if label == "temel" else seeds_other)]


def jobs_e6(seeds):
    fields = {label: {"field_mismatch": m} for label, m in MISMATCHES.items()}
    jobs = [{"experiment": "E6", "label": label, "rule": rule, "config": {"seed": s, "strategy": "damla", **twin, **extra}}
            for label, extra in fields.items() for rule, twin in (("damla", {}), (OPEN_LOOP, {"assimilate": False}))
            for s in seeds]
    return jobs + [{"experiment": "E6", "label": label, "rule": rule, "setting": value,
                    "config": {"seed": s, **config, name: value, **extra}}
                   for label, extra in fields.items() for rule, (config, name, values) in RIVAL_RULES.items()
                   for value in values for s in seeds]


def jobs_demo(seed):
    return [{"experiment": "DEMO", "keep_history": True, "config": {"seed": seed, "strategy": k}} for k in STRATEGIES]


def run_time(job: dict) -> int:
    """Relative run time: the MPC strategies solve a MILP every day, multi-year runs have more days."""
    cfg = job["config"]
    return cfg.get("years", 1) * (8 if cfg["strategy"] in ("damla", "kahin") else 1)


def ci95(x):
    from scipy import stats  # imported here: the worker processes never need it and it is slow to load
    x = np.asarray([v for v in x if not (isinstance(v, float) and math.isnan(v))], dtype=float)
    if len(x) < 2:
        return float("nan"), float("nan")
    m = x.mean()
    h = stats.t.ppf(0.975, len(x) - 1) * x.std(ddof=1) / math.sqrt(len(x))
    return float(m - h), float(m + h)


def aggregate(rows, key="strategy"):
    out = {}
    for k in sorted({r[key] for r in rows}):
        sub = [r for r in rows if r[key] == k]
        out[k] = {"n": len(sub)}
        for m in METRICS:
            vals = [r[m] for r in sub if m in r and not (isinstance(r[m], float) and math.isnan(r[m]))]
            if vals:
                lo, hi = ci95(vals)
                out[k][m] = {"mean": float(np.mean(vals)), "sd": float(np.std(vals, ddof=1)) if len(vals) > 1 else 0.0,
                             "ci_lo": lo, "ci_hi": hi, "min": float(np.min(vals)), "max": float(np.max(vals))}
    return out


def paired_difference(a, b) -> dict:
    """Mean of ``a - b`` over paired seasons, its 95 % confidence interval and the Wilcoxon signed-rank test."""
    from scipy import stats
    a, b = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
    d = a - b
    lo, hi = ci95(d)
    return {"mean_diff": float(d.mean()), "ci_lo": lo, "ci_hi": hi,
            "wilcoxon_p": float(stats.wilcoxon(d).pvalue) if np.any(d != 0) else 1.0,
            "relative": float(d.mean() / b.mean()) if abs(b.mean()) > 1e-9 else float("nan")}


def add_holm(tests: list[dict]) -> None:
    """Holm-Bonferroni correction for one family of tests: adds ``holm_p`` to each of them."""
    worst = 0.0
    for rank, t in enumerate(sorted(tests, key=lambda t: t["wilcoxon_p"])):
        worst = max(worst, min(1.0, (len(tests) - rank) * t["wilcoxon_p"]))
        t["holm_p"] = worst


def paired_tests(rows, base="damla"):
    """``base`` against every other strategy or variant in ``rows``, season by season."""
    out = {}
    by = {(r["strategy"], r["seed"]): r for r in rows}
    seeds = sorted({r["seed"] for r in rows})
    for other in dict.fromkeys(r["strategy"] for r in rows if r["strategy"] != base):
        common = [s for s in seeds if (base, s) in by and (other, s) in by]
        out[other] = {}
        for m in ("irrigation_mm", "yield_kg_ha", "deep_percolation_mm", "irrigation_water_productivity", "stress_days"):
            if len(common) < 2:
                continue
            out[other][m] = paired_difference([by[(base, s)][m] for s in common], [by[(other, s)][m] for s in common])
            if m == "stress_days":  # a percentage of a few days says nothing
                out[other][m]["relative"] = float("nan")
    add_holm([t for tests in out.values() for t in tests.values()])
    return out


def same_water(damla: list[dict], rule: list[dict]) -> dict:
    """Paired yield gain [kg/ha] of Damla over one rule at equal water.

    In every season the rule's runs give its yield as a function of water; the yield is interpolated at the water
    Damla used.  This needs no "best" setting, whose choice would favour one side.  ``setting`` is the mean setting
    that uses Damla's water.  ``outside`` counts the seasons in which Damla used more or less water than the rule
    with any setting; the nearest run stands in for them.
    """
    ours, theirs, settings, outside = [], [], [], 0
    for d in damla:
        water, yields, values = zip(*sorted((r["irrigation_mm"], r["yield_kg_ha"], r["setting"])
                                            for r in rule if r["seed"] == d["seed"]))
        ours.append(d["yield_kg_ha"])
        theirs.append(float(np.interp(d["irrigation_mm"], water, yields)))
        settings.append(float(np.interp(d["irrigation_mm"], water, values)))
        outside += not water[0] <= d["irrigation_mm"] <= water[-1]
    return {**paired_difference(ours, theirs), "setting": float(np.mean(settings)), "outside": outside}


def rival_summary(rows: list[dict], damla: list[dict], scenarios=RIVAL_SCENARIOS) -> dict:
    """E5 per scenario: each rule's water-yield curve and Damla's gain over it at equal water.

    ``damla`` are the Damla runs of the same scenarios and seeds, from E1 and E3.
    """
    def means(runs):
        return {m: float(np.mean([r[m] for r in runs])) for m in RIVAL_METRICS}

    out = {}
    for label in scenarios:
        seeds = {r["seed"] for r in rows if r["label"] == label}
        ours = [r for r in damla if r["label"] == label and r["seed"] in seeds]
        rules = {}
        for rule, (_, _, values) in RIVAL_RULES.items():
            runs = [r for r in rows if r["label"] == label and r["rule"] == rule]
            rules[rule] = {"curve": [{"setting": v, **means([r for r in runs if r["setting"] == v])} for v in values],
                           "same_water": same_water(ours, runs)}
        out[label] = {"n": len(ours), "damla": means(ours), "rules": rules}
    add_holm([rule["same_water"] for s in out.values() for rule in s["rules"].values()])
    return {"scenarios": out}


def mismatch_summary(rows: list[dict]) -> dict:
    """E6 per kind of model error: the comparison of E5, and what the probe readings correct (closed - open loop)."""
    def means(runs):
        return {m: float(np.mean([r[m] for r in runs])) for m in RIVAL_METRICS + TWIN_METRICS}

    closed, opened = ([r for r in rows if r["rule"] == rule] for rule in ("damla", OPEN_LOOP))
    out = rival_summary([r for r in rows if r["rule"] in RIVAL_RULES], closed, MISMATCHES)
    tests = []
    for label, scenario in out["scenarios"].items():
        a, b = (sorted((r for r in runs if r["label"] == label), key=lambda r: r["seed"]) for runs in (closed, opened))
        paired = {m: paired_difference([r[m] for r in a], [r[m] for r in b]) for m in ("irrigation_mm", "yield_kg_ha")}
        scenario.update({"mismatch": MISMATCHES[label], "damla": means(a), "open_loop": means(b), "closed_minus_open": paired})
        tests += paired.values()
    add_holm(tests)
    return out


def provenance(args: argparse.Namespace) -> dict:
    """Where and with what a set of results was produced."""
    def git(*cmd):
        try:
            return subprocess.run(["git", *cmd], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
        except (OSError, subprocess.CalledProcessError):
            return None

    def version(pkg):
        try:
            return metadata.version(pkg)
        except metadata.PackageNotFoundError:
            return None

    changed = git("status", "--porcelain", "--", "damla", "scripts")  # uncommitted code changes
    return {
        "created": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "git_commit": git("rev-parse", "HEAD"),
        "code_modified": None if changed is None else bool(changed),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "cpu_count": os.cpu_count(),
        "packages": {p: version(p) for p in ("numpy", "scipy")},
        "args": {k: v for k, v in vars(args).items() if k != "out"},
    }


def write_provenance(out: Path, experiments: set[str], info: dict) -> None:
    """Record the environment per experiment, so a partial rerun (--only E1) keeps the others' entries."""
    path = out / "provenance.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    for name in sorted(experiments):
        data[name] = info
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def write_csv(path: Path, rows: list[dict], fields: list[str]):
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: (round(v, 4) if isinstance(v, float) else v) for k, v in r.items() if k in fields})


def recorded_runs(out: Path) -> tuple[list[dict], list[dict]]:
    """The rule runs of E5, and the Damla runs of E1 and E3 that they are compared with, from the CSV files."""
    def read(name):
        with (out / name).open(encoding="utf-8") as f:
            return [{**r, "label": r["label"] or "temel", "seed": int(r["seed"]), **{m: float(r[m]) for m in RIVAL_METRICS}}
                    for r in csv.DictReader(f)]

    rules = [{**r, "setting": float(r["setting"])} for r in read("e5_rival_runs.csv")]
    return rules, [r for name in ("e1_runs.csv", "e3_sensitivity.csv") for r in read(name) if r["strategy"] == "damla"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true", help="fewer seeds, for a smoke test")
    ap.add_argument("--only", default="E1,E2,E3,E4,E5,E6,DEMO")
    ap.add_argument("--out", type=Path, default=None, help="output folder (default: results/; with --quick results/quick/)")
    ap.add_argument("--processes", type=int, default=max(2, (os.cpu_count() or 2) // 2),
                    help="parallel runs (default: half the logical processors)")
    args = ap.parse_args()
    which = set(args.only.split(","))
    out = args.out or (RESULTS / "quick" if args.quick else RESULTS)
    if "E2" in which and "E1" not in which:
        ap.error("E2 compares its runs with the Damla runs of E1: use --only E1,E2")
    if "E5" in which and not all(e in which or (out / f).exists()
                                 for e, f in (("E1", "e1_runs.csv"), ("E3", "e3_sensitivity.csv"))):
        ap.error("E5 compares the rules with the Damla runs of E1 and E3: run them first or add them to --only")
    info = provenance(args)
    n1, n3, n4 = (6, 4, 1) if args.quick else (30, 10, 3)
    seeds1 = list(range(1, n1 + 1))
    (out / "demo").mkdir(parents=True, exist_ok=True)

    jobs = []
    if "E1" in which:
        jobs += jobs_e1(seeds1)
    if "E2" in which:
        jobs += jobs_e2(seeds1)
    if "E3" in which:
        jobs += jobs_e3(list(range(1, n3 + 1)))
    if "E4" in which:
        jobs += jobs_e4(list(range(1, n4 + 1)))
    if "E5" in which:
        jobs += jobs_e5(seeds1, list(range(1, n3 + 1)))
    if "E6" in which:
        jobs += jobs_e6(list(range(1, (2 if args.quick else n3) + 1)))
    if "DEMO" in which:
        jobs += jobs_demo(seed=3)
    t0 = time.time()
    print(f"{len(jobs)} runs on {args.processes} processes ...", flush=True)
    # Longest runs first, so that no process is left alone with a six-year run at the end.  The results go back
    # into job order: means are then summed in the same order, and come out identical, every time.
    order = sorted(range(len(jobs)), key=lambda i: -run_time(jobs[i]))
    results = [None] * len(jobs)
    with Pool(args.processes) as pool:
        for n, (i, r) in enumerate(zip(order, pool.imap(run_one, [jobs[i] for i in order])), 1):
            results[i] = r
            if n % 25 == 0:
                print(f"  {n}/{len(jobs)} done ({time.time() - t0:.0f} s)", flush=True)
    print(f"finished in {time.time() - t0:.0f} s")

    fields = ["experiment", "label", "seed", "strategy"] + METRICS + ["runtime_s"]
    e1 = [r for r in results if r["experiment"] == "E1"]
    if e1:
        write_csv(out / "e1_runs.csv", sorted(e1, key=lambda r: (r["strategy"], r["seed"])), fields)
        json.dump({"by_strategy": aggregate(e1), "paired_vs_damla": paired_tests(e1), "seeds": seeds1},
                  (out / "e1_summary.json").open("w", encoding="utf-8"), indent=2, ensure_ascii=False)
    e2 = [r for r in results if r["experiment"] == "E2"]
    if e2:
        dam = [r for r in e1 if r["strategy"] == "damla"]
        both = dam + [{**r, "strategy": "damla_acik_dongu"} for r in e2]
        json.dump({"by_variant": aggregate(both), "paired": paired_tests(both)},
                  (out / "e2_twin.json").open("w", encoding="utf-8"), indent=2, ensure_ascii=False)
    e3 = [r for r in results if r["experiment"] == "E3"]
    if e3:
        write_csv(out / "e3_sensitivity.csv", sorted(e3, key=lambda r: (r["label"], r["strategy"], r["seed"])), fields)
        agg = {}
        for label in sorted({r["label"] for r in e3}):
            agg[label] = aggregate([r for r in e3 if r["label"] == label])
        json.dump(agg, (out / "e3_sensitivity.json").open("w", encoding="utf-8"), indent=2, ensure_ascii=False)
    e4 = [r for r in results if r["experiment"] == "E4"]
    if e4:
        json.dump(sorted(e4, key=lambda r: (r["label"], r["strategy"], r["seed"])),
                  (out / "e4_multiyear.json").open("w", encoding="utf-8"), ensure_ascii=False)
    e5 = [r for r in results if r["experiment"] == "E5"]
    if e5:
        write_csv(out / "e5_rival_runs.csv", e5, ["label", "rule", "setting", "seed"] + RIVAL_METRICS)
    if all((out / f).exists() for f in ("e1_runs.csv", "e3_sensitivity.csv", "e5_rival_runs.csv")):
        # from the files, so that it also stays up to date when only E1 or E3 were run again
        json.dump(rival_summary(*recorded_runs(out)), (out / "e5_rival.json").open("w", encoding="utf-8"),
                  indent=2, ensure_ascii=False)
    e6 = [r for r in results if r["experiment"] == "E6"]
    if e6:
        write_csv(out / "e6_mismatch_runs.csv", e6, ["label", "rule", "setting", "seed"] + RIVAL_METRICS + TWIN_METRICS)
        json.dump(mismatch_summary(e6), (out / "e6_mismatch.json").open("w", encoding="utf-8"), indent=2, ensure_ascii=False)
    for r in results:
        if r["experiment"] == "DEMO":
            json.dump({"strategy": r["strategy"], "label": STRATEGIES[r["strategy"]], "config": r["config"],
                       "zones": r["zones"], "summary": r["summary"], "history": r["history"]},
                      (out / "demo" / f"{r['strategy']}.json").open("w", encoding="utf-8"), ensure_ascii=False)
    write_provenance(out, {r["experiment"] for r in results}, info)
    print("written to", out)


if __name__ == "__main__":
    main()
