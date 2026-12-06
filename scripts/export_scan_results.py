"""Export the per-scan result table (300 rows per event) for review.

Every planned scan is matched with its `scan_attempt` audit row and, when
accepted, with its check-in row.  This is the table a reviewer can diff
against the plan without running SQL.
"""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text

from app.db import dispose_engine, get_engine

REPO_ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = REPO_ROOT / "evidence"
PLAN_FILES = ["plan-scenario.json", "plan-burst.json"]

KIND_TO_RESULT = {"valid": "accepted", "duplicate": "duplicate", "cancelled": "rejected"}


def main() -> int:
    engine = get_engine()
    exit_code = 0
    with engine.connect() as conn:
        for plan_name in PLAN_FILES:
            plan = json.loads((REPO_ROOT / "locust" / plan_name).read_text(encoding="utf-8"))
            event_id = plan["event_id"]
            attempts = {
                row.scan_id: (row.result, row.reason, row.latency_ms)
                for row in conn.execute(
                    text(
                        "SELECT scan_id, result, reason, latency_ms FROM scan_attempt "
                        "WHERE event_id = :e"
                    ),
                    {"e": event_id},
                )
            }
            checkins = {
                row.ticket_id: row.id
                for row in conn.execute(
                    text(
                        "SELECT ticket_id, id FROM checkin_record "
                        "WHERE event_id = :e AND deleted_at IS NULL"
                    ),
                    {"e": event_id},
                )
            }
            tickets = {
                row.code: (row.id, row.status)
                for row in conn.execute(
                    text("SELECT code, id, status FROM ticket WHERE event_id = :e"),
                    {"e": event_id},
                )
            }

            tag = plan_name.replace("plan-", "").replace(".json", "")
            out = EVIDENCE / f"scan-results-{tag}.csv"
            EVIDENCE.mkdir(parents=True, exist_ok=True)
            rows = 0
            mismatches = 0
            with out.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(
                    [
                        "index",
                        "ticket_code",
                        "plan_kind",
                        "scan_id",
                        "ticket_status",
                        "attempt_result",
                        "attempt_reason",
                        "latency_ms",
                        "checkin_id",
                        "expected_result",
                        "match",
                    ]
                )
                for scan in plan["scans"]:
                    ticket_id, ticket_status = tickets.get(scan["ticket_code"], (None, "?"))
                    result, reason, latency = attempts.get(scan["scan_id"], ("MISSING", "", ""))
                    expected = KIND_TO_RESULT[scan["kind"]]
                    matched = result == expected
                    mismatches += 0 if matched else 1
                    writer.writerow(
                        [
                            scan["index"],
                            scan["ticket_code"],
                            scan["kind"],
                            scan["scan_id"],
                            ticket_status,
                            result,
                            reason or "",
                            latency,
                            checkins.get(ticket_id, "") if result == "accepted" else "",
                            expected,
                            "OK" if matched else "MISMATCH",
                        ]
                    )
                    rows += 1
            print(f"{out.relative_to(REPO_ROOT)}: {rows} rows, {mismatches} mismatches")
            exit_code |= 0 if mismatches == 0 and rows == len(plan["scans"]) else 1
    dispose_engine()
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
