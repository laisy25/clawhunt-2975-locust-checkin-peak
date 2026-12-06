"""Check-in endpoints."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy import func, select

from app.db import get_session_factory
from app.models import CheckinRecord, InteractionRecord, ScanAttempt, Ticket
from app.schemas import CheckinRequest, CheckinResponse, EventStats
from app.services.checkin import register_scan

router = APIRouter(prefix="/api/v1", tags=["checkin"])


def _tenant_headers(
    x_org_id: str | None, x_site_id: str | None
) -> tuple[uuid.UUID, uuid.UUID]:
    if not x_org_id or not x_site_id:
        raise HTTPException(
            status_code=400,
            detail="X-Org-Id and X-Site-Id headers are required (tenant scoping).",
        )
    try:
        return uuid.UUID(x_org_id), uuid.UUID(x_site_id)
    except ValueError as exc:  # pragma: no cover - defensive
        raise HTTPException(status_code=400, detail="Malformed tenant headers.") from exc


@router.post("/checkins", response_model=CheckinResponse)
def create_checkin(
    payload: CheckinRequest,
    x_org_id: str | None = Header(default=None),
    x_site_id: str | None = Header(default=None),
) -> JSONResponse:
    """Register one QR scan.

    201 accepted · 200 duplicate / replayed · 409 cancelled or refunded ticket
    · 404 unknown ticket · 403 ticket belongs to another org.
    """
    org_id, site_id = _tenant_headers(x_org_id, x_site_id)
    decision = register_scan(
        event_id=payload.event_id,
        org_id=org_id,
        site_id=site_id,
        ticket_code=payload.ticket_code.strip(),
        scan_id=payload.scan_id,
        device_id=payload.device_id,
    )
    body = CheckinResponse(
        status=decision.status,
        duplicate=decision.status == "duplicate",
        replayed=decision.replayed,
        ticket_code=decision.ticket_code,
        checkin_id=decision.checkin_id,
        interaction_id=decision.interaction_id,
        checked_in_at=decision.checked_in_at.isoformat() if decision.checked_in_at else None,
        first_checked_in_at=(
            decision.first_checked_in_at.isoformat() if decision.first_checked_in_at else None
        ),
        reason=decision.reason,
        server_ms=decision.server_ms,
    )
    return JSONResponse(
        status_code=decision.http_status,
        content=body.model_dump(mode="json"),
        headers={"X-Server-Time-Ms": f"{decision.server_ms:.2f}"},
    )


@router.get("/events/{event_id}/stats", response_model=EventStats)
def event_stats(event_id: uuid.UUID) -> EventStats:
    session = get_session_factory()()
    try:
        total = session.scalar(
            select(func.count()).select_from(Ticket).where(Ticket.event_id == event_id)
        )
        by_status = dict(
            session.execute(
                select(Ticket.status, func.count())
                .where(Ticket.event_id == event_id)
                .group_by(Ticket.status)
            ).all()
        )
        checkins = session.scalar(
            select(func.count())
            .select_from(CheckinRecord)
            .where(CheckinRecord.event_id == event_id, CheckinRecord.deleted_at.is_(None))
        )
        interactions = session.scalar(
            select(func.count())
            .select_from(InteractionRecord)
            .where(InteractionRecord.event_id == event_id, InteractionRecord.deleted_at.is_(None))
        )
        scans = dict(
            session.execute(
                select(ScanAttempt.result, func.count())
                .where(ScanAttempt.event_id == event_id)
                .group_by(ScanAttempt.result)
            ).all()
        )
    finally:
        session.close()

    return EventStats(
        event_id=event_id,
        tickets_total=int(total or 0),
        tickets_used=int(by_status.get("used", 0)),
        tickets_cancelled=int(by_status.get("cancelled", 0)),
        checkins=int(checkins or 0),
        interactions=int(interactions or 0),
        scans_accepted=int(scans.get("accepted", 0)),
        scans_duplicate=int(scans.get("duplicate", 0)),
        scans_rejected=int(scans.get("rejected", 0)),
    )


@router.get("/healthz")
def healthz() -> dict[str, str]:
    session = get_session_factory()()
    try:
        session.execute(select(1))
    finally:
        session.close()
    return {"status": "ok"}
