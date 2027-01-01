"""REST/SSE API."""
import json
import re
import threading
import time

import pytest

from damla.api.app import WEB_DIR, SimulationService, create_app
from damla.api.serialize import KNOWN_FIELDS, TRUTH_FIELDS, probe_status, round_floats
from damla.engine import STRATEGIES, ScenarioConfig


def strict_loads(text: str):
    """json.loads that rejects NaN and Infinity, as the browser's JSON.parse does."""
    def reject(token):
        raise ValueError(f"not valid JSON: {token}")
    return json.loads(text, parse_constant=reject)


@pytest.fixture()
def client():
    app = create_app(SimulationService(ScenarioConfig(seed=2, strategy="esik")))
    app.testing = True
    return app.test_client()


def test_round_floats_turns_nan_and_inf_into_null():
    assert round_floats({"a": float("nan"), "b": [float("inf"), 1.23456], "c": (2.0,)}) == {
        "a": None, "b": [None, 1.235], "c": [2.0]}


@pytest.mark.parametrize("strategy", list(STRATEGIES))
def test_live_payloads_are_strict_json(strategy):
    """Undefined metrics (no MPC solve time, no in-season day yet) must reach the browser as null, not NaN."""
    svc = SimulationService(ScenarioConfig(seed=2, strategy=strategy))
    client = create_app(svc).test_client()
    events = svc.subscribe()
    client.post("/api/sim/step", json={"days": 1})
    for path in ("/api/state", "/api/history", "/api/recommendation", "/api/meta", "/api/experiments"):
        strict_loads(client.get(path).get_data(as_text=True))
    event, payload = events.get_nowait()
    assert event == "day"
    assert strict_loads(payload)["summary"]["relative_yield"] is None  # day 1 is before sowing


def test_health_and_meta(client):
    assert client.get("/api/health").get_json()["status"] == "ok"
    meta = client.get("/api/meta").get_json()
    assert "damla" in meta["strategies"] and meta["crop"]["ece_threshold"] == 7.7
    assert meta["crop"]["irrigation_end"] == meta["crop"]["season_length"] - 15
    assert len(meta["climate_normals"]["et0_reference"]) == 12


def test_step_state_and_history(client):
    r = client.post("/api/sim/step", json={"days": 12})
    assert r.status_code == 200 and r.get_json()["t"] == 12
    state = client.get("/api/state").get_json()
    assert state["t"] == 12 and state["last"]["t"] == 11
    hist = client.get("/api/history").get_json()
    assert len(hist["days"]["date"]) == 12
    assert set(hist["zones"]) == {"A", "B", "C"}
    assert hist["zones"]["A"].keys() >= {*KNOWN_FIELDS, *TRUTH_FIELDS, "probes", "depths", "flags"}
    assert all(len(column) == 12 for column in hist["zones"]["A"].values())
    inc = client.get("/api/history?since=10").get_json()
    assert len(inc["days"]["date"]) == 2


def test_probe_status_is_what_the_filter_decided():
    """The simulator knows which readings are faulty; a real field does not, so its flag must not be shown."""
    spike = {"depth": 0.4, "value": 0.45, "flag": "spike"}
    assert probe_status(spike, rejected=[0.4]) == "rejected"
    assert probe_status(spike, rejected=[]) == "ok"  # the filter used it
    assert probe_status({"depth": 0.2, "value": 0.30, "flag": "ok"}, rejected=[0.2]) == "rejected"
    assert probe_status({"depth": 0.6, "value": None, "flag": "missing"}, rejected=[]) == "missing"
    assert probe_status({"depth": 0.6, "value": 0.3, "flag": "ingested"}, rejected=[]) == "ingested"


def test_dashboard_reads_the_hidden_field_only_for_the_truth_curves():
    """Everything else on the page has to be available for a real field as well."""
    js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    columns = set(re.findall(r"(?:\bc|zones\[\w+\])\.(\w+)", js))
    assert columns & set(TRUTH_FIELDS) == {"dr_true", "taw", "ece"}
    assert columns >= {"dr_est", "taw_est", "etc_est", "wt_meas"}


