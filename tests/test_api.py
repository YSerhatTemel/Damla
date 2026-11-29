"""REST/SSE API."""
import json

import pytest

from damla.api.app import SimulationService, create_app
from damla.engine import ScenarioConfig


@pytest.fixture()
def client():
    app = create_app(SimulationService(ScenarioConfig(seed=2, strategy="esik")))
    app.testing = True
    return app.test_client()


def test_health_and_meta(client):
    assert client.get("/api/health").get_json()["status"] == "ok"
    meta = client.get("/api/meta").get_json()
    assert "damla" in meta["strategies"] and meta["crop"]["ece_threshold"] == 7.7
    assert len(meta["climate_normals"]["et0_reference"]) == 12


def test_step_state_and_history(client):
    r = client.post("/api/sim/step", json={"days": 12})
    assert r.status_code == 200 and r.get_json()["t"] == 12
    state = client.get("/api/state").get_json()
    assert state["t"] == 12 and state["last"]["t"] == 11
    hist = client.get("/api/history").get_json()
    assert len(hist["days"]["date"]) == 12
    assert set(hist["zones"]) == {"A", "B", "C"}
    assert len(hist["zones"]["A"]["dr_est"]) == 12
    inc = client.get("/api/history?since=10").get_json()
    assert len(inc["days"]["date"]) == 2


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
    payload = json.loads(text.split("data: ", 1)[1])
    assert payload["strategy"] == "esik"
    r.close()


def test_dashboard_is_served(client):
    r = client.get("/")
    assert r.status_code == 200 and b"Damla" in r.data
