# 会员空间平台 · 活动签到高峰压测（S4-PERF-007 / 工单 2975）

用 Locust 复现一场 300 人活动的签到高峰：开场前 15 分钟内 300 次扫码，其中 5% 重复扫码、2% 扫已取消的票。
本仓库既是被测服务（真 PostgreSQL 16 + FastAPI），也是压测脚本、幂等校验与结果报告。

## 结论速览

| 验收项 | 结果 | 证据 |
| --- | --- | --- |
| 1. 重复扫码不产生重复签到记录 | 15/15 次重复扫码被识别为 `duplicate`，`(event_id, ticket_id)` 只有一条签到记录 | `evidence/idempotency.json` 检查 A/C/F |
| 2. 已取消的票全部被拒绝 | 6/6 次返回 409 `TICKET_CANCELLED`，无签到、无互动，且留拒绝审计 | 同上检查 D/F |
| 3. 签到接口 P95 < 500 ms | 见 `reports/checkin-load-report.md` 第 2 节（Locust 真实 900 秒窗口） | `evidence/locust-scenario_stats.csv`、`evidence/locust-scenario.html` |
| 交互记录写入正确 | 279 条签到 ↔ 279 条 `checkin_welcome`，一一对应无孤儿 | 检查 E |

## 目录结构

```
app/                    被测服务（FastAPI + SQLAlchemy 2）
  models.py             6 张业务表；幂等靠 3 个部分唯一索引
  services/checkin.py   签到决策：快路径 / ON CONFLICT 竞态 / 取消票拒绝 / 互动写入
  api/checkin.py        POST /api/v1/checkins、GET /api/v1/events/{id}/stats、/healthz
locust/locustfile.py    Locust 脚本：到场节奏由 pacer greenlet 控制，扫描计划来自 plan-*.json
scripts/init_db.py      建表并打印部分唯一索引（DDL 可核对）
scripts/seed_event.py   固定随机种子，生成 285 票/活动 + 300 次扫码计划（plan-scenario/plan-burst.json）
scripts/run_load.py     两个 profile：scenario（300 次/900 秒，密度递增）、burst（300 次/60 秒）
scripts/verify_idempotency.py  逐条对齐计划与库内结果的 8 项检查
scripts/export_scan_results.py 导出 300 行/活动的逐条结果 CSV（evidence/scan-results-*.csv）
scripts/summarize_locust.py    Locust CSV + 逐请求日志 → JSON
scripts/build_report.py        由证据文件重新生成 reports/checkin-load-report.md
tests/                  19 条 pytest 用例（真库、真并发）
evidence/               tests.txt、Locust CSV/HTML/逐请求日志、幂等检查、seed 摘要
```

## 快速开始

前置：Python 3.11+、PostgreSQL 16（本仓库在本机用 PG 16.9 验证）。

```bash
python -m venv .venv && . .venv/Scripts/activate    # Windows: .venv\Scripts\activate
pip install -r requirements.txt

export DATABASE_URL="postgresql+psycopg://checkin_app@127.0.0.1:5432/checkin"
python scripts/init_db.py          # 建表；末尾打印索引与 DDL
python scripts/seed_event.py       # 造数 + 生成扫码计划（会先清空这 7 张表）

python -m pytest                    # 19 条用例（末行 19 passed）
python -m uvicorn app.main:app --host 127.0.0.1 --port 8801

# 另开终端：跑压测（15 分钟窗口，真实耗时约 15 分钟）
python scripts/run_load.py scenario
python scripts/run_load.py burst    # 60 秒瞬时涌入，约 1 分钟
python scripts/verify_idempotency.py   # 幂等/取消票/互动记录，退出码非 0 即不通过
python scripts/export_scan_results.py  # 逐条 300 行结果 CSV
python scripts/build_report.py         # 重新生成报告
```

## 接口

`POST /api/v1/checkins`，租户从网关注入的请求头取（`X-Org-Id`、`X-Site-Id`）：

```json
{
  "event_id": "uuid",
  "ticket_code": "TIX-S001",
  "scan_id": "s-000-8f3a...",   // 每次物理扫码生成一次；网络重试复用同一个
  "device_id": "door-3"
}
```

| 场景 | 状态码 | 响应 |
| --- | --- | --- |
| 首次有效扫码 | 201 | `status=accepted`、`checkin_id`、`interaction_id` |
| 同一张票再次扫码（不同 `scan_id`） | 200 | `status=duplicate`、`duplicate=true`、原 `checkin_id` |
| 同一个 `scan_id` 重试（弱网重发） | 200 | `status=accepted`、`replayed=true`、原 `checkin_id` |
| 已取消 / 已退票 | 409 | `status=rejected`、`reason=TICKET_CANCELLED`/`TICKET_REFUNDED` |
| 票不存在 | 404 | `reason=TICKET_NOT_FOUND` |
| 票属于别的 org | 403 | `reason=ORG_MISMATCH` |

所有响应带 `X-Server-Time-Ms`（服务端处理耗时），便于与客户端耗时交叉核对。

## 幂等怎么保证

1. **数据库唯一约束是唯一裁判**：`checkin_record` 上有 `uq_checkin_event_ticket_live`（`event_id, ticket_id`，`WHERE deleted_at IS NULL`），
   两个并发请求不可能都插入成功；软删后同一张票可以重新签到（部分索引只覆盖 live 行）。
