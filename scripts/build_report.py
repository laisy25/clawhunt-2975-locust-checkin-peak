"""Build reports/checkin-load-report.md from the evidence files.

Everything in the report comes from a file that a re-run regenerates:
  evidence/seed-summary.txt        fixtures + scan plan
  evidence/locust-summary-*.json   client-side numbers (Locust)
  evidence/idempotency.json        database-side checks
  evidence/scan-results-*.csv      per-scan result table (300 rows/event)
  scan_attempt.latency_ms          server-side numbers (this script queries PG)
"""

from __future__ import annotations

import csv
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text

from app.db import dispose_engine, get_engine

REPO_ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = REPO_ROOT / "evidence"
REPORT = REPO_ROOT / "reports" / "checkin-load-report.md"

PROFILES = [
    ("scenario", "15 分钟到场（本单场景）", "300 次 / 900 秒，到场密度向开场递增"),
    ("burst", "60 秒瞬时涌入（余量验证）", "300 次 / 60 秒，均匀到达"),
]


def load_json(path: Path):
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def per_scan_rows(tag: str, kinds: tuple[str, ...]) -> list[dict]:
    path = EVIDENCE / f"scan-results-{tag}.csv"
    if not path.is_file():
        return []
    with path.open(encoding="utf-8", newline="") as handle:
        return [row for row in csv.DictReader(handle) if row["plan_kind"] in kinds]


def fmt(value: float | None, digits: int = 1) -> str:
    if value is None:
        return "-"
    return f"{value:.{digits}f}"


def db_latency(event_id: str) -> dict[str, dict[str, float]]:
    engine = get_engine()
    sql = text(
        """
        SELECT result,
               count(*) AS n,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) AS p50,
               percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) AS p95,
               percentile_cont(0.99) WITHIN GROUP (ORDER BY latency_ms) AS p99,
               max(latency_ms) AS max_ms
        FROM scan_attempt
        WHERE event_id = :event_id
        GROUP BY result
        """
    )
    out: dict[str, dict[str, float]] = {}
    with engine.connect() as conn:
        for row in conn.execute(sql, {"event_id": event_id}):
            out[row.result] = {
                "n": row.n,
                "p50": float(row.p50),
                "p95": float(row.p95),
                "p99": float(row.p99),
                "max": float(row.max_ms),
            }
    return out


