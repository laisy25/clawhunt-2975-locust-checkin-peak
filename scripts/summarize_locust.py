"""Turn the Locust CSV + per-request log into a small JSON summary.

Client-side numbers come from Locust itself (CSV) and from the per-request
JSONL written by the locustfile listener (which keeps the scan kind so the
report can show the 279/15/6 split).
"""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = REPO_ROOT / "evidence"


def percentile(values: list[float], p: float) -> float:
    """Same definition Locust uses in its stats CSV (round index, 0-based),
    so the per-request log and the CSV agree instead of showing two different
    99th percentiles."""
    if not values:
        return float("nan")
    ordered = sorted(values)
    index = min(int(round(p / 100.0 * len(ordered))), len(ordered) - 1)
    return float(ordered[index])


def read_stats(prefix: Path) -> dict:
    path = Path(str(prefix) + "_stats.csv")
    if not path.is_file():
        raise SystemExit(f"missing {path}")
    with path.open(encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            if row.get("Name") == "Aggregated":
                return {
                    "requests": int(row["Request Count"]),
                    "failures": int(row["Failure Count"]),
                    "median_ms": float(row["50%"]),
                    "p95_ms": float(row["95%"]),
                    "p99_ms": float(row["99%"]),
                    "max_ms": float(row["Max Response Time"]),
                    "rps": float(row["Requests/s"]),
                    "failures_detail": None,
                }
    raise SystemExit(f"no Aggregated row in {path}")


def read_requests(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    return rows


def main() -> int:
    tag = sys.argv[1] if len(sys.argv) > 1 else "scenario"
    locust_exit_code = 0
    if "--locust-exit-code" in sys.argv:
        locust_exit_code = int(sys.argv[sys.argv.index("--locust-exit-code") + 1])
    prefix = EVIDENCE / f"locust-{tag}"
    stats = read_stats(prefix)
    requests = read_requests(EVIDENCE / f"locust-requests-{tag}.jsonl")

    client_times = [r["response_time_ms"] for r in requests]
    server_times = [r["server_ms"] for r in requests if r.get("server_ms") is not None]

    by_kind = {}
    for kind in ("valid", "duplicate", "cancelled"):
        subset = [r for r in requests if r["kind"] == kind]
        by_kind[kind] = {
            "requests": len(subset),
            "status_codes": sorted({r["status_code"] for r in subset}),
            "p50_ms": percentile([r["response_time_ms"] for r in subset], 50),
            "p95_ms": percentile([r["response_time_ms"] for r in subset], 95),
            "p99_ms": percentile([r["response_time_ms"] for r in subset], 99),
            "max_ms": max((r["response_time_ms"] for r in subset), default=float("nan")),
        }

    summary = {
        "tag": tag,
        "locust": stats,
        "locust_exit_code": locust_exit_code,
        "client_requests_logged": len(client_times),
        "client_p50_ms": percentile(client_times, 50),
        "client_p95_ms": percentile(client_times, 95),
        "client_p99_ms": percentile(client_times, 99),
        "client_max_ms": max(client_times) if client_times else float("nan"),
        "server_p50_ms": percentile(server_times, 50),
        "server_p95_ms": percentile(server_times, 95),
        "server_p99_ms": percentile(server_times, 99),
        "by_kind": by_kind,
        "exceptions": [r for r in requests if r.get("exception")],
        "failures_csv": str(Path(str(prefix) + "_failures.csv")),
    }
    plan_path = REPO_ROOT / "locust" / f"plan-{tag}.json"
    planned = 0
    if plan_path.is_file():
        planned = len(json.loads(plan_path.read_text(encoding="utf-8"))["scans"])

    summary["planned_scans"] = planned
    ok = (
        len(requests) == planned > 0
        and stats["failures"] == 0
        and not [r for r in requests if r.get("exception")]
    )
    summary["ok"] = ok
    summary["verdict"] = (
        f"{len(requests)}/{planned} planned scans executed, {stats['failures']} failures"
    )

    out = EVIDENCE / f"locust-summary-{tag}.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")

    print(
        f"[{tag}] requests={stats['requests']}/{planned} failures={stats['failures']} "
        f"locust p95={stats['p95_ms']:.0f}ms | client p50={summary['client_p50_ms']:.0f}ms "
        f"p95={summary['client_p95_ms']:.0f}ms p99={summary['client_p99_ms']:.0f}ms "
        f"| server p95={summary['server_p95_ms']:.0f}ms | locust_exit={locust_exit_code} "
        f"-> {'OK' if ok else 'NOT OK'} ({out.relative_to(REPO_ROOT)})"
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
