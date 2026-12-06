"""Verify the load-test claims against the database, 1:1 with the scan plan.

Checks per event:
  A. no (event, ticket) has more than one live check-in row;
  B. every first scan produced exactly one check-in (279);
  C. every duplicate scan (15) was answered as duplicate and created no row;
  D. every cancelled scan (6) was rejected with TICKET_CANCELLED and created
     no row and no interaction;
  E. closed loop: 279 check-ins <-> 279 welcome interactions, one per
     check-in, no orphans;
  F. the DB counts equal the plan, scan by scan (accepted/duplicate/rejected).

Exit code 1 if any check fails.  Writes evidence/idempotency.json.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text

from app.db import dispose_engine, get_engine

REPO_ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = REPO_ROOT / "evidence"
PLAN_DIR = REPO_ROOT / "locust"

KIND_TO_RESULT = {"valid": "accepted", "duplicate": "duplicate", "cancelled": "rejected"}

PLAN_FILES = {
    "scenario": PLAN_DIR / "plan-scenario.json",
    "burst": PLAN_DIR / "plan-burst.json",
}


def _scalar(conn, sql: str, **params):
    return conn.execute(text(sql), params).scalar_one()


def verify_event(conn, key: str, plan: dict) -> list[dict]:
    event_id = plan["event_id"]
    scans = plan["scans"]
    checks: list[dict] = []

    def check(name: str, ok: bool, detail: str) -> None:
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    dup_groups = _scalar(
        conn,
        """
        SELECT count(*) FROM (
            SELECT event_id, ticket_id FROM checkin_record
            WHERE event_id = :event_id AND deleted_at IS NULL
            GROUP BY event_id, ticket_id HAVING count(*) > 1
        ) dup
        """,
        event_id=event_id,
    )
    check("A. 同一张票只有一条签到记录（无重复行）", dup_groups == 0, f"重复分组 = {dup_groups}")

    checkins = _scalar(
        conn,
        "SELECT count(*) FROM checkin_record WHERE event_id = :e AND deleted_at IS NULL",
        e=event_id,
    )
    valid_scans = sum(1 for s in scans if s["kind"] == "valid")
    check("B. 首次扫码 = 签到记录数", checkins == valid_scans, f"checkin_record = {checkins} / 计划首次扫码 = {valid_scans}")

    dup_scan_count = sum(1 for s in scans if s["kind"] == "duplicate")
    dup_answered = _scalar(
        conn,
        "SELECT count(*) FROM scan_attempt WHERE event_id = :e AND result = 'duplicate'",
        e=event_id,
    )
    check(
        "C. 重复扫码全部被识别为 duplicate 且未新增签到",
        dup_answered == dup_scan_count and checkins == valid_scans,
        f"duplicate 审计行 = {dup_answered} / 计划重复扫码 = {dup_scan_count}",
    )

    cancelled_scans = sum(1 for s in scans if s["kind"] == "cancelled")
    rejected = _scalar(
        conn,
        """
        SELECT count(*) FROM scan_attempt
        WHERE event_id = :e AND result = 'rejected' AND reason = 'TICKET_CANCELLED'
        """,
        e=event_id,
    )
    cancelled_with_checkin = _scalar(
        conn,
        """
        SELECT count(*) FROM ticket t
        JOIN checkin_record c ON c.ticket_id = t.id AND c.deleted_at IS NULL
        WHERE t.event_id = :e AND t.status = 'cancelled'
        """,
        e=event_id,
    )
    check(
        "D. 已取消票全部被拒绝（409/TICKET_CANCELLED），无签到、无互动",
        rejected == cancelled_scans and cancelled_with_checkin == 0,
        f"拒绝审计行 = {rejected} / 计划已取消扫码 = {cancelled_scans}；已取消票的签到行 = {cancelled_with_checkin}",
    )

    interactions = _scalar(
        conn,
        "SELECT count(*) FROM interaction_record WHERE event_id = :e AND deleted_at IS NULL",
        e=event_id,
    )
    orphan_interactions = _scalar(
        conn,
        """
        SELECT count(*) FROM interaction_record i
        LEFT JOIN checkin_record c ON c.id = i.checkin_id
        WHERE i.event_id = :e AND i.deleted_at IS NULL
          AND (c.id IS NULL OR c.deleted_at IS NOT NULL)
        """,
        e=event_id,
    )
    checkins_without_interaction = _scalar(
        conn,
        """
        SELECT count(*) FROM checkin_record c
        LEFT JOIN interaction_record i
               ON i.checkin_id = c.id AND i.kind = 'checkin_welcome' AND i.deleted_at IS NULL
        WHERE c.event_id = :e AND c.deleted_at IS NULL AND i.id IS NULL
        """,
        e=event_id,
    )
    check(
        "E. 互动记录一一对应：每个签到恰好一条，无孤儿",
        interactions == checkins and orphan_interactions == 0 and checkins_without_interaction == 0,
        f"互动 = {interactions} / 签到 = {checkins}；孤儿 = {orphan_interactions}；缺互动 = {checkins_without_interaction}",
    )

    rows = conn.execute(
        text("SELECT scan_id, result, reason FROM scan_attempt WHERE event_id = :e"),
        {"e": event_id},
    ).all()
    by_scan_id = {row.scan_id: (row.result, row.reason) for row in rows}
    missing = [s["scan_id"] for s in scans if s["scan_id"] not in by_scan_id]
    mismatched = [
        s["scan_id"]
        for s in scans
        if s["scan_id"] in by_scan_id
        and by_scan_id[s["scan_id"]][0] != KIND_TO_RESULT[s["kind"]]
    ]
    check(
        "F. 300 次扫码与计划逐条对齐（accepted 279 / duplicate 15 / rejected 6）",
        not missing and not mismatched and len(rows) == len(scans),
        f"审计行 = {len(rows)} / 计划 = {len(scans)}；缺失 = {len(missing)}；结果不符 = {len(mismatched)}",
    )

    used_tickets = _scalar(
        conn,
        "SELECT count(*) FROM ticket WHERE event_id = :e AND status = 'used'",
        e=event_id,
    )
    used_without_time = _scalar(
        conn,
        "SELECT count(*) FROM ticket WHERE event_id = :e AND status = 'used' AND checked_in_at IS NULL",
        e=event_id,
    )
    check(
        "G. 票状态与签到时间同步（279 used，checked_in_at 非空）",
        used_tickets == valid_scans and used_without_time == 0,
        f"used 票 = {used_tickets}；缺时间的 used 票 = {used_without_time}",
    )

    latency_rows = _scalar(
        conn,
        "SELECT count(*) FROM scan_attempt WHERE event_id = :e AND latency_ms IS NOT NULL",
        e=event_id,
    )
    check(
        "H. 每次扫码都记了服务端耗时（可用于 P95 复核）",
        latency_rows == len(scans),
        f"有 latency_ms 的审计行 = {latency_rows} / {len(scans)}",
    )
    return checks


def main() -> int:
    engine = get_engine()
    results: dict[str, object] = {}
    all_ok = True
    with engine.connect() as conn:
        index_rows = conn.execute(
            text(
                "SELECT indexname FROM pg_indexes WHERE tablename IN "
                "('checkin_record','interaction_record') AND indexdef LIKE 'CREATE UNIQUE INDEX%' "
                "AND indexdef LIKE '%deleted_at IS NULL%'"
            )
        ).all()
        names = {r.indexname for r in index_rows}
        required = {"uq_checkin_event_ticket_live", "uq_checkin_scan_id_live", "uq_interaction_checkin_kind_live"}
        schema_ok = required.issubset(names)
        all_ok &= schema_ok
        print(("PASS " if schema_ok else "FAIL ") + "S. 部分唯一索引存在：" + ", ".join(sorted(required)))

        for key, path in PLAN_FILES.items():
            if not path.is_file():
                print(f"SKIP {key}: plan file missing ({path})")
                continue
            plan = json.loads(path.read_text(encoding="utf-8"))
            checks = verify_event(conn, key, plan)
            results[key] = {
                "event_id": plan["event_id"],
                "title": plan["title"],
                "checks": checks,
            }
            print(f"\n--- event {key}: {plan['title']} ---")
            for item in checks:
                mark = "PASS" if item["ok"] else "FAIL"
                all_ok &= item["ok"]
                print(f"{mark} {item['check']} :: {item['detail']}")

    payload = {
        "generated_at": __import__("datetime").datetime.now().astimezone().isoformat(timespec="seconds"),
        "schema_ok": bool(schema_ok),
        "all_ok": bool(all_ok),
        "events": results,
    }
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    (EVIDENCE / "idempotency.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print(f"\n{'ALL CHECKS PASSED' if all_ok else 'CHECKS FAILED'} -> evidence/idempotency.json")
    dispose_engine()
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