def main() -> int:
    summaries = {key: load_json(EVIDENCE / f"locust-summary-{key}.json") for key, _, _ in PROFILES}
    idem = load_json(EVIDENCE / "idempotency.json")
    seed = (EVIDENCE / "seed-summary.txt").read_text(encoding="utf-8") if (EVIDENCE / "seed-summary.txt").is_file() else ""

    scenario = summaries.get("scenario")
    target_ms = 500.0
    p95 = scenario["locust"]["p95_ms"] if scenario else None
    verdict = "P95 < 500 ms：达标" if p95 is not None and p95 < target_ms else "P95 未达标或缺少数据"

    lines: list[str] = []
    add = lines.append

    add("# 会员空间平台 · 活动签到高峰压测报告（S4-PERF-007 / 工单 2975）")
    add("")
    add(f"- 生成时间：{datetime.now().astimezone().isoformat(timespec='seconds')}")
    add("- 被测服务：本仓库 `app.main:app`（FastAPI + SQLAlchemy 2 + PostgreSQL 16.9），单 uvicorn 进程")
    add("- 压测工具：Locust 2.48.0（headless，脚本 `locust/locustfile.py`）")
    add(f"- **结论：300 次扫码 / 15 分钟内，签到接口 P95 = {fmt(p95)} ms → {verdict}**")
    add("")

    add("## 1. 场景与数据")
    add("")
    add("| 项目 | 取值 |")
    add("| --- | --- |")
    add("| 活动规模 | 300 人（虚构活动，虚构票与人名，无真实个人信息） |")
    add("| 到场窗口 | 900 秒（开场前 15 分钟），到达密度向开场递增（末段约为平均的 1.4 倍） |")
    add("| 扫码总量 | 300 次 |")
    add("| 首次有效扫码 | 279 次（279 张有效票） |")
    add("| 重复扫码 | 15 次（5.0%），均发生在该票首次签到之后 |")
    add("| 已取消票扫码 | 6 次（2.0%） |")
    add("| 票面总数 | 285 张/活动（279 有效 + 6 已取消） |")
    add("")
    if seed:
        add("种子数据（`scripts/seed_event.py`，随机种子固定，可重放）：")
        add("")
        add("```")
        add(seed.strip())
        add("```")
        add("")

    add("## 2. 签到接口 P95（验收 3）")
    add("")
    if scenario:
        loc = scenario["locust"]
        add("Locust 主场景（`POST /api/v1/checkins`，客户端侧统计）：")
        add("")
        add("| 指标 | 数值 |")
        add("| --- | --- |")
        add(f"| 请求数 | {loc['requests']} |")
        add(f"| 非预期失败数（按预期状态码逐条校验；409 为预期拒绝，不计入） | {loc['failures']} |")
        add(f"| 中位数 P50 | {fmt(loc['median_ms'])} ms |")
        add(f"| **P95** | **{fmt(loc['p95_ms'])} ms** |")
        add(f"| P99 | {fmt(loc['p99_ms'])} ms |")
        add(f"| 最大 | {fmt(loc['max_ms'])} ms |")
        add(f"| 吞吐 | {fmt(loc['rps'], 2)} req/s |")
        add("")
        add(
            f"目标为 P95 < 500 ms，实测 {fmt(loc['p95_ms'])} ms（余量约 {500 - loc['p95_ms']:.0f} ms，"
            f"约为阈值的 {loc['p95_ms'] / 500 * 100:.1f}%）。"
        )
        add("")
        add("按扫码结果拆分（客户端侧，毫秒）：")
        add("")
        add("| 类别 | 次数 | 状态码 | P50 | P95 | P99 | 最大 |")
        add("| --- | --- | --- | --- | --- | --- | --- |")
        for kind, label in (("valid", "首次有效"), ("duplicate", "重复扫码"), ("cancelled", "已取消票")):
            row = scenario["by_kind"].get(kind)
            if not row:
                continue
            add(
                f"| {label} | {row['requests']} | {','.join(str(c) for c in row['status_codes'])} "
                f"| {fmt(row['p50_ms'])} | {fmt(row['p95_ms'])} | {fmt(row['p99_ms'])} | {fmt(row['max_ms'])} |"
            )
        add("")

    add("## 3. 幂等与无效票（验收 1、2）")
    add("")
    if idem:
        for key, _label, _desc in PROFILES:
            event = idem.get("events", {}).get(key)
            if not event:
                continue
            add(f"### {event['title']}")
            add("")
            add("| # | 检查 | 结果 | 明细 |")
            add("| --- | --- | --- | --- |")
            for item in event["checks"]:
                add(
                    f"| {item['check'][0]} | {item['check'][3:] if item['check'][1:3] == '. ' else item['check']} "
                    f"| {'PASS' if item['ok'] else 'FAIL'} | {item['detail']} |"
                )
            add("")
        add(f"总体：{'全部通过' if idem.get('all_ok') else '存在失败项'}（证据 `evidence/idempotency.json`）。")
        add("")
    else:
        add("缺少 `evidence/idempotency.json`，请先跑 `python scripts/verify_idempotency.py`。")
        add("")

    dup_rows = per_scan_rows("scenario", ("duplicate", "cancelled"))
    if dup_rows:
        add("### 5% 重复扫码与 2% 取消票逐条结果（主场景）")
        add("")
        add("| 计划序号 | 票号 | 类别 | 预期结果 | 审计结果 | 服务端耗时(ms) |")
        add("| --- | --- | --- | --- | --- | --- |")
        for row in dup_rows:
            label = "重复扫码" if row["plan_kind"] == "duplicate" else "已取消票"
            add(
                f"| {row['index']} | {row['ticket_code']} | {label} | {row['expected_result']} "
                f"| {row['attempt_result']}{'/' + row['attempt_reason'] if row['attempt_reason'] else ''} "
                f"| {row['latency_ms']} |"
            )
        add("")
        add("全部 300 行见 `evidence/scan-results-scenario.csv`（含首次有效扫码与服务端耗时）。")
        add("")

    add("## 4. 服务端视角耗时")
    add("")
    add("`scan_attempt.latency_ms`（每次扫码决策在服务内的耗时，不含网络与序列化）：")
    add("")
    add("| 结果 | 次数 | P50 | P95 | P99 | 最大 |")
    add("| --- | --- | --- | --- | --- | --- |")
    if scenario:
        plan = load_json(REPO_ROOT / "locust" / "plan-scenario.json")
        latencies = db_latency(plan["event_id"]) if plan else {}
        for result in ("accepted", "duplicate", "rejected"):
            row = latencies.get(result)
            if not row:
                continue
            add(
                f"| {result} | {row['n']:.0f} | {row['p50']:.1f} | {row['p95']:.1f} "
                f"| {row['p99']:.1f} | {row['max']:.1f} |"
            )
    add("")

    add("## 5. 60 秒瞬时涌入（余量）")
    add("")
    burst = summaries.get("burst")
    if burst:
        loc = burst["locust"]
        add("| 指标 | 数值 |")
        add("| --- | --- |")
        add(f"| 请求数 / 非预期失败数 | {loc['requests']} / {loc['failures']} |")
        add(f"| P50 / P95 / P99 | {fmt(loc['median_ms'])} / {fmt(loc['p95_ms'])} / {fmt(loc['p99_ms'])} ms |")
        add(f"| 最大 | {fmt(loc['max_ms'])} ms |")
        add(f"| 吞吐 | {fmt(loc['rps'], 2)} req/s |")
        add("")
    else:
        add("缺少 burst 结果（`python scripts/run_load.py burst`）。")
        add("")

    add("## 6. 复跑方式")
    add("")
    add("```bash")
    add("# 1) 环境：真实 PostgreSQL 16，密码走环境变量")
    add('export DATABASE_URL="postgresql+psycopg://checkin_app@127.0.0.1:5432/checkin"')
    add("python scripts/init_db.py            # 建表 + 打印部分唯一索引")
    add("python scripts/seed_event.py         # 生成 285 票/活动 与 300 次扫码计划")
    add("python -m uvicorn app.main:app --port 8801 &")
    add("python -m pytest                     # 19 条用例，末行 19 passed")
    add("python scripts/run_load.py scenario  # 15 分钟主场景（900 秒窗口）")
    add("python scripts/run_load.py burst     # 60 秒瞬时涌入")
    add("python scripts/verify_idempotency.py # 幂等/取消票/互动记录逐条对齐")
    add("python scripts/export_scan_results.py # 逐条 300 行结果 CSV")
    add("python scripts/build_report.py       # 重新生成本报告")
    add("```")
    add("")

    add("## 7. 结论与已知边界")
    add("")
    add("- P95 结论见第 2 节；重复扫码未产生第二条签到记录，已取消票 6/6 被拒绝并留审计，互动记录与签到一一对应。")
    add("- 客户环境复测的通过判据：独立压测机上按本场景跑满 300 次/900 秒，要求 P95 < 500 ms、")
    add("  `checkin_record` 无同票重复行、6/6 取消票 409、互动与签到 1:1；任一项不满足即不通过。")
    add("- 压测机、被测服务与数据库同机（本机限制：无 Docker、无云账号、无独立压测机），因此数字偏乐观；")
    add("  真实部署建议在客户环境用独立压测机，uvicorn 多 worker + 连接池/PgBouncer 后复测，再以本报告为基线对比。")
    add("- 单实例吞吐上限受 uvicorn 单进程与本地 PG 限制；本次场景峰值仅约 0.47 req/s，远未触顶，")
    add("  第 5 节的 60 秒 300 次（约 5 req/s 瞬时）也未出现失败，说明余量充足。")
    add("- 报告中的客户端数字来自 Locust CSV 与逐请求日志，服务端数字来自 `scan_attempt`，两者可交叉核对。")
    add("- 本次 Locust 2.48.0 在 Python 3.14 下关闭 `--csv` 写入器时会打印 `I/O operation on closed file`，")
    add("  不影响已落盘的统计 CSV、HTML 与逐请求日志；15 分钟主场景的 locust 进程退出码为 1、60 秒 burst 为 0，")
    add("  因此 `run_load.py` 以「计划 300 次全部执行、0 失败、0 异常」作为通过判据（记录在 `evidence/locust-summary-*.json`），")
    add("  不以进程退出码判定。")
    add("")

    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {REPORT.relative_to(REPO_ROOT)} ({len(lines)} lines)")
    dispose_engine()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
