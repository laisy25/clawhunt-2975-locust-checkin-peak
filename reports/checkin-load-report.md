# 会员空间平台 · 活动签到高峰压测报告（S4-PERF-007 / 工单 2975）

- 生成时间：2026-12-06T11:08:59+08:00
- 被测服务：本仓库 `app.main:app`（FastAPI + SQLAlchemy 2 + PostgreSQL 16.9），单 uvicorn 进程
- 压测工具：Locust 2.48.0（headless，脚本 `locust/locustfile.py`）
- **结论：300 次扫码 / 15 分钟内，签到接口 P95 = 20.0 ms → P95 < 500 ms：达标**

## 1. 场景与数据

| 项目 | 取值 |
| --- | --- |
| 活动规模 | 300 人（虚构活动，虚构票与人名，无真实个人信息） |
| 到场窗口 | 900 秒（开场前 15 分钟），到达密度向开场递增（末段约为平均的 1.4 倍） |
| 扫码总量 | 300 次 |
| 首次有效扫码 | 279 次（279 张有效票） |
| 重复扫码 | 15 次（5.0%），均发生在该票首次签到之后 |
| 已取消票扫码 | 6 次（2.0%） |
| 票面总数 | 285 张/活动（279 有效 + 6 已取消） |

种子数据（`scripts/seed_event.py`，随机种子固定，可重放）：

```
event scenario: id=5b908a23-b71a-53fe-b04b-ef46e9c59ae5 tickets=285 scans=300 kinds={'valid': 279, 'cancelled': 6, 'duplicate': 15} window=900s -> locust\plan-scenario.json
event burst: id=14980fd7-d523-54f0-ac80-7799db45e081 tickets=285 scans=300 kinds={'valid': 279, 'cancelled': 6, 'duplicate': 15} window=60s -> locust\plan-burst.json
post-seed rows: checkin_record=0 scan_attempt=0
```

## 2. 签到接口 P95（验收 3）

Locust 主场景（`POST /api/v1/checkins`，客户端侧统计）：

| 指标 | 数值 |
| --- | --- |
| 请求数 | 300 |
| 非预期失败数（按预期状态码逐条校验；409 为预期拒绝，不计入） | 0 |
| 中位数 P50 | 10.0 ms |
| **P95** | **20.0 ms** |
| P99 | 100.0 ms |
| 最大 | 149.5 ms |
| 吞吐 | 0.33 req/s |

目标为 P95 < 500 ms，实测 20.0 ms（余量约 480 ms，约为阈值的 4.0%）。

按扫码结果拆分（客户端侧，毫秒）：

| 类别 | 次数 | 状态码 | P50 | P95 | P99 | 最大 |
| --- | --- | --- | --- | --- | --- | --- |
| 首次有效 | 279 | 201 | 10.0 | 19.9 | 99.9 | 149.5 |
| 重复扫码 | 15 | 200 | 13.2 | 16.6 | 16.6 | 16.6 |
| 已取消票 | 6 | 409 | 8.7 | 15.3 | 15.3 | 15.3 |

## 3. 幂等与无效票（验收 1、2）

### 会员开放日 · 开场前签到高峰（300 人）

| # | 检查 | 结果 | 明细 |
| --- | --- | --- | --- |
| A | 同一张票只有一条签到记录（无重复行） | PASS | 重复分组 = 0 |
| B | 首次扫码 = 签到记录数 | PASS | checkin_record = 279 / 计划首次扫码 = 279 |
| C | 重复扫码全部被识别为 duplicate 且未新增签到 | PASS | duplicate 审计行 = 15 / 计划重复扫码 = 15 |
| D | 已取消票全部被拒绝（409/TICKET_CANCELLED），无签到、无互动 | PASS | 拒绝审计行 = 6 / 计划已取消扫码 = 6；已取消票的签到行 = 0 |
| E | 互动记录一一对应：每个签到恰好一条，无孤儿 | PASS | 互动 = 279 / 签到 = 279；孤儿 = 0；缺互动 = 0 |
| F | 300 次扫码与计划逐条对齐（accepted 279 / duplicate 15 / rejected 6） | PASS | 审计行 = 300 / 计划 = 300；缺失 = 0；结果不符 = 0 |
| G | 票状态与签到时间同步（279 used，checked_in_at 非空） | PASS | used 票 = 279；缺时间的 used 票 = 0 |
| H | 每次扫码都记了服务端耗时（可用于 P95 复核） | PASS | 有 latency_ms 的审计行 = 300 / 300 |

