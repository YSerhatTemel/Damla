"""REST + Server-Sent Events API and static dashboard host.

    python -m damla.api --port 8000

Endpoints (all JSON unless noted)
---------------------------------
GET  /api/health                  liveness probe
GET  /api/meta                    strategies, soils, climates, crop parameters
GET  /api/state                   current snapshot (last day, season summary, MPC plan)
GET  /api/history?since=<t>       column arrays for the charts (incremental with since)
GET  /api/recommendation          today's decision in plain Turkish (for a phone)
GET  /api/experiments             Monte Carlo results from results/*.json, if present
GET  /api/export.csv              daily history as CSV (text/csv)
GET  /api/stream                  SSE: a "snapshot" event, then one "day" event per simulated day
POST /api/sim/reset               body: ScenarioConfig fields -> new simulation
POST /api/sim/step                body: {"days": n}
POST /api/sim/run                 body: {"speed": days_per_second}
POST /api/sim/pause
POST /api/ingest/<zone>           body: {"readings": [{"depth": 0.2, "value": 0.31}, ...]}
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import queue
import threading
import time
from pathlib import Path

from flask import Flask, Response, jsonify, request, send_from_directory

from ..agro.crop import COTTON
from ..agro.soil import SOILS
from ..climate import MGM_NORMALS, MONTHS_TR, get_profile
from ..engine import STRATEGIES, ScenarioConfig, Simulation
from .serialize import compact_day, compact_history, round_floats

WEB_DIR = Path(__file__).resolve().parents[1] / "web"
RESULTS_DIR = Path(__file__).resolve().parents[2] / "results"
VERSION = "1.0.0"


class SimulationService:
    """Owns one simulation and a background stepping thread; thread-safe."""

    def __init__(self, config: ScenarioConfig | None = None):
        self.lock = threading.RLock()
        self.sim = Simulation(config or ScenarioConfig())
        self.running = False
        self.speed = 4.0
        self.subscribers: list[queue.Queue] = []
        self._thread: threading.Thread | None = None

    # -- events ------------------------------------------------------------
    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=500)
        with self.lock:
            self.subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self.lock:
            if q in self.subscribers:
                self.subscribers.remove(q)

    def publish(self, event: str, data: dict) -> None:
        payload = json.dumps(round_floats(data), ensure_ascii=False)
        for q in list(self.subscribers):
            try:
                q.put_nowait((event, payload))
            except queue.Full:
                pass

    # -- control -----------------------------------------------------------
    def reset(self, overrides: dict) -> dict:
        self.pause()
        with self.lock:
            base = self.sim.cfg.to_dict()
            base.update({k: v for k, v in overrides.items() if k in ScenarioConfig.__dataclass_fields__})
            cfg = ScenarioConfig.from_dict(base)
            self.sim = Simulation(cfg)
            snap = self.snapshot()
        self.publish("snapshot", snap)
        return snap

    def step(self, days: int = 1) -> list[dict]:
        out = []
        with self.lock:
            for _ in range(max(0, days)):
                if self.sim.done:
                    break
                rec = self.sim.step()
                day = compact_day(rec)
                out.append(day)
                self.publish("day", {"day": day, "summary": self.sim.summary()["farm"]})
        return out

    def start(self, speed: float | None = None) -> None:
        if speed:
            self.speed = max(0.2, min(float(speed), 60.0))
        if self.running:
            return
        self.running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def pause(self) -> None:
        self.running = False
        t = self._thread
        if t and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=2.0)
        self._thread = None

    def _loop(self) -> None:
        while self.running:
            with self.lock:
                if self.sim.done:
                    self.running = False
                    break
            self.step(1)
            time.sleep(1.0 / self.speed)
        self.publish("status", {"running": False, "done": self.sim.done})

    def snapshot(self) -> dict:
        with self.lock:
            snap = self.sim.snapshot()
            snap["running"] = self.running
            snap["speed"] = self.speed
            snap["last"] = compact_day(snap["last"]) if snap["last"] else None
            snap["start_date"] = self.sim.start.isoformat()
            snap["sowing_date"] = self.sim.sowing.isoformat()
            return snap


def _experiments() -> dict:
    out = {}
    for name in ("e1_summary", "e2_twin", "e3_sensitivity"):
        p = RESULTS_DIR / f"{name}.json"
        if p.exists():
            out[name] = json.loads(p.read_text(encoding="utf-8"))
    return out


def validate_readings(readings) -> list[dict]:
    if not isinstance(readings, list) or not readings or len(readings) > 16:
        raise ValueError("readings boş olmayan bir liste olmalı (en çok 16 okuma)")
    out = []
    for r in readings:
        if not isinstance(r, dict) or "depth" not in r:
            raise ValueError("her okumada depth (sonda derinliği, m) bulunmalı")
        try:
            depth = float(r["depth"])
        except (TypeError, ValueError):
            raise ValueError("depth bir sayı olmalı") from None
        if not 0.0 < depth <= 3.0:
            raise ValueError("depth 0 ile 3 m arasında olmalı")
        value = r.get("value")
        if value is not None:
            try:
                value = float(value)
            except (TypeError, ValueError):
                raise ValueError("value bir sayı ya da null olmalı") from None
            if not 0.0 <= value <= 0.6:
                raise ValueError("value 0 ile 0,6 m³/m³ arasında hacimsel nem olmalı")
        out.append({"depth": depth, "value": value})
    return out


def create_app(service: SimulationService | None = None) -> Flask:
    app = Flask(__name__, static_folder=None)
    svc = service or SimulationService()
    app.config["service"] = svc

    @app.get("/")
    def index():
        return send_from_directory(WEB_DIR, "index.html")

    @app.get("/<path:name>")
    def static_files(name: str):
        if name.startswith("api/"):
            return jsonify({"error": "böyle bir uç nokta yok"}), 404
        return send_from_directory(WEB_DIR, name)

    @app.get("/api/health")
    def health():
        return jsonify({"status": "ok", "version": VERSION})

    @app.get("/api/meta")
    def meta():
        prof = get_profile(svc.sim.cfg.climate)
        return jsonify({
            "version": VERSION,
            "strategies": STRATEGIES,
            "soils": {k: {"label": s.label, "theta_fc": s.theta_fc, "theta_wp": s.theta_wp} for k, s in SOILS.items()},
            "climates": {"sanliurfa": "Şanlıurfa (MGM)", "akcakale": "Güney ova / Akçakale"},
            "crop": {"name": COTTON.name, "season_length": COTTON.season_length, "kc_mid": COTTON.kc_mid,
                     "ky": COTTON.ky, "ece_threshold": COTTON.ece_threshold, "y_max": COTTON.y_max},
            "climate_normals": {"months": MONTHS_TR, "tmax": MGM_NORMALS["tmax"], "rain_mm": MGM_NORMALS["rain_mm"],
                                "et0_reference": list(prof.et0_reference)},
        })

    @app.get("/api/state")
    def state():
        return jsonify(round_floats(svc.snapshot()))

    @app.get("/api/history")
    def history():
        since = request.args.get("since", default=0, type=int)
        with svc.lock:
            hist = svc.sim.history[max(0, since):]
            data = compact_history(hist)
        return jsonify(round_floats({"since": since, **data}))

    @app.get("/api/recommendation")
    def recommendation():
        snap = svc.snapshot()
        last = snap["last"]
        if not last:
            return jsonify({"date": None, "notes": ["Simülasyon henüz başlamadı."], "irrigation": []})
        zones = [{"zone": k, "gross_mm": v["gross"], "m3": round(v["gross"] * z["area_ha"] * 10, 1)}
                 for (k, v), z in zip(last["zones"].items(), snap["zones"])]
        return jsonify({"date": last["date"], "das": last["das"], "stage": last["stage"], "irrigation": zones,
                        "notes": last["notes"], "plan": last["plan"]})

    @app.get("/api/experiments")
    def experiments():
        return jsonify(_experiments())

    @app.get("/api/export.csv")
    def export_csv():
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["tarih", "eks_gun", "evre", "parsel", "et0_mm", "yagis_mm", "sulama_brut_mm", "tukenme_gercek_mm",
                    "tukenme_tahmin_mm", "tukenme_sd_mm", "tukenme_ham_mm", "taw_mm", "raw_mm", "ks", "eta_mm",
                    "derine_sizma_mm", "ece_dS_m", "taban_suyu_m"])
        with svc.lock:
            for r in svc.sim.history:
                for z in r["zones"]:
                    w.writerow([r["date"], r["das"], r["stage"], z["key"], r["weather"]["et0"], r["weather"]["rain"],
                                z["gross"], z["dr_true"], z["dr_est"], z["dr_sd"], z["dr_raw"], z["taw"], z["raw"],
                                z["ks"], z["eta"], z["dp"], z["ece"], z["wt"]])
        return Response(buf.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": "attachment; filename=damla_gecmis.csv"})

    @app.get("/api/stream")
    def stream():
        q = svc.subscribe()

        def gen():
            try:
                yield f"event: snapshot\ndata: {json.dumps(round_floats(svc.snapshot()), ensure_ascii=False)}\n\n"
                while True:
                    try:
                        event, payload = q.get(timeout=15)
                        yield f"event: {event}\ndata: {payload}\n\n"
                    except queue.Empty:
                        yield ": keep-alive\n\n"
            finally:
                svc.unsubscribe(q)

        return Response(gen(), mimetype="text/event-stream",
                        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/api/sim/reset")
    def reset():
        body = request.get_json(silent=True) or {}
        if "strategy" in body and body["strategy"] not in STRATEGIES:
            return jsonify({"error": f"bilinmeyen strateji: {body['strategy']}"}), 400
        try:
            snap = svc.reset(body)
        except (TypeError, ValueError, KeyError) as exc:
            return jsonify({"error": f"geçersiz senaryo: {exc}"}), 400
        return jsonify(round_floats(snap))

    @app.post("/api/sim/step")
    def step():
        body = request.get_json(silent=True) or {}
        try:
            days = int(body.get("days", 1))
        except (TypeError, ValueError):
            days = 0
        if not 1 <= days <= 400:
            return jsonify({"error": "days 1 ile 400 arasında bir tam sayı olmalı"}), 400
        svc.pause()
        out = svc.step(days)
        return jsonify({"stepped": len(out), "t": svc.sim.t, "done": svc.sim.done})

    @app.post("/api/sim/run")
    def run():
        body = request.get_json(silent=True) or {}
        svc.start(body.get("speed"))
        return jsonify({"running": True, "speed": svc.speed})

    @app.post("/api/sim/pause")
    def pause():
        svc.pause()
        return jsonify({"running": False, "t": svc.sim.t})

    @app.post("/api/ingest/<zone>")
    def ingest(zone: str):
        body = request.get_json(silent=True) or {}
        try:
            readings = validate_readings(body.get("readings"))
            with svc.lock:
                svc.sim.ingest(zone, readings)
        except KeyError:
            return jsonify({"error": f"bilinmeyen parsel: {zone}"}), 404
        except (TypeError, ValueError) as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"accepted": len(readings), "zone": zone, "applies_to_t": svc.sim.t}), 202

    return app


def main() -> None:
    ap = argparse.ArgumentParser(description="Damla karar destek sunucusu")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--strategy", default="damla", choices=list(STRATEGIES))
    ap.add_argument("--seed", type=int, default=3)
    ap.add_argument("--warmup", type=int, default=0, help="days to simulate before serving")
    args = ap.parse_args()
    service = SimulationService(ScenarioConfig(seed=args.seed, strategy=args.strategy))
    if args.warmup:
        service.step(args.warmup)
    app = create_app(service)
    print(f"Damla panosu: http://{args.host}:{args.port}")
    app.run(host=args.host, port=args.port, threaded=True, debug=False)


if __name__ == "__main__":
    main()
