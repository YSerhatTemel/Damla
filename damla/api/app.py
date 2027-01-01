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

Invalid requests get 4xx with {"error": "..."}.  Every POST changes the
simulation, so it is refused when it comes from a page of another site and,
if the server has a token, without ``Authorization: Bearer <token>``.
Reading needs no token.  A server that other computers can reach (``--host``)
always has a token.
"""
from __future__ import annotations

import argparse
import csv
import hmac
import io
import math
import os
import queue
import re
import secrets
import threading
from pathlib import Path
from urllib.parse import urlsplit

from flask import Flask, Response, abort, jsonify, request, send_from_directory
from flask.json.provider import DefaultJSONProvider
from werkzeug.exceptions import HTTPException

from .. import __version__
from ..agro.soil import SOILS
from ..climate import MGM_NORMALS, MONTHS_TR, get_profile
from ..engine import STRATEGIES, ScenarioConfig, Simulation
from .serialize import (compact_day, compact_history, dashboard_meta, load_experiments, round_floats, strict_dumps,
                        to_json)

WEB_DIR = Path(__file__).resolve().parents[1] / "web"
SOURCE_ROOT = Path(__file__).resolve().parents[2]
LOOPBACK = ("127.0.0.1", "localhost", "::1")
MAX_BODY_BYTES = 64 * 1024


def default_results_dir() -> Path:
    """Experiment results: $DAMLA_RESULTS_DIR, else the checkout's results/, else ./results (installed package)."""
    env = os.environ.get("DAMLA_RESULTS_DIR")
    if env:
        return Path(env)
    if (SOURCE_ROOT / "pyproject.toml").is_file():
        return SOURCE_ROOT / "results"
    return Path.cwd() / "results"


class SimulationService:
    """Owns one simulation and a background stepping thread; thread-safe."""

    def __init__(self, config: ScenarioConfig | None = None):
        self.lock = threading.RLock()
        self.sim = Simulation(config or ScenarioConfig())
        self.running = False
        self.speed = 4.0
        self.subscribers: list[queue.Queue] = []
        self._control = threading.Lock()  # guards running/_thread/_stop; never held while stepping
        self._thread: threading.Thread | None = None
        self._stop: threading.Event | None = None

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
        if not self.subscribers:
            return
        payload = to_json(round_floats(data))
        for q in list(self.subscribers):
            try:
                q.put_nowait((event, payload))
            except queue.Full:
                pass

    # -- control -----------------------------------------------------------
    def reset(self, overrides: dict) -> dict:
        """Start a new season; an invalid setting raises ValueError and leaves the current one running."""
        unknown = sorted(set(overrides) - set(ScenarioConfig.__dataclass_fields__))
        if unknown:
            raise ValueError(f"bilinmeyen alan: {', '.join(unknown)}")
        sim = Simulation(ScenarioConfig.from_dict({**self.sim.cfg.to_dict(), **overrides}))
        self.pause()
        with self.lock:
            self.sim = sim
            snap = self.snapshot()
        self.publish("snapshot", snap)
        return snap

    def step(self, days: int = 1) -> list[dict]:
        out = []
        with self.lock:
            for _ in range(max(0, days)):
                if self.sim.done:
                    break
                day = compact_day(self.sim.step())
                out.append(day)
                if self.subscribers:  # the season summary grows with the history: skip it when nobody listens
                    self.publish("day", {"day": day, "summary": self.sim.summary()["farm"]})
        return out

    def start(self, speed: float | None = None) -> None:
        if speed:
            self.speed = max(0.2, min(float(speed), 60.0))
        with self._control:
            if self.running:
                return
            self.running = True
            self._stop = stop = threading.Event()
            self._thread = threading.Thread(target=self._loop, args=(stop,), name="damla-loop", daemon=True)
            self._thread.start()

    def pause(self) -> None:
        """Stop the background loop; its wait between days is interrupted, so this returns at once."""
        with self._control:
            self.running = False
            stop, t = self._stop, self._thread
            self._thread = None
        if stop is not None:
            stop.set()
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=5.0)

    def _loop(self, stop: threading.Event) -> None:
        # Each loop owns its stop event: a loop that outlives pause() checks it under the lock
        # and exits without stepping, so two loops can never advance the simulation together.
        try:
            while not stop.is_set():
                with self.lock:
                    if stop.is_set() or self.sim.done:
                        break
                    self.step(1)
                stop.wait(1.0 / self.speed)
        finally:
            with self._control:
                current = self._stop is stop
                if current:
                    self.running = False
            if current:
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


class StrictJSONProvider(DefaultJSONProvider):
    """JSON responses without NaN/Infinity, which ``JSON.parse`` in the browser rejects."""

    def dumps(self, obj, **kwargs) -> str:
        return strict_dumps(super().dumps, obj, **kwargs)


def request_object() -> dict:
    """The JSON object in the request body; an empty body counts as {}."""
    if not request.get_data():
        return {}
    body = request.get_json(force=True, silent=True)
    if not isinstance(body, dict):
        abort(400, "istek gövdesi bir JSON nesnesi olmalı")
    return body


def from_another_site() -> bool:
    """Whether a page of another site sent the request; programs that are not browsers send neither header.

    ``Sec-Fetch-Site`` is the browser's own answer and also holds behind a proxy.  Browsers leave it out for plain
    http to other computers; then the address of the page must be the address of this server.
    """
    site, origin = request.headers.get("Sec-Fetch-Site"), request.headers.get("Origin")
    if site:
        return site not in ("same-origin", "none")
    return origin is not None and urlsplit(origin).netloc != request.host