def test_reset_validates_strategy(client):
    assert client.post("/api/sim/reset", json={"strategy": "uydurma"}).status_code == 400
    ok = client.post("/api/sim/reset", json={"strategy": "damla", "seed": 5}).get_json()
    assert ok["strategy"] == "damla" and ok["t"] == 0


def test_step_bounds(client):
    assert client.post("/api/sim/step", json={"days": 0}).status_code == 400
    assert client.post("/api/sim/step", json={"days": 10000}).status_code == 400
    assert client.post("/api/sim/step", json={"days": "bir hafta"}).status_code == 400


def test_recommendation(client):
    client.post("/api/sim/step", json={"days": 3})
    rec = client.get("/api/recommendation").get_json()
    assert rec["date"] and len(rec["irrigation"]) == 3


def test_ingest_validation(client):
    good = {"readings": [{"depth": 0.2, "value": 0.31}, {"depth": 0.4, "value": None}]}
    assert client.post("/api/ingest/A", json=good).status_code == 202
    assert client.post("/api/ingest/Z", json=good).status_code == 404
    bad = {"readings": [{"depth": 0.2, "value": 4.0}]}
    assert client.post("/api/ingest/A", json=bad).status_code == 400
    assert client.post("/api/ingest/A", json={"readings": []}).status_code == 400
    assert client.post("/api/ingest/A", json={"readings": [{"depth": "yüzey", "value": 0.3}]}).status_code == 400


def test_reset_validates_the_rule_settings(client):
    assert client.post("/api/sim/reset", json={"strategy": "esik", "threshold_source": "uydu"}).status_code == 400
    assert client.post("/api/sim/reset", json={"strategy": "takvim", "calendar_factor": 0}).status_code == 400


def test_ingested_reading_is_used_next_day(client):
    client.post("/api/sim/step", json={"days": 2})
    client.post("/api/ingest/B", json={"readings": [{"depth": 0.2, "value": 0.30}]})
    client.post("/api/sim/step", json={"days": 1})
    hist = client.get("/api/history?since=2").get_json()
    assert hist["zones"]["B"]["probes"][0] == [0.3]
    assert hist["zones"]["B"]["flags"][0] == ["ingested"]


def test_export_csv(client):
    client.post("/api/sim/step", json={"days": 2})
    r = client.get("/api/export.csv")
    assert r.mimetype == "text/csv"
    lines = r.get_data(as_text=True).strip().splitlines()
    assert lines[0].startswith("tarih,") and len(lines) == 1 + 2 * 3


def test_stream_sends_snapshot_first(client):
    r = client.get("/api/stream", buffered=False)
    first = next(r.response)
    text = first.decode() if isinstance(first, bytes) else first
    assert text.startswith("event: snapshot")
    payload = strict_loads(text.split("data: ", 1)[1])
    assert payload["strategy"] == "esik"
    r.close()


def test_every_subscriber_gets_one_event_per_day():
    """Events are only built while somebody listens; a dashboard that connects later gets all following days."""
    svc = SimulationService(ScenarioConfig(seed=2, strategy="esik"))
    svc.step(2)
    first, second = svc.subscribe(), svc.subscribe()
    svc.step(2)
    svc.unsubscribe(second)
    svc.step(1)
    received = [[strict_loads(q.get_nowait()[1])["day"]["t"] for _ in range(q.qsize())] for q in (first, second)]
    assert received == [[2, 3, 4], [2, 3]]


def test_pause_is_prompt_and_restart_runs_a_single_loop():
    """At 0.2 day/s the loop waits 5 s between days; pause used to give up after 2 s and leave it running."""
    svc = SimulationService(ScenarioConfig(seed=1, strategy="esik"))
    svc.start(speed=0.2)  # steps once at once, then waits 5 s
    time.sleep(0.5)
    t0 = time.perf_counter()
    svc.pause()
    assert time.perf_counter() - t0 < 1.0
    svc.start(speed=0.2)
    time.sleep(0.5)
    loops = [t for t in threading.enumerate() if t.name == "damla-loop" and t.is_alive()]
    svc.pause()
    assert len(loops) == 1
    assert svc.sim.t == 2 and not svc.running


def test_dashboard_is_served(client):
    r = client.get("/")
    assert r.status_code == 200 and b"Damla" in r.data
