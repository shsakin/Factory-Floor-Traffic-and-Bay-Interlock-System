import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.main import app

TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="Set TEST_DATABASE_URL to an isolated PostgreSQL database to run API integration tests",
)


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    with TestClient(app) as test_client:
        yield test_client


def _event(junction_id, event_id, vehicle_id, direction, sequence_no=1):
    return {
        "event_id": event_id,
        "junction_id": junction_id,
        "event_type": "VEHICLE_ARRIVED",
        "vehicle_id": vehicle_id,
        "vehicle_type": "TRUCK",
        "direction": direction,
        "sequence_no": sequence_no,
        "timestamp": "2026-01-01T12:00:00Z",
    }


def test_health_validation_and_duplicate_telemetry(client):
    assert client.get("/api/health").json()["role"] == "active"
    junction_id = client.get("/api/junctions").json()[0]["id"]
    event = _event(junction_id, f"event-{uuid4()}", f"truck-{uuid4()}", "N")

    assert client.post("/api/telemetry/events", json=event).json()["status"] == "ACCEPTED"
    assert client.post("/api/telemetry/events", json=event).json()["status"] == "DUPLICATE"
    snapshot = client.get(f"/api/junctions/{junction_id}").json()
    assert snapshot["server_time"].endswith("Z")
    malformed = client.post(
        "/api/telemetry/events",
        json={**event, "event_id": f"bad-{uuid4()}", "sequence_no": -1},
    )
    assert malformed.status_code == 422
    assert malformed.json()["error"]["code"] == "VALIDATION_ERROR"


def test_junction_creation_history_and_append_only_audit(client):
    junction_id = f"api-{uuid4().hex[:12]}"
    created = client.post(
        "/api/junctions",
        json={"id": junction_id, "name": "Integration Junction"},
    )
    assert created.status_code == 201
    event = _event(junction_id, f"event-{uuid4()}", f"truck-{uuid4()}", "E")
    client.post("/api/telemetry/events", json=event).raise_for_status()

    history = client.get(
        f"/api/junctions/{junction_id}/history?event_type=VEHICLE_ARRIVED"
    )
    assert history.status_code == 200
    assert history.json()["items"][0]["event_type"] == "VEHICLE_ARRIVED"
    assert history.json()["items"][0]["ts"].endswith("Z")

    with psycopg.connect(TEST_DATABASE_URL) as connection:
        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            connection.execute(
                "UPDATE audit_log SET actor = 'tampered' WHERE junction_id = %s",
                (junction_id,),
            )


def test_parallel_requests_are_serialized_per_junction(client):
    junction_id = f"parallel-{uuid4().hex[:12]}"
    response = client.post(
        "/api/junctions",
        json={"id": junction_id, "name": "Parallel Test Junction"},
    )
    assert response.status_code == 201

    events = [
        _event(
            junction_id,
            f"event-{uuid4()}",
            f"vehicle-{index}-{uuid4()}",
            ("N", "S", "E", "W")[index % 4],
        )
        for index in range(50)
    ]
    with ThreadPoolExecutor(max_workers=10) as executor:
        responses = list(
            executor.map(
                lambda event: client.post("/api/telemetry/events", json=event),
                events,
            )
        )
    assert all(result.status_code == 200 for result in responses)
    assert all(result.json()["status"] == "ACCEPTED" for result in responses)

    snapshot = client.get(f"/api/junctions/{junction_id}").json()
    assert sum(queue["count"] for queue in snapshot["queues"].values()) == 50
    history = client.get(
        f"/api/junctions/{junction_id}/history?event_type=VEHICLE_ARRIVED&limit=100"
    ).json()["items"]
    ids = [row["id"] for row in history[:50]]
    assert ids == sorted(ids, reverse=True)


def test_unknown_api_route_has_uniform_error(client):
    response = client.get("/api/not-a-route")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"


def test_event_id_deduplication_is_global_across_junctions(client):
    junctions = []
    for suffix in ("left", "right"):
        junction_id = f"{suffix}-{uuid4().hex[:12]}"
        result = client.post(
            "/api/junctions",
            json={"id": junction_id, "name": f"{suffix.title()} Junction"},
        )
        assert result.status_code == 201
        junctions.append(junction_id)

    event_id = f"shared-{uuid4()}"
    first = client.post(
        "/api/telemetry/events",
        json=_event(junctions[0], event_id, f"truck-{uuid4()}", "N"),
    )
    second = client.post(
        "/api/telemetry/events",
        json=_event(junctions[1], event_id, f"truck-{uuid4()}", "S"),
    )
    assert first.json()["status"] == "ACCEPTED"
    assert second.json()["status"] == "DUPLICATE"
    snapshot = client.get(f"/api/junctions/{junctions[1]}").json()
    assert sum(queue["count"] for queue in snapshot["queues"].values()) == 0