def create_app(service: SimulationService | None = None, results_dir: Path | None = None,
               token: str | None = None) -> Flask:
    app = Flask(__name__, static_folder=None)
    app.json = StrictJSONProvider(app)
    app.config["MAX_CONTENT_LENGTH"] = MAX_BODY_BYTES
    svc = service or SimulationService()
    app.config["service"] = svc
    results = Path(results_dir) if results_dir else default_results_dir()

    @app.before_request
    def guard_changes():
        if request.method in ("GET", "HEAD", "OPTIONS"):
            return
        if from_another_site():
            abort(403, "başka bir siteden gelen istek reddedildi")
        given = request.headers.get("Authorization", "")
        if token and not hmac.compare_digest(given.encode(), f"Bearer {token}".encode()):
            abort(401, "değişiklik için anahtar gerekli; panoyu sunucunun yazdığı anahtarlı adresle açın")

    @app.errorhandler(HTTPException)
    def json_error(exc: HTTPException):
        if not request.path.startswith("/api/"):
            return exc
        return jsonify({"error": exc.description}), exc.code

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
        return jsonify({"status": "ok", "version": __version__})

    @app.get("/api/meta")
    def meta():
        prof = get_profile(svc.sim.cfg.climate)
        return jsonify({
            "version": __version__,
            **dashboard_meta(),
            "soils": {k: {"label": s.label, "theta_fc": s.theta_fc, "theta_wp": s.theta_wp} for k, s in SOILS.items()},
            "climates": {"sanliurfa": "Şanlıurfa (MGM)", "akcakale": "Güney ova / Akçakale"},
            "climate_normals": {"months": MONTHS_TR, "tmax": MGM_NORMALS["tmax"], "rain_mm": MGM_NORMALS["rain_mm"],
                                "et0_reference": list(prof.et0_reference)},
        })

    @app.get("/api/state")
    def state():
        return jsonify(round_floats(svc.snapshot()))

    @app.get("/api/history")
    def history():
        since = request.args.get("since", default=0, type=int)
        with svc.lock:  # only for the copy: past days never change, so formatting them need not block the simulation
            hist = svc.sim.history[max(0, since):]
        return jsonify(round_floats({"since": since, **compact_history(hist)}))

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
        return jsonify(load_experiments(results))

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
                yield f"event: snapshot\ndata: {to_json(round_floats(svc.snapshot()))}\n\n"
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
        body = request_object()
        try:
            snap = svc.reset(body)
        except (TypeError, ValueError) as exc:
            abort(400, f"geçersiz senaryo: {exc}")
        return jsonify(round_floats(snap))

    @app.post("/api/sim/step")
    def step():
        days = request_object().get("days", 1)
        if type(days) is not int or not 1 <= days <= 400:
            abort(400, "days 1 ile 400 arasında bir tam sayı olmalı")
        svc.pause()
        out = svc.step(days)
        return jsonify({"stepped": len(out), "t": svc.sim.t, "done": svc.sim.done})

    @app.post("/api/sim/run")
    def run():
        speed = request_object().get("speed", svc.speed)
        if type(speed) not in (int, float) or not 0 < speed < math.inf:
            abort(400, "speed 0'dan büyük bir sayı olmalı (gün/saniye)")
        svc.start(speed)
        return jsonify({"running": True, "speed": svc.speed})

    @app.post("/api/sim/pause")
    def pause():
        svc.pause()
        return jsonify({"running": False, "t": svc.sim.t})

    @app.post("/api/ingest/<zone>")
    def ingest(zone: str):
        body = request_object()
        try:
            readings = validate_readings(body.get("readings"))
            with svc.lock:
                svc.sim.ingest(zone, readings)
        except KeyError:
            abort(404, f"bilinmeyen parsel: {zone}")
        except (TypeError, ValueError) as exc:
            abort(400, str(exc))
        return jsonify({"accepted": len(readings), "zone": zone, "applies_to_t": svc.sim.t}), 202

    return app


def main() -> None:
    ap = argparse.ArgumentParser(description="Damla karar destek sunucusu")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--strategy", default="damla", choices=list(STRATEGIES))
    ap.add_argument("--seed", type=int, default=3)
    ap.add_argument("--warmup", type=int, default=0, help="days to simulate before serving")
    ap.add_argument("--results", type=Path, default=None,
                    help="folder with e1_summary.json etc. (default: $DAMLA_RESULTS_DIR, the checkout's results/ or ./results)")
    ap.add_argument("--token", default=os.environ.get("DAMLA_TOKEN"),
                    help="required to change the simulation (default: $DAMLA_TOKEN; generated if --host opens the server "
                         "to other computers)")
    args = ap.parse_args()
    if args.token and not re.fullmatch(r"[A-Za-z0-9_-]+", args.token):
        ap.error("--token may only contain letters without accents, digits, - and _")
    token = args.token or (None if args.host in LOOPBACK else secrets.token_urlsafe(16))
    service = SimulationService(ScenarioConfig(seed=args.seed, strategy=args.strategy))
    if args.warmup:
        service.step(args.warmup)
    app = create_app(service, results_dir=args.results, token=token)
    host = f"[{args.host}]" if ":" in args.host else args.host
    print(f"Damla panosu: http://{host}:{args.port}" + (f"/#anahtar={token}" if token else ""))
    if args.host in ("0.0.0.0", "::"):
        print("Başka bir cihazdan açarken adrese bu bilgisayarın ağ adresini yazın. Anahtarsız açanlar panoyu yalnızca izler.")
    app.run(host=args.host, port=args.port, threaded=True, debug=False)


if __name__ == "__main__":
    main()
