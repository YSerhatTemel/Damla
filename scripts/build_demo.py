"""Bundle the dashboard and recorded seasons into one self-contained HTML file.

    python scripts/build_demo.py      # -> dist/damla-pano-demo.html, dist/artifact/

The page runs without the Python server: it replays the seasons recorded by
``scripts/run_experiments.py`` (results/demo/*.json) and shows the Monte Carlo
comparison from results/e1_summary.json.
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from damla.api.serialize import compact_history, round_floats  # noqa: E402

WEB = ROOT / "damla" / "web"
RESULTS = ROOT / "results"
DIST = ROOT / "dist"
ORDER = ["geleneksel", "takvim", "esik", "damla", "kahin"]


def finite(obj):
    """Replace NaN/inf with None so the bundle is strict JSON (JSON.parse rejects NaN)."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: finite(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [finite(v) for v in obj]
    return obj


def main() -> Path:
    strategies = {}
    for key in ORDER:
        p = RESULTS / "demo" / f"{key}.json"
        if not p.exists():
            continue
        d = json.loads(p.read_text(encoding="utf-8"))
        hist = compact_history(d["history"])
        hist.pop("forecasts", None)
        hist["forecasts"] = [[{"date": f["date"], "et0": f["et0"], "rain": f["rain"]} for f in r["forecast"]]
                             for r in d["history"]]
        strategies[key] = {"label": d["label"], "zones": d["zones"], "config": d["config"],
                           "history": round_floats(hist, 2)}
    experiments = {}
    for name in ("e1_summary", "e2_twin", "e3_sensitivity"):
        p = RESULTS / f"{name}.json"
        if p.exists():
            experiments[name] = round_floats(json.loads(p.read_text(encoding="utf-8")), 4)
    bundle = finite({"default_strategy": "damla", "start_das": 75, "strategies": strategies,
                     "experiments": experiments})

    html = (WEB / "index.html").read_text(encoding="utf-8")
    css = (WEB / "styles.css").read_text(encoding="utf-8")
    js = (WEB / "app.js").read_text(encoding="utf-8")
    data = json.dumps(bundle, ensure_ascii=False, separators=(",", ":"), allow_nan=False).replace("</", "<\\/")
    icon = (WEB / "icon.svg").read_text(encoding="utf-8").replace("\n", "")
    import base64
    icon_uri = "data:image/svg+xml;base64," + base64.b64encode(icon.encode()).decode()
    html = html.replace('<link rel="manifest" href="manifest.webmanifest">\n', "")
    html = html.replace('<link rel="icon" href="icon.svg" type="image/svg+xml">', f'<link rel="icon" href="{icon_uri}">')
    html = html.replace('<link rel="stylesheet" href="styles.css">', f"<style>\n{css}\n</style>")
    standalone = html.replace('<script src="app.js"></script>',
                              f"<script>window.DAMLA_DEMO = {data};</script>\n<script>\n{js}\n</script>")
    DIST.mkdir(exist_ok=True)
    out = DIST / "damla-pano-demo.html"
    out.write_text(standalone, encoding="utf-8")
    # artifact variant: the page fetches its data from a file beside it
    art = DIST / "artifact"
    art.mkdir(exist_ok=True)
    (art / "demo-data.json").write_text(json.dumps(bundle, ensure_ascii=False, separators=(",", ":"), allow_nan=False), encoding="utf-8")
    page = html.replace('<script src="app.js"></script>',
                        f"<script>window.DAMLA_DEMO_URL = 'demo-data.json';</script>\n<script>\n{js}\n</script>")
    (art / "index.html").write_text(page, encoding="utf-8")
    print(f"{out} ({out.stat().st_size / 1024:.0f} KiB, {len(strategies)} strategies); artifact files in {art}")
    return out


if __name__ == "__main__":
    main()
