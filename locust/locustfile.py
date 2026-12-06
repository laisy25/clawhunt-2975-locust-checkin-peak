"""Locust load test: 300 QR check-ins in the 15 minutes before the doors open.

Scenario (from the ticket):
  * 300 scans inside a 15 minute window, arrival rate rising towards the door
    opening (the last minutes are the actual peak);
  * 5% of the scans re-scan a ticket that was already checked in
    (15 scans) -> must be answered as "duplicate" and must not create a row;
  * 2% scan a cancelled ticket (6 scans) -> must be rejected.

The plan file (`locust/plan-*.json`, produced by `scripts/seed_event.py`)
carries the ticket code and scan id of every single scan, so the run is
reproducible and the verification script can compare 1:1 against the DB.

Arrival pacing is done by a pacer greenlet that hands one scan at a time to
a pool of scanner users.  That keeps the *arrival* profile exact (300 in
900 s) while still exercising concurrency: whenever the API is slow, more
requests are in flight, exactly like a queue at the door.
"""

from __future__ import annotations

import json
import math
import os
import time
from pathlib import Path

import gevent
import gevent.queue
from locust import HttpUser, between, events, task

API_PATH = "/api/v1/checkins"

PLAN_PATH = Path(os.environ.get("CHECKIN_PLAN", "locust/plan-scenario.json"))
WINDOW_SECONDS = float(os.environ.get("CHECKIN_WINDOW_SECONDS", "900"))
ARRIVAL_MODE = os.environ.get("CHECKIN_ARRIVAL", "ramp")  # ramp | uniform
POOL_USERS = int(os.environ.get("CHECKIN_USERS", "40"))
REQUESTS_JSONL = os.environ.get("CHECKIN_REQUESTS_JSONL", "evidence/locust-requests.jsonl")

if not PLAN_PATH.is_file():
    raise SystemExit(f"plan file not found: {PLAN_PATH} (run scripts/seed_event.py first)")

PLAN = json.loads(PLAN_PATH.read_text(encoding="utf-8"))
SCANS: list[dict] = PLAN["scans"]
N = len(SCANS)

HEADERS = {
    "X-Org-Id": PLAN["org_id"],
    "X-Site-Id": PLAN["site_id"],
    "Content-Type": "application/json",
}

EXPECTED = {
    # kind -> (http status, response status field)
    "valid": (201, "accepted"),
    "duplicate": (200, "duplicate"),
    "cancelled": (409, "rejected"),
}

KIND_BY_SCAN_ID = {s["scan_id"]: s["kind"] for s in SCANS}

QUEUE: gevent.queue.Queue = gevent.queue.Queue()
STATE = {"sent": 0, "done": 0}
_jsonl = None


def arrival_offsets(n: int, window: float, mode: str) -> list[float]:
    """Return the arrival time (seconds from t0) of every scan.

    ramp   : rising arrival density w(u) = 0.6 + 0.8u  (mean 1.0)  -> the last
             minutes carry ~1.4x the average intensity, i.e. a real peak;
    uniform: evenly spread.
    """
    if mode == "uniform" or n == 0:
        return [window * (i + 0.5) / n for i in range(n)]
    offsets = []
    for i in range(n):
        p = (i + 0.5) / n
        # solve 0.6u + 0.4u^2 = p  ->  u = (-0.6 + sqrt(0.36 + 1.6p)) / 0.8
        u = (-0.6 + math.sqrt(0.36 + 1.6 * p)) / 0.8
        offsets.append(window * u)
    return offsets


def _open_jsonl():
    global _jsonl
    if _jsonl is None:
        path = Path(REQUESTS_JSONL)
        path.parent.mkdir(parents=True, exist_ok=True)
        _jsonl = path.open("w", encoding="utf-8")
    return _jsonl


@events.test_start.add_listener
def _start_pacer(environment, **_kwargs):
    _open_jsonl()
    gevent.spawn(_pacer, environment)


def _pacer(environment) -> None:
    offsets = arrival_offsets(N, WINDOW_SECONDS, ARRIVAL_MODE)
    t0 = time.monotonic()
    for index, offset in enumerate(offsets):
        delay = t0 + offset - time.monotonic()
        if delay > 0:
            gevent.sleep(delay)
        QUEUE.put(SCANS[index])
        STATE["sent"] = index + 1
    # Let every scanner leave the loop, then give in-flight requests time to
    # finish before the run is stopped.
    for _ in range(POOL_USERS * 2):
        QUEUE.put(None)
    deadline = time.monotonic() + 180
    while STATE["done"] < N and time.monotonic() < deadline:
        gevent.sleep(0.2)
    gevent.sleep(1.0)
    environment.runner.quit()


@events.request.add_listener
def _on_request(
    request_type,
    name,
    response_time,
    response_length,
    response,
    context,
    exception,
    **_kwargs,
):
    STATE["done"] += 1
    ctx = context or {}
    server_ms = None
    if response is not None:
        server_ms = response.headers.get("X-Server-Time-Ms")
    kind = ctx.get("kind") or KIND_BY_SCAN_ID.get(ctx.get("scan_id"), "unknown")
    line = {
        "ts": round(time.time(), 3),
        "kind": kind,
        "status_code": getattr(response, "status_code", None),
        "response_time_ms": response_time,
        "server_ms": float(server_ms) if server_ms else None,
        "exception": str(exception) if exception else None,
    }
    handle = _jsonl
    if handle is not None:
        handle.write(json.dumps(line, ensure_ascii=False) + "\n")
        handle.flush()


class ScannerUser(HttpUser):
    """A door staff device: repeatedly takes the next scan from the pacer."""

    wait_time = between(0.05, 0.2)

    def on_start(self):
        self.headers = dict(HEADERS)

    @task
    def scan(self):
        item = QUEUE.get()
        if item is None:
            # Pacer is done: keep this user alive but idle until the run ends.
            gevent.sleep(5)
            return
        expected_code, expected_status = EXPECTED[item["kind"]]
        body = {
            "event_id": PLAN["event_id"],
            "ticket_code": item["ticket_code"],
            "scan_id": item["scan_id"],
            "device_id": f"door-{item['index'] % 6 + 1}",
        }
        with self.client.post(
            API_PATH,
            json=body,
            headers=self.headers,
            name="POST /api/v1/checkins",
            catch_response=True,
            context={"kind": item["kind"], "scan_id": item["scan_id"]},
        ) as response:
            if response.status_code != expected_code:
                response.failure(
                    f"{item['kind']}: expected {expected_code}, got {response.status_code}"
                )
                return
            try:
                data = response.json()
            except ValueError:
                response.failure("response is not JSON")
                return
            if data.get("status") != expected_status:
                response.failure(
                    f"{item['kind']}: expected status={expected_status}, got {data.get('status')}"
                )
            elif item["kind"] == "cancelled" and data.get("reason") != "TICKET_CANCELLED":
                response.failure(f"cancelled ticket answered with reason={data.get('reason')}")
            elif item["kind"] == "duplicate" and not data.get("duplicate"):
                response.failure("duplicate scan was not flagged as duplicate")
            else:
                response.success()
