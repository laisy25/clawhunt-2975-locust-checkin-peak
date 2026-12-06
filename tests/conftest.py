"""Shared fixtures: real PostgreSQL, truncated per test.

The suite talks to a real PostgreSQL 16 database on purpose: the idempotency
guarantee is a partial unique index, and SQLite cannot express it.
"""

from __future__ import annotations

import os
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

if not os.environ.get("DATABASE_URL"):
    pytest.skip(
        "DATABASE_URL is required: the idempotency guarantee is a PostgreSQL partial "
        "unique index and cannot be exercised on SQLite.",
        allow_module_level=True,
    )

from sqlalchemy import text  # noqa: E402

from app.db import dispose_engine, get_engine, get_session_factory  # noqa: E402
from app.models import Base, MemberEvent, Organization, Site, Ticket  # noqa: E402

TRUNCATE = """
TRUNCATE interaction_record, scan_attempt, checkin_record, ticket,
         member_event, site, organization
RESTART IDENTITY CASCADE
"""


@dataclass
class EventFixture:
    org_id: uuid.UUID
    site_id: uuid.UUID
    event_id: uuid.UUID

    def add_ticket(self, code: str, status: str = "active") -> uuid.UUID:
        session = get_session_factory()()
        try:
            ticket = Ticket(
                id=uuid.uuid4(),
                org_id=self.org_id,
                site_id=self.site_id,
                event_id=self.event_id,
                code=code,
                holder_name=f"fixture {code}",
                status=status,
                created_by="pytest",
            )
            session.add(ticket)
            session.commit()
            return ticket.id
        finally:
            session.close()

    def headers(self) -> dict[str, str]:
        return {"X-Org-Id": str(self.org_id), "X-Site-Id": str(self.site_id)}


@pytest.fixture(scope="session", autouse=True)
def schema() -> None:
    Base.metadata.create_all(get_engine())
    yield
    dispose_engine()


@pytest.fixture()
def clean_db() -> None:
    session = get_session_factory()()
    try:
        session.execute(text(TRUNCATE))
        session.commit()
    finally:
        session.close()


@pytest.fixture()
def event(clean_db: None) -> EventFixture:
    session = get_session_factory()()
    org_id = uuid.uuid4()
    site_id = uuid.uuid4()
    event_id = uuid.uuid4()
    try:
        session.add(
            Organization(id=org_id, org_id=org_id, site_id=site_id, name="fixture org", created_by="pytest")
        )
        session.add(Site(id=site_id, org_id=org_id, site_id=site_id, name="fixture site", created_by="pytest"))
        session.add(
            MemberEvent(
                id=event_id,
                org_id=org_id,
                site_id=site_id,
                title="fixture event",
                venue="gate A",
                starts_at=datetime.now(timezone.utc) + timedelta(hours=1),
                capacity=300,
                created_by="pytest",
            )
        )
        session.commit()
    finally:
        session.close()

    fixture = EventFixture(org_id=org_id, site_id=site_id, event_id=event_id)
    fixture.add_ticket("TIX-A-001")
    fixture.add_ticket("TIX-A-002")
    fixture.add_ticket("TIX-A-003", status="cancelled")
    fixture.add_ticket("TIX-A-004", status="refunded")
    return fixture


@pytest.fixture()
def client(event: EventFixture):
    from fastapi.testclient import TestClient

    from app.main import app

    test_client = TestClient(app)
    test_client.headers.update(event.headers())
    yield test_client
    test_client.close()


@pytest.fixture()
def db():
    session = get_session_factory()()
    yield session
    session.close()
