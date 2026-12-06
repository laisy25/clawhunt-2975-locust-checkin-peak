"""Acceptance-level behaviour of POST /api/v1/checkins."""

from __future__ import annotations

import uuid

from sqlalchemy import func, select

from app.models import CheckinRecord, InteractionRecord, ScanAttempt, Ticket


def _scan(client, event, code: str, scan_id: str | None = None, **headers_override):
    body = {
        "event_id": str(event.event_id),
        "ticket_code": code,
        "scan_id": scan_id or uuid.uuid4().hex,
        "device_id": "door-1",
    }
    return client.post("/api/v1/checkins", json=body, **headers_override)


def _count(db, model) -> int:
    return int(db.scalar(select(func.count()).select_from(model)) or 0)


def test_first_scan_accepted_creates_checkin_and_interaction(client, event, db):
    response = _scan(client, event, "TIX-A-001")
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["status"] == "accepted"
    assert body["duplicate"] is False
    assert body["server_ms"] >= 0
    assert float(response.headers["X-Server-Time-Ms"]) >= 0

    assert _count(db, CheckinRecord) == 1
    assert _count(db, InteractionRecord) == 1
    ticket = db.scalar(select(Ticket).where(Ticket.code == "TIX-A-001"))
    assert ticket.status == "used" and ticket.checked_in_at is not None

    interaction = db.scalar(select(InteractionRecord))
    checkin = db.scalar(select(CheckinRecord))
    assert interaction.checkin_id == checkin.id
    assert interaction.payload["ticket_code"] == "TIX-A-001"
    assert checkin.id == uuid.UUID(body["checkin_id"])
    assert body["interaction_id"] == str(interaction.id)


def test_duplicate_scan_returns_first_checkin_without_new_row(client, event, db):
    first = _scan(client, event, "TIX-A-001")
    second = _scan(client, event, "TIX-A-001")

    assert first.status_code == 201
    assert second.status_code == 200, second.text
    body = second.json()
    assert body["status"] == "duplicate"
    assert body["duplicate"] is True
    assert body["checkin_id"] == first.json()["checkin_id"]
    assert body["interaction_id"] == first.json()["interaction_id"]

    assert _count(db, CheckinRecord) == 1
    assert _count(db, InteractionRecord) == 1

    results = dict(
        db.execute(select(ScanAttempt.result, func.count()).group_by(ScanAttempt.result)).all()
    )
    assert results == {"accepted": 1, "duplicate": 1}


def test_replayed_scan_id_is_idempotent(client, event, db):
    scan_id = uuid.uuid4().hex
    first = _scan(client, event, "TIX-A-002", scan_id=scan_id)
    replay = _scan(client, event, "TIX-A-002", scan_id=scan_id)

    assert first.status_code == 201
    assert replay.status_code == 200
    assert replay.json()["checkin_id"] == first.json()["checkin_id"]
    assert replay.json()["replayed"] is True
    assert replay.json()["duplicate"] is False
    assert _count(db, CheckinRecord) == 1
    assert _count(db, InteractionRecord) == 1


def test_cancelled_ticket_is_rejected_and_audited(client, event, db):
    response = _scan(client, event, "TIX-A-003")
    assert response.status_code == 409, response.text
    body = response.json()
    assert body["status"] == "rejected"
    assert body["reason"] == "TICKET_CANCELLED"

    assert _count(db, CheckinRecord) == 0
    assert _count(db, InteractionRecord) == 0
    attempt = db.scalar(select(ScanAttempt))
    assert attempt.result == "rejected" and attempt.reason == "TICKET_CANCELLED"
    ticket = db.scalar(select(Ticket).where(Ticket.code == "TIX-A-003"))
    assert ticket.status == "cancelled" and ticket.checked_in_at is None


def test_refunded_ticket_is_rejected(client, event, db):
    response = _scan(client, event, "TIX-A-004")
    assert response.status_code == 409
    assert response.json()["reason"] == "TICKET_REFUNDED"
    assert _count(db, CheckinRecord) == 0


def test_unknown_ticket_returns_404(client, event, db):
    response = _scan(client, event, "TIX-DOES-NOT-EXIST")
    assert response.status_code == 404
    assert response.json()["reason"] == "TICKET_NOT_FOUND"
    assert _count(db, ScanAttempt) == 1


def test_org_mismatch_is_rejected(client, event, db):
    other = {"X-Org-Id": str(uuid.uuid4()), "X-Site-Id": str(event.site_id)}
    response = client.post(
        "/api/v1/checkins",
        json={"event_id": str(event.event_id), "ticket_code": "TIX-A-001", "scan_id": uuid.uuid4().hex},
        headers=other,
    )
    assert response.status_code == 403
    assert response.json()["reason"] == "ORG_MISMATCH"
    assert _count(db, CheckinRecord) == 0


def test_missing_tenant_headers_are_rejected(event, db):
    from fastapi.testclient import TestClient

    from app.main import app

    bare = TestClient(app)  # no tenant headers at all
    try:
        response = bare.post(
            "/api/v1/checkins",
            json={
                "event_id": str(event.event_id),
                "ticket_code": "TIX-A-001",
                "scan_id": uuid.uuid4().hex,
            },
        )
    finally:
        bare.close()
    assert response.status_code == 400
    assert _count(db, CheckinRecord) == 0


def test_event_stats_matches_database(client, event, db):
    _scan(client, event, "TIX-A-001")
    _scan(client, event, "TIX-A-001")
    _scan(client, event, "TIX-A-003")

    stats = client.get(f"/api/v1/events/{event.event_id}/stats").json()
    assert stats["tickets_total"] == 4
    assert stats["tickets_used"] == 1
    assert stats["tickets_cancelled"] == 1
    assert stats["checkins"] == 1
    assert stats["interactions"] == 1
    assert stats["scans_accepted"] == 1
    assert stats["scans_duplicate"] == 1
    assert stats["scans_rejected"] == 1


def test_healthz(client):
    assert client.get("/api/v1/healthz").json() == {"status": "ok"}
