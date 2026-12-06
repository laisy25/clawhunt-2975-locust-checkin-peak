"""Deterministic fixtures + the exact scan plan used by the Locust run.

Two independent events are seeded so that two load profiles (the 15 minute
arrival scenario and a 60 second burst) can both be verified afterwards
without resetting the database between runs.

For every event:
    285 tickets = 279 active + 6 cancelled  (fictional data only)
    300 scans   = 279 first scans + 15 duplicate re-scans + 6 cancelled scans

The duplicate re-scan is always placed after the scan that checked the ticket
in, so the plan models "person scans twice" instead of "two people scan the
same ticket at once" (the concurrency test covers that case separately).

Writes locust/plan-<event>.json and evidence/seed-summary.txt.
"""

from __future__ import annotations

import json
import random
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text

from app.db import dispose_engine, get_session_factory
from app.models import CheckinRecord, InteractionRecord, MemberEvent, Organization, ScanAttempt, Site, Ticket

REPO_ROOT = Path(__file__).resolve().parents[1]
PLAN_DIR = REPO_ROOT / "locust"
EVIDENCE_DIR = REPO_ROOT / "evidence"

SEED = 20261206
NAMESPACE = uuid.UUID("6f1a2b3c-4d5e-4f60-8a9b-0c1d2e3f4a5b")
TICKETS_ACTIVE = 279
TICKETS_CANCELLED = 6
SCANS_PER_EVENT = 300
DUPLICATE_SCANS = 15  # 5% of 300
CANCELLED_SCANS = 6  # 2% of 300

EVENTS = [
    {
        "key": "scenario",
        "title": "会员开放日 · 开场前签到高峰（300 人）",
        "venue": "main hall / gate A",
        "window_seconds": 900,
        "starts_in_hours": 2,
    },
    {
        "key": "burst",
        "title": "行业沙龙 · 开场瞬时涌入（300 人）",
        "venue": "main hall / gate B",
        "window_seconds": 60,
        "starts_in_hours": 5,
    },
]

TRUNCATE_SQL = """
TRUNCATE interaction_record, scan_attempt, checkin_record, ticket,
         member_event, site, organization
RESTART IDENTITY CASCADE
"""


def _build_plan(rng: random.Random, event_key: str, ticket_codes: dict[str, str]) -> list[dict]:
    """Return 300 scans with arrival order preserved in `index`."""
    active_codes = [c for c, status in ticket_codes.items() if status == "active"]
    cancelled_codes = [c for c, status in ticket_codes.items() if status == "cancelled"]

    # Position 0 must be a first scan of an active ticket so that every
    # duplicate scan later in the window has a predecessor to duplicate.
    first_code = rng.choice(active_codes)
    remaining_codes = [c for c in active_codes + cancelled_codes if c != first_code]
    rng.shuffle(remaining_codes)

    positions = list(range(SCANS_PER_EVENT))
    candidates = [p for p in positions if p != 0]
    unique_positions = sorted({0} | set(rng.sample(candidates, len(remaining_codes))))
    dup_positions = sorted(set(positions) - set(unique_positions))

    assert len(unique_positions) == len(remaining_codes) + 1
    assert len(dup_positions) == DUPLICATE_SCANS

    slot: list[dict | None] = [None] * SCANS_PER_EVENT
    slot[0] = {"ticket_code": first_code, "kind": "valid"}
    for pos, code in zip(unique_positions[1:], remaining_codes):
        slot[pos] = {"ticket_code": code, "kind": "cancelled" if code in cancelled_codes else "valid"}

    active_slots_before: list[dict] = [slot[0]]
    for pos in range(1, SCANS_PER_EVENT):
        if pos in dup_positions:
            donor = rng.choice(active_slots_before)
            slot[pos] = {"ticket_code": donor["ticket_code"], "kind": "duplicate"}
        else:
            entry = slot[pos]
            assert entry is not None
            if entry["kind"] == "valid":
                active_slots_before.append(entry)

    scans = []
    for index, entry in enumerate(slot):
        assert entry is not None
        scans.append(
            {
                "index": index,
                "ticket_code": entry["ticket_code"],
                "kind": entry["kind"],
                "scan_id": f"{event_key[:1].upper()}-{index:03d}-{rng.getrandbits(48):012x}",
            }
        )
    return scans