### 行业沙龙 · 开场瞬时涌入（300 人）

| # | 检查 | 结果 | 明细 |
| --- | --- | --- | --- |
| A | 同一张票只有一条签到记录（无重复行） | PASS | 重复分组 = 0 |
| B | 首次扫码 = 签到记录数 | PASS | checkin_record = 279 / 计划首次扫码 = 279 |
| C | 重复扫码全部被识别为 duplicate 且未新增签到 | PASS | duplicate 审计行 = 15 / 计划重复扫码 = 15 |
| D | 已取消票全部被拒绝（409/TICKET_CANCELLED），无签到、无互动 | PASS | 拒绝审计行 = 6 / 计划已取消扫码 = 6；已取消票的签到行 = 0 |
| E | 互动记录一一对应：每个签到恰好一条，无孤儿 | PASS | 互动 = 279 / 签到 = 279；孤儿 = 0；缺互动 = 0 |
| F | 300 次扫码与计划逐条对齐（accepted 279 / duplicate 15 / rejected 6） | PASS | 审计行 = 300 / 计划 = 300；缺失 = 0；结果不符 = 0 |
| G | 票状态与签到时间同步（279 used，checked_in_at 非空） | PASS | used 票 = 279；缺时间的 used 票 = 0 |
| H | 每次扫码都记了服务端耗时（可用于 P95 复核） | PASS | 有 latency_ms 的审计行 = 300 / 300 |

总体：全部通过（证据 `evidence/idempotency.json`）。

### 5% 重复扫码与 2% 取消票逐条结果（主场景）

| 计划序号 | 票号 | 类别 | 预期结果 | 审计结果 | 服务端耗时(ms) |
| --- | --- | --- | --- | --- | --- |
| 6 | TIX-S284 | 已取消票 | rejected | rejected/TICKET_CANCELLED | 1 |
| 11 | TIX-S129 | 重复扫码 | duplicate | duplicate | 2 |
| 18 | TIX-S023 | 重复扫码 | duplicate | duplicate | 2 |
| 43 | TIX-S177 | 重复扫码 | duplicate | duplicate | 1 |
| 48 | TIX-S255 | 重复扫码 | duplicate | duplicate | 2 |
| 58 | TIX-S285 | 已取消票 | rejected | rejected/TICKET_CANCELLED | 9 |
| 77 | TIX-S170 | 重复扫码 | duplicate | duplicate | 1 |
| 99 | TIX-S241 | 重复扫码 | duplicate | duplicate | 2 |
| 115 | TIX-S006 | 重复扫码 | duplicate | duplicate | 2 |
| 141 | TIX-S185 | 重复扫码 | duplicate | duplicate | 1 |
| 154 | TIX-S010 | 重复扫码 | duplicate | duplicate | 3 |
| 168 | TIX-S148 | 重复扫码 | duplicate | duplicate | 2 |
| 169 | TIX-S145 | 重复扫码 | duplicate | duplicate | 2 |
| 171 | TIX-S282 | 已取消票 | rejected | rejected/TICKET_CANCELLED | 2 |
| 172 | TIX-S109 | 重复扫码 | duplicate | duplicate | 5 |
| 189 | TIX-S283 | 已取消票 | rejected | rejected/TICKET_CANCELLED | 1 |
| 225 | TIX-S128 | 重复扫码 | duplicate | duplicate | 1 |
| 264 | TIX-S253 | 重复扫码 | duplicate | duplicate | 3 |
| 269 | TIX-S023 | 重复扫码 | duplicate | duplicate | 2 |
| 275 | TIX-S281 | 已取消票 | rejected | rejected/TICKET_CANCELLED | 2 |
| 297 | TIX-S280 | 已取消票 | rejected | rejected/TICKET_CANCELLED | 1 |

