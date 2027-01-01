"""Bundle the dashboard and recorded seasons into one self-contained HTML file.

    python scripts/build_demo.py      # -> dist/damla-pano-demo.html, dist/artifact/

The page runs without the Python server: it replays the seasons recorded by
``scripts/run_experiments.py`` (results/demo/*.json) and shows the Monte Carlo
comparisons from the other files in results/.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from damla.api.serialize import (KNOWN_FIELDS, compact_history, dashboard_meta, finite, load_experiments,  # noqa: E402
                                 round_floats)

WEB = ROOT / "damla" / "web"
RESULTS = ROOT / "results"
DIST = ROOT / "dist"
ORDER = ["geleneksel", "takvim", "esik", "damla", "kahin"]
ZONE_COLUMNS = {*KNOWN_FIELDS, "probes", "depths", "flags", "dr_true", "taw", "ece"}  # what the dashboard reads


def main() -> Path:
    strategies = {}
    for key in ORDER:
        p = RESULTS / "demo" / f"{key}.json"
        if not p.exists():
            continue
        d = json.loads(p.read_text(encoding="utf-8"))
        missing = set(KNOWN_FIELDS) - d["history"][0]["zones"][0].keys()
        if missing:
            sys.exit(f"{p} comes from an older version, without {', '.join(sorted(missing))}.  "
                     "Record it again: python scripts/run_experiments.py --only DEMO")
        hist = compact_history(d["history"])
        hist["forecasts"] = [[{k: f[k] for k in ("date", "et0", "rain")} for f in day] for day in hist["forecasts"]]
        hist["zones"] = {z: {k: v for k, v in cols.items() if k in ZONE_COLUMNS} for z, cols in hist["zones"].items()}
        strategies[key] = {"label": d["label"], "zones": d["zones"], "config": d["config"],
                           "history": round_floats(hist, 2)}
    bundle = finite({"default_strategy": "damla", "start_das": 75, "meta": dashboard_meta(), "strategies": strategies,
                     "experiments": round_floats(load_experiments(RESULTS), 4)})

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