2. **竞态用 `INSERT ... ON CONFLICT DO NOTHING RETURNING id` 收口**：抢输的一方拿到 0 行，回读赢家的 `checkin_id` 返回 200 `duplicate`，
   不抛 500、不写第二条记录。
3. **副作用单独兜底**：`interaction_record` 上有 `uq_interaction_checkin_kind_live`（`checkin_id, kind`），
   因此重试不会写两条欢迎互动；`scan_id` 上另有唯一索引，弱网重发不会变成第二条签到。
4. **每次扫码留审计**：`scan_attempt` 记录 `accepted/duplicate/rejected` + 原因 + 服务端耗时，被拒绝的票也有据可查。

## 数据与配置来源

| 数据 / 配置 | 来源 | 获取方式 |
| --- | --- | --- |
| 活动、票、参会人 | `scripts/seed_event.py` 生成的虚构数据 | 固定随机种子 20261206；无人名/企业名可回溯到真实主体 |
| 扫码计划（300 条） | 同脚本生成 | `locust/plan-scenario.json`、`locust/plan-burst.json` |
| 数据库连接 | 客户环境注入 | `DATABASE_URL`（无默认值、无硬编码口令） |
| 连接池 / 目标 P95 / 慢请求阈值 | 环境变量 | `CHECKIN_DB_POOL_SIZE`(10)、`CHECKIN_DB_MAX_OVERFLOW`(20)、`CHECKIN_P95_TARGET_MS`(500)、`CHECKIN_SLOW_SCAN_MS`(300) |
| 压测目标地址 | 命令行 / 环境变量 | `--host`、`CHECKIN_HOST` |
| 租户 org/site | 网关鉴权后注入的请求头 | `X-Org-Id`、`X-Site-Id` |

## 验收逐条对照

| 验收原文 | 实现 | 用例 / 证据 | 断言 |
| --- | --- | --- | --- |
| 1. 重复扫码不产生重复签到记录（检查脚本输出） | 部分唯一索引 + `ON CONFLICT DO NOTHING`；重复扫码返回原 `checkin_id` | `tests/test_checkin_flow.py::test_duplicate_scan_returns_first_checkin_without_new_row`、`tests/test_concurrency.py::test_twelve_parallel_scans_of_one_ticket_create_one_checkin`、`scripts/verify_idempotency.py` 检查 A/C | 12 并发同票只 1 条签到 + 1 条互动；15 次重复扫码 `duplicate` 审计 15 条、签到仍 279 条 |
| 2. 已取消的票全部被拒绝 | `ticket.status='cancelled'` → 409 `TICKET_CANCELLED`，审计留痕 | `tests/test_checkin_flow.py::test_cancelled_ticket_is_rejected_and_audited`、`tests/test_concurrency.py::test_parallel_cancelled_scans_are_all_rejected`、检查 D | 6/6 拒绝；已取消票签到行 = 0；互动 = 0 |
| 3. 报告写明签到接口 P95 是否小于 500 毫秒 | Locust 900 秒真实窗口 + 逐请求日志 + `scan_attempt` 服务端耗时 | `reports/checkin-load-report.md`、`evidence/locust-scenario_stats.csv` | 报告给出 P50/P95/P99 与「是否 < 500 ms」结论 |
| （交付物要求）签到后互动记录写入正确 | 签到成功同事务写 `checkin_welcome`，`(checkin_id, kind)` 唯一 | `tests/test_checkin_flow.py::test_first_scan_accepted_creates_checkin_and_interaction`、检查 E | 签到 279 ↔ 互动 279，无孤儿、无缺失 |

## 本机限制与生产化建议

- 本单不要求 Docker / CI / 云账号，压测在**真实 PostgreSQL 16.9 + 真实 uvicorn 进程 + 真实 Locust**上完成；
  压测机、服务、数据库同机，数字偏乐观，报告中已注明。
- 生产部署按客户环境：uvicorn 多 worker（或 gunicorn+uvicorn worker）+ PgBouncer + 独立压测机；
  唯一的代码级要求是保留 `checkin_record` 的两个唯一索引，幂等不依赖进程内锁，因此多实例天然安全。
- 单实例吞吐上限未在本次场景触顶（峰值约 0.47 req/s）；`burst` profile 用 5 req/s 瞬时验证了余量。

## 对接点（依赖 S3-MINI 会员小程序 v1）

- 小程序扫码后调用 `POST /api/v1/checkins`，`scan_id` 由客户端在**生成二维码扫描结果时**创建一次并持久化，
  重试复用；否则弱网重发会被当成两次扫码（仍幂等：`duplicate`，但会多一条审计）。
- `event_id` 可由二维码内容携带；`ticket_code` 为票面码。返回 409/404 时前端展示对应文案，不要重试。
- 本单未实现小程序端与网关鉴权；`X-Org-Id`/`X-Site-Id` 在生产由网关从登录态注入。

## 已知边界

- 不含：小程序端页面、票务售卖/退票流程、签到报表 UI、多活动并行压测。
- 软删除语义：签到记录软删后允许重新签到（部分唯一索引只覆盖 live 行），这是有意的运维兜底。
- 未做分库分表；单活动 300 人规模不需要，若单场过万需按 `event_id` 分区后再压测。
