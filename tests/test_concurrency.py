"""Concurrency: the case the load test cannot guarantee to hit every run."""

from __future__ import annotations

import threading
import uuid

from sqlalchemy import func, select

from app.db import get_session_factory
from app.models import CheckinRecord, InteractionRecord, ScanAttempt, Ticket
from app.services.checkin import register_scan


def _counts() -> dict[str, int]:
    session = get_session_factory()()
    try:
        def one(model):
            return int(session.scalar(select(func.count()).select_from(model)) or 0)

        return {
            "checkins": one(CheckinRecord),
            "interactions": one(InteractionRecord),
            "used_tickets": int(
                session.scalar(
                    select(func.count()).select_from(Ticket).where(Ticket.status == "used")
                )
                or 0
            ),
            "attempts": one(ScanAttempt),
        }
    finally:
        session.close()


def _run_parallel(workers: int, fn):
    barrier = threading.Barrier(workers)
    results: list[object | None] = [None] * workers
    errors: list[BaseException] = []

    def worker(index: int) -> None:
        try:
            barrier.wait(timeout=15)
            results[index] = fn(index)
        except BaseException as exc:  # noqa: BLE001 - re-raised below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not errors, errors
    return results


def _scan(event, code: str, scan_id: str):
    return register_scan(
        event_id=event.event_id,
        org_id=event.org_id,
        site_id=event.site_id,
        ticket_code=code,
        scan_id=scan_id,
        device_id="door-load",
    )


def test_twelve_parallel_scans_of_one_ticket_create_one_checkin(event):
    outcomes = _run_parallel(
        12, lambda i: _scan(event, "TIX-A-001", f"par-{i}-{uuid.uuid4().hex}")
    )
    accepted = [o for o in outcomes if o.status == "accepted"]
    duplicates = [o for o in outcomes if o.status == "duplicate"]

    assert len(accepted) == 1
    assert len(duplicates) == 11
    assert {o.checkin_id for o in duplicates} == {accepted[0].checkin_id}
    assert _counts() == {"checkins": 1, "interactions": 1, "used_tickets": 1, "attempts": 12}


def test_parallel_retries_of_one_scan_id_create_one_checkin(event):
    scan_id = f"retry-{uuid.uuid4().hex}"
    outcomes = _run_parallel(8, lambda _i: _scan(event, "TIX-A-002", scan_id))

    # Exactly one request wins; the others are answered either as "duplicate"
    # (they hit the ticket fast path) or as a replay of the same scan_id
    # (status accepted + replayed=True).  In every case it is the same check-in.
    first_wins = [o for o in outcomes if o.status == "accepted" and not o.replayed]
    assert len(first_wins) == 1
    assert all(o.status in ("accepted", "duplicate") for o in outcomes)
    assert {o.checkin_id for o in outcomes} == {first_wins[0].checkin_id}
    assert _counts()["checkins"] == 1
    assert _counts()["interactions"] == 1


def test_parallel_scans_of_distinct_tickets_all_succeed(event):
    codes = []
    for i in range(24):
        code = f"TIX-P-{i:03d}"
        event.add_ticket(code)
        codes.append(code)

    outcomes = _run_parallel(
        24, lambda i: _scan(event, codes[i], f"dist-{i}-{uuid.uuid4().hex}")
    )
    assert all(o.status == "accepted" for o in outcomes)
    assert len({o.checkin_id for o in outcomes}) == 24
    assert _counts()["checkins"] == 24
    assert _counts()["interactions"] == 24


def test_parallel_cancelled_scans_are_all_rejected(event):
    outcomes = _run_parallel(
        6, lambda i: _scan(event, "TIX-A-003", f"cancel-{i}-{uuid.uuid4().hex}")
    )
    assert all(o.status == "rejected" and o.reason == "TICKET_CANCELLED" for o in outcomes)
    counts = _counts()
    assert counts["checkins"] == 0
    assert counts["interactions"] == 0
    assert counts["attempts"] == 6