def main() -> int:
    rng = random.Random(SEED)
    session = get_session_factory()()
    PLAN_DIR.mkdir(parents=True, exist_ok=True)
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []

    try:
        session.execute(text(TRUNCATE_SQL))
        session.commit()

        org_id = uuid.uuid5(NAMESPACE, f"org-{SEED}")
        site_id = uuid.uuid5(NAMESPACE, f"site-{SEED}")
        now = datetime.now(timezone.utc)

        session.add(
            Organization(
                id=org_id, org_id=org_id, site_id=site_id,
                name="示例会员空间（虚构）", created_by="seed",
            )
        )
        session.add(
            Site(
                id=site_id, org_id=org_id, site_id=site_id,
                name="示例空间 A 座（虚构）", created_by="seed",
            )
        )
        session.flush()

        for spec in EVENTS:
            event_id = uuid.uuid5(NAMESPACE, f"event-{spec['key']}-{SEED}")
            session.add(
                MemberEvent(
                    id=event_id, org_id=org_id, site_id=site_id,
                    title=spec["title"], venue=spec["venue"],
                    starts_at=now + timedelta(hours=spec["starts_in_hours"]),
                    capacity=300, created_by="seed",
                )
            )
            ticket_codes: dict[str, str] = {}
            tickets = []
            for i in range(1, TICKETS_ACTIVE + TICKETS_CANCELLED + 1):
                status = "active" if i <= TICKETS_ACTIVE else "cancelled"
                code = f"TIX-{spec['key'][:1].upper()}{i:03d}"
                ticket_codes[code] = status
                tickets.append(
                    Ticket(
                        id=uuid.uuid5(NAMESPACE, f"ticket-{spec['key']}-{i}"),
                        org_id=org_id, site_id=site_id, event_id=event_id,
                        code=code, holder_name=f"示例参会人 {i:03d}",
                        status=status, created_by="seed",
                    )
                )
            session.add_all(tickets)
            session.flush()

            scans = _build_plan(rng, spec["key"], ticket_codes)
            plan = {
                "event_key": spec["key"],
                "event_id": str(event_id),
                "org_id": str(org_id),
                "site_id": str(site_id),
                "title": spec["title"],
                "window_seconds": spec["window_seconds"],
                "tickets_issued": TICKETS_ACTIVE + TICKETS_CANCELLED,
                "scans": scans,
            }
            plan_path = PLAN_DIR / f"plan-{spec['key']}.json"
            plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")

            kind_counts: dict[str, int] = {}
            for scan in scans:
                kind_counts[scan["kind"]] = kind_counts.get(scan["kind"], 0) + 1
            lines.append(
                f"event {spec['key']}: id={event_id} tickets={plan['tickets_issued']} "
                f"scans={len(scans)} kinds={kind_counts} window={spec['window_seconds']}s "
                f"-> {plan_path.relative_to(REPO_ROOT)}"
            )

            stats = {
                "event_id": str(event_id),
                "window_seconds": spec["window_seconds"],
                "kind_counts": kind_counts,
            }
            (EVIDENCE_DIR / f"plan-stats-{spec['key']}.json").write_text(
                json.dumps(stats, ensure_ascii=False, indent=1), encoding="utf-8"
            )

        session.commit()

        # Sanity: nothing should be checked in yet.
        checkins = session.execute(text("SELECT count(*) FROM checkin_record")).scalar_one()
        attempts = session.execute(text("SELECT count(*) FROM scan_attempt")).scalar_one()
        lines.append(f"post-seed rows: checkin_record={checkins} scan_attempt={attempts}")
    finally:
        session.close()

    summary = "\n".join(lines)
    (EVIDENCE_DIR / "seed-summary.txt").write_text(summary + "\n", encoding="utf-8")
    print(summary)
    dispose_engine()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