全部 300 行见 `evidence/scan-results-scenario.csv`（含首次有效扫码与服务端耗时）。

## 4. 服务端视角耗时

`scan_attempt.latency_ms`（每次扫码决策在服务内的耗时，不含网络与序列化）：

| 结果 | 次数 | P50 | P95 | P99 | 最大 |
| --- | --- | --- | --- | --- | --- |
| accepted | 279 | 4.0 | 11.2 | 23.2 | 24.0 |
| duplicate | 15 | 2.0 | 3.6 | 4.7 | 5.0 |
| rejected | 6 | 1.5 | 7.2 | 8.7 | 9.0 |

## 5. 60 秒瞬时涌入（余量）

| 指标 | 数值 |
| --- | --- |
| 请求数 / 非预期失败数 | 300 / 0 |
| P50 / P95 / P99 | 10.0 / 15.0 / 25.0 ms |
| 最大 | 32.0 ms |
| 吞吐 | 5.01 req/s |

## 6. 复跑方式

```bash
# 1) 环境：真实 PostgreSQL 16，密码走环境变量
export DATABASE_URL="postgresql+psycopg://checkin_app@127.0.0.1:5432/checkin"
python scripts/init_db.py            # 建表 + 打印部分唯一索引
python scripts/seed_event.py         # 生成 285 票/活动 与 300 次扫码计划
python -m uvicorn app.main:app --port 8801 &
python -m pytest                     # 19 条用例，末行 19 passed
python scripts/run_load.py scenario  # 15 分钟主场景（900 秒窗口）
python scripts/run_load.py burst     # 60 秒瞬时涌入
python scripts/verify_idempotency.py # 幂等/取消票/互动记录逐条对齐
python scripts/export_scan_results.py # 逐条 300 行结果 CSV
python scripts/build_report.py       # 重新生成本报告
```

## 7. 结论与已知边界

- P95 结论见第 2 节；重复扫码未产生第二条签到记录，已取消票 6/6 被拒绝并留审计，互动记录与签到一一对应。
- 客户环境复测的通过判据：独立压测机上按本场景跑满 300 次/900 秒，要求 P95 < 500 ms、
  `checkin_record` 无同票重复行、6/6 取消票 409、互动与签到 1:1；任一项不满足即不通过。
- 压测机、被测服务与数据库同机（本机限制：无 Docker、无云账号、无独立压测机），因此数字偏乐观；
  真实部署建议在客户环境用独立压测机，uvicorn 多 worker + 连接池/PgBouncer 后复测，再以本报告为基线对比。
- 单实例吞吐上限受 uvicorn 单进程与本地 PG 限制；本次场景峰值仅约 0.47 req/s，远未触顶，
  第 5 节的 60 秒 300 次（约 5 req/s 瞬时）也未出现失败，说明余量充足。
- 报告中的客户端数字来自 Locust CSV 与逐请求日志，服务端数字来自 `scan_attempt`，两者可交叉核对。
- 本次 Locust 2.48.0 在 Python 3.14 下关闭 `--csv` 写入器时会打印 `I/O operation on closed file`，
  不影响已落盘的统计 CSV、HTML 与逐请求日志；15 分钟主场景的 locust 进程退出码为 1、60 秒 burst 为 0，
  因此 `run_load.py` 以「计划 300 次全部执行、0 失败、0 异常」作为通过判据（记录在 `evidence/locust-summary-*.json`），
  不以进程退出码判定。

