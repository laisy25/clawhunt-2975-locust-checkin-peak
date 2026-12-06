"""Database-level invariants.

These tests deliberately bypass the service and talk to PostgreSQL directly:
if somebody later "optimises" the service into a memory lock, the indexes
still have to say no.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app.models import CheckinRecord, InteractionRecord, Ticket


def test_partial_unique_index_blocks_second_live_checkin(event, db):
    ticket = db.scalar(select(Ticket).where(Ticket.code == "TIX-A-001"))
    db.add(
        CheckinRecord(
            id=uuid.uuid4(),
            org_id=event.org_id,
            site_id=event.site_id,
            event_id=event.event_id,
            ticket_id=ticket.id,
            scan_id=uuid.uuid4().hex,
            checked_in_at=datetime.now(timezone.utc),
            created_by="pytest",
        )
    )
    db.commit()

    db.add(
        CheckinRecord(
            id=uuid.uuid4(),
            org_id=event.org_id,
            site_id=event.site_id,
            event_id=event.event_id,
            ticket_id=ticket.id,
            scan_id=uuid.uuid4().hex,
            checked_in_at=datetime.now(timezone.utc),
            created_by="pytest",
        )
    )
    with pytest.raises(IntegrityError) as excinfo:
        db.commit()
    assert "uq_checkin_event_ticket_live" in str(excinfo.value)
    db.rollback()


def test_soft_deleted_checkin_allows_a_new_one(event, db):
    ticket = db.scalar(select(Ticket).where(Ticket.code == "TIX-A-001"))
    first = CheckinRecord(
        id=uuid.uuid4(),
        org_id=event.org_id,
        site_id=event.site_id,
        event_id=event.event_id,
        ticket_id=ticket.id,
        scan_id=uuid.uuid4().hex,
        checked_in_at=datetime.now(timezone.utc),
        created_by="pytest",
    )
    db.add(first)
    db.commit()
    first.deleted_at = datetime.now(timezone.utc)
    db.commit()

    db.add(
        CheckinRecord(
            id=uuid.uuid4(),
            org_id=event.org_id,
            site_id=event.site_id,
            event_id=event.event_id,
            ticket_id=ticket.id,
            scan_id=uuid.uuid4().hex,
            checked_in_at=datetime.now(timezone.utc),
            created_by="pytest",
        )
    )
    db.commit()  # the partial index only covers live rows
    assert (
        db.scalar(
            select(CheckinRecord).where(
                CheckinRecord.ticket_id == ticket.id, CheckinRecord.deleted_at.is_(None)
            )
        )
        is not None
    )


def test_one_interaction_per_checkin(event, db):
    ticket = db.scalar(select(Ticket).where(Ticket.code == "TIX-A-001"))
    checkin = CheckinRecord(
        id=uuid.uuid4(),
        org_id=event.org_id,
        site_id=event.site_id,
        event_id=event.event_id,
        ticket_id=ticket.id,
        scan_id=uuid.uuid4().hex,
        checked_in_at=datetime.now(timezone.utc),
        created_by="pytest",
    )
    db.add(checkin)
    db.commit()

    def interaction() -> InteractionRecord:
        return InteractionRecord(
            id=uuid.uuid4(),
            org_id=event.org_id,
            site_id=event.site_id,
            event_id=event.event_id,
            ticket_id=ticket.id,
            checkin_id=checkin.id,
            kind="checkin_welcome",
            payload={"ticket_code": "TIX-A-001"},
            created_by="pytest",
        )

    db.add(interaction())
    db.commit()
    db.add(interaction())
    with pytest.raises(IntegrityError) as excinfo:
        db.commit()
    assert "uq_interaction_checkin_kind_live" in str(excinfo.value)
    db.rollback()


def test_ticket_status_check_constraint(event, db):
    ticket = db.scalar(select(Ticket).where(Ticket.code == "TIX-A-001"))
    ticket.status = "bogus"
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_unique_indexes_are_partial(db):
    rows = db.execute(
        text(
            "SELECT indexname, indexdef FROM pg_indexes "
            "WHERE tablename IN ('checkin_record','interaction_record') "
            "AND indexdef LIKE 'CREATE UNIQUE INDEX%'"
        )
    ).all()
    definitions = {name: ddl for name, ddl in rows}
    assert "WHERE" in definitions["uq_checkin_event_ticket_live"]
    assert "deleted_at IS NULL" in definitions["uq_checkin_event_ticket_live"]
    assert "WHERE" in definitions["uq_checkin_scan_id_live"]
    assert "WHERE" in definitions["uq_interaction_checkin_kind_live"]
