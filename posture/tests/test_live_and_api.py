"""The live monitor and the dashboard web API, end to end."""
import json
import threading
import time
from http.server import ThreadingHTTPServer
from urllib.request import Request, urlopen

import pytest

from posture.monitor import PostureMonitor


def feed(monitor, angles, t0=0.0):
    preds = []
    for i, a in enumerate(angles):
        p = monitor.add_reading(t0 + i * 0.1, a)
        if p:
            preds.append(p)
    return preds


@pytest.fixture
def monitor():
    m = PostureMonitor(log_path=None)
    m.start_session("T", with_exo=False)
    return m


def test_first_prediction_after_2_seconds_then_every_second(monitor):
    preds = feed(monitor, [5.0] * 50)
    assert len(preds) == 4              # at readings 20, 30, 40, 50
    assert all(p["level_name"] == "Low" for p in preds)
    assert monitor.snapshot()["alerts_given"] == 0


def test_held_deep_bend_gives_feedback_after_three_high_forecasts(monitor):
    preds = feed(monitor, [65.0] * 40)
    assert [p["level_name"] for p in preds] == ["High", "High", "High"]
    assert [p["feedback"] is not None for p in preds] == [False, False, True]
    assert "Unsafe posture" in preds[-1]["feedback"]["message"]


def test_moderate_bend_is_medium_and_silent(monitor):
    preds = feed(monitor, [32.0] * 120)
    assert {p["level_name"] for p in preds} == {"Medium"}
    assert monitor.snapshot()["alerts_given"] == 0


def test_standing_up_between_bends_resets_the_count(monitor):
    # Forecasts happen at readings 20, 30, 40, ... each looking at the previous 20 readings.
    # Bend (20 readings) -> High, High; fully upright window -> not High (count resets);
    # bend again -> High, High. Never 3 in a row, so no feedback.
    angles = [65.0] * 20 + [5.0] * 40 + [65.0] * 20
    preds = feed(monitor, angles)
    levels = [p["level_name"] for p in preds]
    assert levels[:2] == ["High", "High"] and levels[2] != "High" and levels[-2:] == ["High", "High"]
    assert monitor.snapshot()["alerts_given"] == 0
    assert max(p["high_count"] for p in preds) == 2


def test_sensor_gap_starts_a_fresh_window(monitor):
    feed(monitor, [65.0] * 30)          # 2 High forecasts so far
    preds = feed(monitor, [65.0] * 15, t0=60.0)  # 57 s gap: buffer restarts
    assert preds == []
    assert monitor.snapshot()["high_count"] == 0


# ---------------------------------------------------------------- web API
@pytest.fixture(scope="module")
def server():
    import serve_dashboard
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), serve_dashboard.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", serve_dashboard.posture
    serve_dashboard.posture.stop()
    httpd.shutdown()


def call(url, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except Exception as exc:  # HTTPError carries the JSON error body
        return exc.code, json.loads(exc.read())


def test_api_results_and_state(server):
    base, _ = server
    status, res = call(base + "/api/posture/results")
    assert status == 200 and res["selected_model"] and len(res["models"]) >= 10
    assert {r["participant"] for r in res["recordings"]} == {1, 3, 4, 5, 6, 7}
    status, state = call(base + "/api/posture/state")
    assert status == 200 and "high_count" in state


def test_api_external_sensor_readings(server):
    base, _ = server
    last = None
    for i in range(40):
        status, last = call(base + "/api/posture/reading", {"ax": 0.87, "ay": 0.0, "az": 0.5, "t": i * 0.1})
        assert status == 200
    status, state = call(base + "/api/posture/state")
    assert state["source"] == "external"
    assert state["alerts_given"] == 1 and state["high_count"] == 3


def test_api_replay_runs(server):
    base, _ = server
    status, state = call(base + "/api/posture/start", {"source": "replay", "participant": 3, "condition": "with", "speed": 20})
    assert status == 200 and state["source"] == "replay"
    for _ in range(50):
        time.sleep(0.2)
        status, state = call(base + "/api/posture/state")
        if state["source"] == "idle":
            break
    assert state["status"] == "Replay finished."
    assert sum(state["prediction_counts"].values()) > 5


def test_api_rejects_bad_input(server):
    base, _ = server
    assert call(base + "/api/posture/reading", {"hello": 1})[0] == 400
    assert call(base + "/api/posture/start", {"source": "replay", "participant": 99})[0] == 400
    assert call(base + "/api/posture/nope", {})[0] == 404


# ---------------------------------------------------------------- live Polar H10
def test_api_polar_session_takes_batches_and_gives_feedback(server):
    base, _ = server
    status, state = call(base + "/api/posture/start", {"source": "polar", "worker_id": "H10 TEST", "with_exo": True})
    assert status == 200 and state["source"] == "polar" and state["worker_id"] == "H10 TEST" and state["with_exo"]
    # 2 s upright, then a held 65 deg bend, sent the way the page does it: 5 readings per request
    angles = [3.0] * 20 + [65.0] * 40
    readings = [{"t": round(i * 0.1, 3), "pitch": a} for i, a in enumerate(angles)]
    for i in range(0, len(readings), 5):
        status, _ = call(base + "/api/posture/reading", {"source": "polar", "readings": readings[i:i + 5]})
        assert status == 200
    status, state = call(base + "/api/posture/state")
    assert state["source"] == "polar"
    assert state["alerts_given"] == 1 and state["high_count"] >= 3
    assert state["latest_reading"]["angle"] == 65.0


def test_api_polar_readings_rejected_after_stop(server):
    base, _ = server
    call(base + "/api/posture/start", {"source": "polar"})
    call(base + "/api/posture/stop", {})
    status, res = call(base + "/api/posture/reading", {"source": "polar", "readings": [{"t": 0, "pitch": 10}]})
    assert status == 400 and "Start" in res["error"]
    _, state = call(base + "/api/posture/state")
    assert state["source"] == "idle"          # a late batch must not restart anything


def test_api_polar_rejects_bad_batches(server):
    base, _ = server
    call(base + "/api/posture/start", {"source": "polar"})
    assert call(base + "/api/posture/reading", {"source": "polar", "readings": "nope"})[0] == 400
    assert call(base + "/api/posture/reading", {"source": "polar", "readings": [{"t": 0}]})[0] == 400
    assert call(base + "/api/posture/reading", {"source": "polar", "readings": [5]})[0] == 400
    call(base + "/api/posture/stop", {})
