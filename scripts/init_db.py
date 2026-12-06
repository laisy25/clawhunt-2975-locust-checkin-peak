"""Create the schema (idempotent) and print the objects that matter for
idempotency so the DDL can be reviewed without psql.

Usage:
    python scripts/init_db.py            # create missing tables/indexes
    python scripts/init_db.py --drop     # drop and recreate (local only)
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import inspect, text

from app.db import dispose_engine, get_engine
from app.models import Base


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--drop", action="store_true", help="drop all tables first")
    args = parser.parse_args()

    engine = get_engine()
    if args.drop:
        Base.metadata.drop_all(engine)
        print("dropped all tables")
    Base.metadata.create_all(engine)
    print(f"schema ready on {engine.url.render_as_string(hide_password=True)}")

    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT tablename, indexname, indexdef
                FROM pg_indexes
                WHERE schemaname = current_schema()
                  AND tablename IN ('checkin_record','interaction_record','ticket','scan_attempt')
                ORDER BY tablename, indexname
                """
            )
        ).all()
        print("\nindexes:")
        for table, name, ddl in rows:
            print(f"  [{table}] {name}\n      {ddl}")

        unique_partials = conn.execute(
            text(
                """
                SELECT count(*) FROM pg_indexes
                WHERE schemaname = current_schema()
                  AND indexdef LIKE 'CREATE UNIQUE INDEX%'
                  AND indexdef LIKE '%WHERE%deleted_at IS NULL%'
                """
            )
        ).scalar_one()
        print(f"\npartial unique indexes over live rows: {unique_partials}")

    insp = inspect(engine)
    tables = sorted(t for t in insp.get_table_names() if not t.startswith("pg_"))
    print("tables: " + ", ".join(tables))
    dispose_engine()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
