"""Compact, chart-friendly representations of the simulation history.

The dashboard needs column arrays (one list per quantity) rather than one
dict per day; the same format is produced for the live API and for the
offline demo bundle.
"""
from __future__ import annotations

ZONE_FIELDS = ["gross", "dr_true", "dr_est", "dr_sd", "dr_raw", "taw", "raw", "zr", "ks", "eta", "etc", "dp", "perc",
               "ece", "ece_est", "wt", "kc_est", "kc_true", "bias_est", "cr"]


def compact_day(rec: dict) -> dict:
    """One simulated day -> compact record (scalars per zone)."""
    w = rec["weather"]
    return {
        "t": rec["t"], "date": rec["date"], "das": rec["das"], "stage": rec["stage"], "season": rec["season"],
        "et0": w["et0"], "rain": w["rain"], "tmax": w["tmax"], "tmin": w["tmin"], "rh": w["rh_mean"],
        "heat": w["heatwave"], "cap": rec["capacity_m3"], "used": rec["used_m3"],
        "zones": {z["key"]: {**{f: z.get(f) for f in ZONE_FIELDS},
                             "probes": [p["value"] for p in z["probes"]],
                             "flags": [p["flag"] for p in z["probes"]],
                             "rejected": z["rejected"], "alerts": z["alerts"]} for z in rec["zones"]},
        "notes": rec["decision"]["notes"],
        "plan": rec["decision"]["plan"],
        "forecast": [{"date": f["date"], "et0": f["et0"], "rain": f["rain"], "tmax": f["tmax"]} for f in rec["forecast"]],
    }


def compact_history(history: list[dict]) -> dict:
    """List of day records -> column arrays."""
    days = [compact_day(r) for r in history]
    out = {
        "days": {k: [d[k] for d in days] for k in ("t", "date", "das", "stage", "season", "et0", "rain", "tmax", "tmin",
                                                    "rh", "heat", "cap", "used")},
        "zones": {},
        "notes": [d["notes"] for d in days],
        "plans": [d["plan"] for d in days],
        "forecasts": [d["forecast"] for d in days],
    }
    if days:
        for key in days[0]["zones"]:
            zcols = {f: [d["zones"][key][f] for d in days] for f in ZONE_FIELDS}
            zcols["probes"] = [d["zones"][key]["probes"] for d in days]
            zcols["flags"] = [d["zones"][key]["flags"] for d in days]
            zcols["alerts"] = [d["zones"][key]["alerts"] for d in days]
            out["zones"][key] = zcols
    return out


def round_floats(obj, nd: int = 3):
    """Recursively round floats to keep JSON payloads small."""
    if isinstance(obj, float):
        return round(obj, nd)
    if isinstance(obj, list):
        return [round_floats(v, nd) for v in obj]
    if isinstance(obj, dict):
        return {k: round_floats(v, nd) for k, v in obj.items()}
    return obj
