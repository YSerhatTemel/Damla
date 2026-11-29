"""Run every experiment reported in the thesis and write the results to ``results/``.

    python scripts/run_experiments.py            # all experiments (~10 min on 2 cores)
    python scripts/run_experiments.py --quick    # 6 seeds, for a smoke test

E1  30 seasons x 5 strategies, paired weather (same seeds)          -> e1_runs.csv, e1_summary.json
E2  digital-twin accuracy and the open-loop ablation                 -> e2_twin.json
E3  sensitivity: pump capacity, delivery days, hot-dry climate,
    forecast quality                                                  -> e3_sensitivity.csv/json
E4  six consecutive years, drained vs poorly drained saline land     -> e4_multiyear.json
Demo histories for the dashboard (one season per strategy)          -> demo/*.json
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import sys
import time
from multiprocessing import Pool
from pathlib import Path

import numpy as np
from scipy import stats

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from damla.engine import STRATEGIES, ScenarioConfig, Simulation  # noqa: E402

OUT = ROOT / "results"
METRICS = ["irrigation_mm", "yield_kg_ha", "relative_yield", "deep_percolation_mm", "application_efficiency",
           "irrigation_water_productivity", "stress_days", "events", "ece_end", "wt_min", "rmse_twin", "rmse_raw",
           "runoff_mm", "mpc_solve_ms"]


def run_one(job: dict) -> dict:
    cfg = ScenarioConfig.from_dict(job["config"])
    t0 = time.perf_counter()
    sim = Simulation(cfg)
    sim.run()
    out = {"experiment": job["experiment"], "label": job.get("label", ""), "seed": cfg.seed,
           "strategy": cfg.strategy, "runtime_s": time.perf_counter() - t0}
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
    jobs = []
    for cap in (1000.0, 2200.0):
        for k in ("takvim", "esik", "damla"):
            jobs += [{"experiment": "E3", "label": f"kapasite_{int(cap)}",
                      "config": {"seed": s, "strategy": k, "capacity_m3_day": cap}} for s in seeds]
    for k in ("takvim", "esik", "damla"):
        jobs += [{"experiment": "E3", "label": "teslim_5_7", "config": {"seed": s, "strategy": k,
                                                                         "delivery_pattern": "1111100"}} for s in seeds]
        jobs += [{"experiment": "E3", "label": "akcakale", "config": {"seed": s, "strategy": k, "climate": "akcakale"}}
                 for s in seeds]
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


def jobs_demo(seed):
    return [{"experiment": "DEMO", "keep_history": True, "config": {"seed": seed, "strategy": k}} for k in STRATEGIES]


def ci95(x):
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


def paired_tests(rows, base="damla"):
    out = {}
    by = {(r["strategy"], r["seed"]): r for r in rows}
    seeds = sorted({r["seed"] for r in rows})
    for other in STRATEGIES:
        if other == base:
            continue
        out[other] = {}
        for m in ("irrigation_mm", "yield_kg_ha", "deep_percolation_mm", "irrigation_water_productivity", "stress_days"):
            d = np.array([by[(base, s)][m] - by[(other, s)][m] for s in seeds if (base, s) in by and (other, s) in by])
            if len(d) < 2:
                continue
            lo, hi = ci95(d)
            try:
                p = float(stats.wilcoxon(d).pvalue) if np.any(d != 0) else 1.0
            except ValueError:
                p = float("nan")
            base_mean = float(np.mean([by[(other, s)][m] for s in seeds if (other, s) in by]))
            rel = float(np.mean(d) / base_mean) if m != "stress_days" and abs(base_mean) > 1e-9 else float("nan")
            out[other][m] = {"mean_diff": float(d.mean()), "ci_lo": lo, "ci_hi": hi, "wilcoxon_p": p, "relative": rel}
    return out


def write_csv(path: Path, rows: list[dict], fields: list[str]):
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: (round(v, 4) if isinstance(v, float) else v) for k, v in r.items() if k in fields})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--only", default="E1,E2,E3,E4,DEMO")
    ap.add_argument("--processes", type=int, default=2)
    args = ap.parse_args()
    which = set(args.only.split(","))
    n1, n3, n4 = (6, 4, 1) if args.quick else (30, 10, 3)
    seeds1 = list(range(1, n1 + 1))
    OUT.mkdir(exist_ok=True)
    (OUT / "demo").mkdir(exist_ok=True)

    jobs = []
    if "E1" in which:
        jobs += jobs_e1(seeds1)
    if "E2" in which:
        jobs += jobs_e2(seeds1)
    if "E3" in which:
        jobs += jobs_e3(list(range(1, n3 + 1)))
    if "E4" in which:
        jobs += jobs_e4(list(range(1, n4 + 1)))
    if "DEMO" in which:
        jobs += jobs_demo(seed=3)
    t0 = time.time()
    print(f"{len(jobs)} runs on {args.processes} processes ...", flush=True)
    with Pool(args.processes) as pool:
        results = []
        for i, r in enumerate(pool.imap_unordered(run_one, jobs, chunksize=1)):
            results.append(r)
            if (i + 1) % 25 == 0:
                print(f"  {i + 1}/{len(jobs)} done ({time.time() - t0:.0f} s)", flush=True)
    print(f"finished in {time.time() - t0:.0f} s")

    fields = ["experiment", "label", "seed", "strategy"] + METRICS + ["runtime_s"]
    e1 = [r for r in results if r["experiment"] == "E1"]
    if e1:
        write_csv(OUT / "e1_runs.csv", sorted(e1, key=lambda r: (r["strategy"], r["seed"])), fields)
        json.dump({"by_strategy": aggregate(e1), "paired_vs_damla": paired_tests(e1), "seeds": seeds1},
                  (OUT / "e1_summary.json").open("w", encoding="utf-8"), indent=2, ensure_ascii=False)
    e2 = [r for r in results if r["experiment"] == "E2"]
    if e2:
        dam = [r for r in e1 if r["strategy"] == "damla"]
        both = dam + [{**r, "strategy": "damla_acik_dongu"} for r in e2]
        json.dump({"by_variant": aggregate(both), "paired": paired_tests(both, base="damla")},
                  (OUT / "e2_twin.json").open("w", encoding="utf-8"), indent=2, ensure_ascii=False)
    e3 = [r for r in results if r["experiment"] == "E3"]
    if e3:
        write_csv(OUT / "e3_sensitivity.csv", sorted(e3, key=lambda r: (r["label"], r["strategy"], r["seed"])), fields)
        agg = {}
        for label in sorted({r["label"] for r in e3}):
            agg[label] = aggregate([r for r in e3 if r["label"] == label])
        json.dump(agg, (OUT / "e3_sensitivity.json").open("w", encoding="utf-8"), indent=2, ensure_ascii=False)
    e4 = [r for r in results if r["experiment"] == "E4"]
    if e4:
        json.dump(sorted(e4, key=lambda r: (r["label"], r["strategy"], r["seed"])),
                  (OUT / "e4_multiyear.json").open("w", encoding="utf-8"), ensure_ascii=False)
    for r in results:
        if r["experiment"] == "DEMO":
            json.dump({"strategy": r["strategy"], "label": STRATEGIES[r["strategy"]], "config": r["config"],
                       "zones": r["zones"], "summary": r["summary"], "history": r["history"]},
                      (OUT / "demo" / f"{r['strategy']}.json").open("w", encoding="utf-8"), ensure_ascii=False)
    print("written to", OUT)


if __name__ == "__main__":
    main()
