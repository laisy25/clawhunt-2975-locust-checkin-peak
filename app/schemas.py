"""HTTP schemas for the check-in API."""

from __future__ import annotations

import uuid

from pydantic import BaseModel, Field


class CheckinRequest(BaseModel):
    event_id: uuid.UUID
    ticket_code: str = Field(min_length=3, max_length=32)
    scan_id: str = Field(
        min_length=8,
        max_length=64,
        description="Client-generated id unique per physical scan; a retry reuses it.",
    )
    device_id: str | None = Field(default=None, max_length=64)


class CheckinResponse(BaseModel):
    status: str
    duplicate: bool = False
    replayed: bool = False
    ticket_code: str
    checkin_id: uuid.UUID | None = None
    interaction_id: uuid.UUID | None = None
    checked_in_at: str | None = None
    first_checked_in_at: str | None = None
    reason: str | None = None
    server_ms: float


class EventStats(BaseModel):
    event_id: uuid.UUID
    tickets_total: int
    tickets_used: int
    tickets_cancelled: int
    checkins: int
    interactions: int
    scans_accepted: int
    scans_duplicate: int
    scans_rejected: int
