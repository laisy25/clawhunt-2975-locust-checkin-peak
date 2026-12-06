"""Check-in domain service: idempotency, cancelled-ticket rejection, side effects.

The load test sends 300 scans in 15 minutes, 5% of which hit a ticket that was
already checked in and 2% of which hit a cancelled ticket.  So the service has
to be correct *under concurrency*, not only sequentially:

  * the "one live check-in per (event, ticket)" rule lives in a PostgreSQL
    partial unique index, so two simultaneous scans cannot both win;
  * `INSERT ... ON CONFLICT DO NOTHING RETURNING id` turns the race into a
    cheap duplicate answer with the winner's checkin_id;
  * the welcome interaction is written with its own unique index
    (checkin_id, kind), so a retry cannot duplicate the side effect either;
  * every scan attempt, including rejected ones, is appended to
    `scan_attempt` so the verification script can prove what happened.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.db import get_session_factory
from app.models import CheckinRecord, InteractionRecord, ScanAttempt, Ticket

LIVE = None  # readability marker for "WHERE deleted_at IS NULL" helpers

REASON_NOT_FOUND = "TICKET_NOT_FOUND"
REASON_CANCELLED = "TICKET_CANCELLED"
REASON_REFUNDED = "TICKET_REFUNDED"
REASON_ORG_MISMATCH = "ORG_MISMATCH"

HTTP_ACCEPTED = 201
HTTP_DUPLICATE = 200
HTTP_REJECTED_CONFLICT = 409
HTTP_REJECTED_NOT_FOUND = 404
HTTP_REJECTED_FORBIDDEN = 403


@dataclass(frozen=True)
class ScanDecision:
    status: str  # accepted | duplicate | rejected
    http_status: int
    ticket_code: str
    checkin_id: uuid.UUID | None = None
    interaction_id: uuid.UUID | None = None
    ticket_id: uuid.UUID | None = None
    first_checked_in_at: datetime | None = None
    checked_in_at: datetime | None = None
    reason: str | None = None
    replayed: bool = False
    server_ms: float = 0.0


def _interaction_for(session: Session, checkin_id: uuid.UUID) -> uuid.UUID | None:
    return session.scalar(
        select(InteractionRecord.id).where(
            InteractionRecord.checkin_id == checkin_id,
            InteractionRecord.deleted_at.is_(None),
        )
    )


def _duplicate_from(
    session: Session, checkin: CheckinRecord, ticket_code: str, started: float, replayed: bool
) -> ScanDecision:
    if replayed:
        # Same scan_id retried by the phone (no signal at the door): the
        # answer is the original success, not a "somebody else scanned it".
        return ScanDecision(
            status="accepted",
            http_status=HTTP_DUPLICATE,
            ticket_code=ticket_code,
            checkin_id=checkin.id,
            interaction_id=_interaction_for(session, checkin.id),
            ticket_id=checkin.ticket_id,
            checked_in_at=checkin.checked_in_at,
            replayed=True,
            server_ms=round((time.perf_counter() - started) * 1000, 2),
        )
    return ScanDecision(
        status="duplicate",
        http_status=HTTP_DUPLICATE,
        ticket_code=ticket_code,
        checkin_id=checkin.id,
        interaction_id=_interaction_for(session, checkin.id),
        ticket_id=checkin.ticket_id,
        first_checked_in_at=checkin.checked_in_at,
        replayed=False,
        server_ms=round((time.perf_counter() - started) * 1000, 2),
    )


def _audit(
    session: Session,
    *,
    org_id: uuid.UUID,
    site_id: uuid.UUID,
    event_id: uuid.UUID,
    ticket_code: str,
    scan_id: str,
    device_id: str | None,
    result: str,
    reason: str | None,
    latency_ms: int,
    ticket_id: uuid.UUID | None = None,
) -> None:
    session.add(
        ScanAttempt(
            org_id=org_id,
            site_id=site_id,
            event_id=event_id,
            ticket_id=ticket_id,
            ticket_code=ticket_code,
            scan_id=scan_id,
            device_id=device_id,
            result=result,
            reason=reason,
            latency_ms=latency_ms,
            created_by="checkin-api",
        )
    )


def register_scan(
    *,
    event_id: uuid.UUID,
    org_id: uuid.UUID,
    site_id: uuid.UUID,
    ticket_code: str,
    scan_id: str,
    device_id: str | None = None,
    session_factory: sessionmaker[Session] | None = None,
) -> ScanDecision:
    """Register one QR scan.  Safe to call concurrently; never raises for a
    business rejection (it returns a decision instead)."""
    started = time.perf_counter()
    now = datetime.now(timezone.utc)
    factory = session_factory or get_session_factory()

    with factory() as session:
        # (0) Network retry of the *same* scan: answer with the stored outcome.
        replay = session.scalar(
            select(CheckinRecord).where(
                CheckinRecord.scan_id == scan_id, CheckinRecord.deleted_at.is_(None)
            )
        )
        if replay is not None:
            return _duplicate_from(session, replay, ticket_code, started, replayed=True)

        ticket = session.scalar(
            select(Ticket).where(
                Ticket.event_id == event_id,
                Ticket.code == ticket_code,
                Ticket.deleted_at.is_(None),
            )
        )
        if ticket is None:
            _audit(
                session,
                org_id=org_id,
                site_id=site_id,
                event_id=event_id,
                ticket_code=ticket_code,
                scan_id=scan_id,
                device_id=device_id,
                result="rejected",
                reason=REASON_NOT_FOUND,
                latency_ms=int((time.perf_counter() - started) * 1000),
            )
            session.commit()
            return ScanDecision(
                status="rejected",
                http_status=HTTP_REJECTED_NOT_FOUND,
                ticket_code=ticket_code,
                reason=REASON_NOT_FOUND,
                server_ms=round((time.perf_counter() - started) * 1000, 2),
            )

        if ticket.org_id != org_id:
            _audit(
                session,
                org_id=org_id,
                site_id=site_id,
                event_id=event_id,
                ticket_code=ticket_code,
                scan_id=scan_id,
                device_id=device_id,
                result="rejected",
                reason=REASON_ORG_MISMATCH,
                latency_ms=int((time.perf_counter() - started) * 1000),
                ticket_id=ticket.id,
            )
            session.commit()
            return ScanDecision(
                status="rejected",
                http_status=HTTP_REJECTED_FORBIDDEN,
                ticket_code=ticket_code,
                ticket_id=ticket.id,
                reason=REASON_ORG_MISMATCH,
                server_ms=round((time.perf_counter() - started) * 1000, 2),
            )

        if ticket.status in ("cancelled", "refunded"):
            reason = REASON_CANCELLED if ticket.status == "cancelled" else REASON_REFUNDED
            _audit(
                session,
                org_id=ticket.org_id,
                site_id=ticket.site_id,
                event_id=event_id,
                ticket_code=ticket_code,
                scan_id=scan_id,
                device_id=device_id,
                result="rejected",
                reason=reason,
                latency_ms=int((time.perf_counter() - started) * 1000),
                ticket_id=ticket.id,
            )
            session.commit()
            return ScanDecision(
                status="rejected",
                http_status=HTTP_REJECTED_CONFLICT,
                ticket_code=ticket_code,
                ticket_id=ticket.id,
                reason=reason,
                server_ms=round((time.perf_counter() - started) * 1000, 2),
            )

        # (1) Fast path: somebody already checked this ticket in.
        existing = session.scalar(
            select(CheckinRecord).where(
                CheckinRecord.event_id == event_id,
                CheckinRecord.ticket_id == ticket.id,
                CheckinRecord.deleted_at.is_(None),
            )
        )
        if existing is not None:
            _audit(
                session,
                org_id=ticket.org_id,
                site_id=ticket.site_id,
                event_id=event_id,
                ticket_code=ticket_code,
                scan_id=scan_id,
                device_id=device_id,
                result="duplicate",
                reason=None,
                latency_ms=int((time.perf_counter() - started) * 1000),
                ticket_id=ticket.id,
            )
            session.commit()
            return _duplicate_from(session, existing, ticket_code, started, replayed=False)

        # (2) Race path: let the partial unique index decide.
        insert_stmt = (
            pg_insert(CheckinRecord)
            .values(
                id=uuid.uuid4(),
                org_id=ticket.org_id,
                site_id=ticket.site_id,
                event_id=event_id,
                ticket_id=ticket.id,
                scan_id=scan_id,
                device_id=device_id,
                channel="qr",
                checked_in_at=now,
                created_by="checkin-api",
            )
            .on_conflict_do_nothing(
                index_elements=["event_id", "ticket_id"],
                index_where=CheckinRecord.__table__.c.deleted_at.is_(None),
            )
            .returning(CheckinRecord.id)
        )
        try:
            new_id = session.scalar(insert_stmt)
        except IntegrityError:
            # A different constraint fired: same scan_id arriving twice in
            # parallel.  Fall back to the stored outcome.
            session.rollback()
            stored = session.scalar(
                select(CheckinRecord).where(
                    CheckinRecord.scan_id == scan_id, CheckinRecord.deleted_at.is_(None)
                )
            )
            if stored is not None:
                return _duplicate_from(session, stored, ticket_code, started, replayed=True)
            raise

        if new_id is None:
            # Lost the race: the winner's row is already visible.
            session.rollback()
            winner = session.scalar(
                select(CheckinRecord).where(
                    CheckinRecord.event_id == event_id,
                    CheckinRecord.ticket_id == ticket.id,
                    CheckinRecord.deleted_at.is_(None),
                )
            )
            if winner is None:  # extremely unlikely; be loud instead of silent
                raise RuntimeError("check-in conflict but no winner row is visible")
            _audit(
                session,
                org_id=ticket.org_id,
                site_id=ticket.site_id,
                event_id=event_id,
                ticket_code=ticket_code,
                scan_id=scan_id,
                device_id=device_id,
                result="duplicate",
                reason=None,
                latency_ms=int((time.perf_counter() - started) * 1000),
                ticket_id=ticket.id,
            )
            session.commit()
            return _duplicate_from(session, winner, ticket_code, started, replayed=False)

        # (3) We won: mark the ticket used and write the welcome interaction.
        session.execute(
            Ticket.__table__.update()
            .where(Ticket.__table__.c.id == ticket.id, Ticket.__table__.c.status == "active")
            .values(status="used", checked_in_at=now)
        )
        interaction_id = session.scalar(
            pg_insert(InteractionRecord)
            .values(
                id=uuid.uuid4(),
                org_id=ticket.org_id,
                site_id=ticket.site_id,
                event_id=event_id,
                ticket_id=ticket.id,
                checkin_id=new_id,
                kind="checkin_welcome",
                payload={"ticket_code": ticket_code, "seat_zone": "A", "points": 10},
                created_by="checkin-api",
            )
            .on_conflict_do_nothing(
                index_elements=["checkin_id", "kind"],
                index_where=InteractionRecord.__table__.c.deleted_at.is_(None),
            )
            .returning(InteractionRecord.id)
        )
        if interaction_id is None:
            interaction_id = _interaction_for(session, new_id)

        _audit(
            session,
            org_id=ticket.org_id,
            site_id=ticket.site_id,
            event_id=event_id,
            ticket_code=ticket_code,
            scan_id=scan_id,
            device_id=device_id,
            result="accepted",
            reason=None,
            latency_ms=int((time.perf_counter() - started) * 1000),
            ticket_id=ticket.id,
        )
        session.commit()
        return ScanDecision(
            status="accepted",
            http_status=HTTP_ACCEPTED,
            ticket_code=ticket_code,
            checkin_id=new_id,
            interaction_id=interaction_id,
            ticket_id=ticket.id,
            checked_in_at=now,
            server_ms=round((time.perf_counter() - started) * 1000, 2),
        )