def test_controller_simulator_selection_is_returned_in_snapshot(client):
    junction_id = client.get("/api/junctions").json()[0]["id"]

    offline = client.post(
        "/api/controller/ack",
        json={"junction_id": junction_id, "response": "OFFLINE"},
    )
    assert offline.status_code == 200
    snapshot = client.get(f"/api/junctions/{junction_id}").json()
    assert snapshot["controller"]["sim_response"] == "OFFLINE"

    delayed = client.post(
        "/api/controller/ack",
        json={
            "junction_id": junction_id,
            "response": "DELAYED_ACK",
            "delay_ms": 5000,
        },
    )
    assert delayed.status_code == 200
    snapshot = client.get(f"/api/junctions/{junction_id}").json()
    assert snapshot["controller"]["sim_response"] == "DELAYED_ACK"
    assert snapshot["controller"]["sim_delay_ms"] == 5000

    client.post(
        "/api/controller/ack",
        json={"junction_id": junction_id, "response": "ACK"},
    ).raise_for_status()


def test_state_and_history_survive_application_restart(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    junction_id = f"restart-{uuid4().hex[:12]}"
    vehicle_id = f"vehicle-{uuid4()}"
    event_id = f"event-{uuid4()}"
    with TestClient(app) as first:
        created = first.post(
            "/api/junctions",
            json={"id": junction_id, "name": "Restart Test Junction"},
        )
        assert created.status_code == 201
        response = first.post(
            "/api/telemetry/events",
            json=_event(junction_id, event_id, vehicle_id, "W"),
        )
        assert response.json()["status"] == "ACCEPTED"

    with TestClient(app) as restarted:
        snapshot = restarted.get(f"/api/junctions/{junction_id}").json()
        assert snapshot["queues"]["W"]["count"] == 1
        assert snapshot["desired_signals"] == {
            "N": "RED", "S": "RED", "E": "RED", "W": "RED"
        }
        history = restarted.get(f"/api/junctions/{junction_id}/history").json()["items"]
        assert any(row["event_type"] == "CRASH_RECOVERY" for row in history)
        duplicate = restarted.post(
            "/api/telemetry/events",
            json=_event(junction_id, event_id, vehicle_id, "W"),
        )
        assert duplicate.json()["status"] == "DUPLICATE"


def test_standby_instance_takes_over_after_leader_lock_release(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    lock_key = 731904215
    with psycopg.connect(TEST_DATABASE_URL) as lock_holder:
        lock_holder.execute("SELECT pg_advisory_lock(%s)", (lock_key,))
        lock_holder.commit()
        with TestClient(app) as client:
            assert client.get("/api/health").json()["role"] == "standby"
            standby_response = client.get("/api/junctions")
            assert standby_response.status_code == 503
            assert standby_response.json()["error"]["code"] == "STANDBY"

            lock_holder.execute("SELECT pg_advisory_unlock(%s)", (lock_key,))
            lock_holder.commit()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if client.get("/api/health").json()["role"] == "active":
                    break
                time.sleep(0.1)
            assert client.get("/api/health").json()["role"] == "active"


def test_static_assets_and_spa_fallback(monkeypatch, tmp_path):
    static_dir = tmp_path / "static"
    assets = static_dir / "assets"
    assets.mkdir(parents=True)
    (static_dir / "index.html").write_text('<div id="root"></div>', encoding="utf-8")
    (assets / "app.js").write_text("window.appReady = true;", encoding="utf-8")
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    monkeypatch.setenv("STATIC_DIR", str(static_dir))
    with TestClient(app) as client:
        root = client.get("/")
        assert root.status_code == 200 and '<div id="root"></div>' in root.text
        asset_response = client.get("/assets/app.js")
        assert asset_response.status_code == 200 and "appReady" in asset_response.text
        spa = client.get("/deep/link")
        assert spa.status_code == 200 and '<div id="root"></div>' in spa.text
