"""Collect the test + schema evidence files (UTF-8, no shell redirection).

Runs `python -m pytest` (without -q, so the summary line is unambiguous) and
writes evidence/tests.txt.  Also dumps the schema DDL to evidence/ddl.txt.

Use a *dedicated* test database: the suite truncates its tables, and the load
test evidence lives in the main database.
"""

from __future__ import annotations

import os
import platform
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text

from app.db import dispose_engine, get_engine

REPO_ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = REPO_ROOT / "evidence"


def main() -> int:
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    engine = get_engine()
    with engine.connect() as conn:
        pg_version = conn.execute(text("SHOW server_version")).scalar_one()
        ddl_rows = conn.execute(
            text(
                """
                SELECT tablename, indexname, indexdef
                FROM pg_indexes
                WHERE schemaname = current_schema()
                ORDER BY tablename, indexname
                """
            )
        ).all()

    ddl_lines = [f"-- PostgreSQL {pg_version} · schema of database {engine.url.database}", ""]
    for table, index, ddl in ddl_rows:
        ddl_lines.append(f"[{table}] {index}")
        ddl_lines.append(f"    {ddl}")
    (EVIDENCE / "ddl.txt").write_text("\n".join(ddl_lines) + "\n", encoding="utf-8")

    completed = subprocess.run(
        [sys.executable, "-m", "pytest"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONUTF8": "1"},
    )
    header = [
        "pytest evidence for task 2975 (check-in idempotency under load)",
        f"generated_at : {datetime.now().astimezone().isoformat(timespec='seconds')}",
        f"command      : python -m pytest",
        f"python       : {platform.python_version()} ({platform.platform()})",
        f"database     : {engine.url.render_as_string(hide_password=True)} (PostgreSQL {pg_version})",
        "=" * 78,
        "",
    ]
    body = completed.stdout + ("\n[stderr]\n" + completed.stderr if completed.stderr.strip() else "")
    (EVIDENCE / "tests.txt").write_text("\n".join(header) + body, encoding="utf-8")

    tail = [line for line in completed.stdout.splitlines() if line.strip()][-1:] or ["<no output>"]
    print(f"pytest exit={completed.returncode} | {tail[0]}")
    print(f"wrote evidence/tests.txt and evidence/ddl.txt")
    dispose_engine()
    return 0 if completed.returncode == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
