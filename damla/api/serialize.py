"""Compact, chart-friendly representations of the simulation history.

The dashboard needs column arrays (one list per quantity) rather than one
dict per day; the same format is produced for the live API and for the
offline demo bundle.

Season metrics are NaN when they are undefined (no MPC solve times for a rule
strategy, no in-season day before sowing).  ``JSON.parse`` in the browser
rejects ``NaN``, so every payload is encoded by :func:`strict_dumps`, which
turns NaN and infinities into ``null``.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

from ..agro.crop import COTTON
from ..control.mpc import MPCWeights
from ..control.rules import LAST_IRRIGATION_BEFORE_HARVEST
from ..engine import STRATEGIES

# What a real installation also knows: decisions, measurements and the twin's estimates ...
KNOWN_FIELDS = ["gross", "zr", "dr_est", "dr_sd", "dr_raw", "taw_est", "raw_est", "etc_est", "eta_est", "dp_est",
                "ece_est", "wt_meas", "kc_est", "bias_est"]
# ... and the hidden state of the virtual field, which the dashboard shows only in the curves named "Gerçek".
TRUTH_FIELDS = ["dr_true", "taw", "raw", "ks", "eta", "etc", "dp", "perc", "ece", "wt", "kc_true", "cr"]
ZONE_FIELDS = KNOWN_FIELDS + TRUTH_FIELDS
EXPERIMENT_FILES = ("e1_summary", "e2_twin", "e3_sensitivity", "e5_rival", "e6_mismatch")


def dashboard_meta() -> dict:
    """Names and crop constants the dashboard needs, so that they are written down only once."""
    return {
        "strategies": STRATEGIES,
        "crop": {"name": COTTON.name, "season_length": COTTON.season_length, "kc_mid": COTTON.kc_mid, "ky": COTTON.ky,
                 "ece_threshold": COTTON.ece_threshold, "ece_warning": MPCWeights.leach_trigger_ece,
                 "y_max": COTTON.y_max, "irrigation_end": COTTON.season_length - LAST_IRRIGATION_BEFORE_HARVEST},
    }


def load_experiments(results_dir: Path) -> dict:
    """The experiment summaries that exist in ``results_dir``."""
    files = {name: results_dir / f"{name}.json" for name in EXPERIMENT_FILES}
    return {name: json.loads(p.read_text(encoding="utf-8")) for name, p in files.items() if p.exists()}


def probe_status(probe: dict, rejected: list[float]) -> str:
    """ok | ingested | missing | rejected.  Only the filter can tell a faulty reading: a real probe has no flag."""
    if probe["value"] is None:
        return "missing"
    if probe["depth"] in rejected:
        return "rejected"
    return "ingested" if probe["flag"] == "ingested" else "ok"


def compact_day(rec: dict) -> dict:
    """One simulated day -> compact record (scalars per zone)."""
    w = rec["weather"]
    return {
        "t": rec["t"], "date": rec["date"], "das": rec["das"], "stage": rec["stage"], "season": rec["season"],
        "et0": w["et0"], "rain": w["rain"], "tmax": w["tmax"], "tmin": w["tmin"], "rh": w["rh_mean"],
        "heat": w["heatwave"], "cap": rec["capacity_m3"], "used": rec["used_m3"],
        "zones": {z["key"]: {**{f: z.get(f) for f in ZONE_FIELDS},
                             "probes": [p["value"] for p in z["probes"]],
                             "depths": [p["depth"] for p in z["probes"]],
                             "flags": [probe_status(p, z["rejected"]) for p in z["probes"]],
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
        out["zones"] = {key: {f: [d["zones"][key][f] for d in days] for f in first}
                        for key, first in days[0]["zones"].items()}
    return out


def finite(obj):
    """Replace NaN and infinities with None, recursively, so the result is strict JSON."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: finite(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [finite(v) for v in obj]
    return obj


def round_floats(obj, nd: int = 3):
    """Recursively round floats to keep JSON payloads small; NaN and infinities become None."""
    if isinstance(obj, float):
        return round(obj, nd) if math.isfinite(obj) else None
    if isinstance(obj, (list, tuple)):
        return [round_floats(v, nd) for v in obj]
    if isinstance(obj, dict):
        return {k: round_floats(v, nd) for k, v in obj.items()}
    return obj


def strict_dumps(dumps, obj, **kwargs) -> str:
    """Encode with ``dumps`` (json.dumps or compatible), never writing ``NaN``/``Infinity``."""
    try:
        return dumps(obj, allow_nan=False, **kwargs)
    except ValueError:  # an undefined metric in the payload: only then pay for a cleaned copy
        return dumps(finite(obj), allow_nan=False, **kwargs)


def to_json(obj) -> str:
    """Strict JSON text, e.g. for Server-Sent Events."""
    return strict_dumps(json.dumps, obj, ensure_ascii=False)
