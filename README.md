# 离港日报提前关账试算服务

机场希望把离港日报的关账时间提前。统计员选取一天的历史报送记录做试算：录入**应报航班**
和各班的**状态修订**（修订号、原入仓 UTC 时刻、状态：准点 / 延误 / 取消），给定
**试算起点**与**复核时刻**，系统计算最早可以关账的时刻，并列出在关账时刻发生状态变更的航班。

此外，档案员可凭一份旧离港日报仅存的三项（**日报日期、复核时刻、逐班状态**）反查当时
可能用过哪些台账提交，见下文「旧离港日报反查台账提交」。

## 业务口径

1. 任一时刻只认当时**已入仓**（`ingested_at <= 该时刻`）记录中的**最高修订号**；
   同一时刻入仓的记录作为一个批次一起纳入，批次内同样取最高修订号。
2. 复核时刻的有效状态即**复核结果**；复核时仍没有任何入仓记录的航班为**缺报**。
3. 从关账时刻到复核时刻（含两端），每班有效状态必须始终与复核结果一致；
   关账时刻本身也必须已有有效数据（首次入仓之前属于无数据，不能关账）。
4. 取所有满足条件时刻中的**最早者**为关账时刻；关账时刻不早于试算起点。
5. `changed_at_close` 列出恰好在关账时刻发生有效状态变更的航班。
6. 复核时仍有缺报：`close_at` 返回 `null`，并在 `missing_flights` 列出航班。
7. **一次试算只用同一已提交台账**：每次录入生成一个提交（commit，即台账快照）。
   试算可显式指定 `ledger_commit_id`；回填期间继续录入不会改变旧快照的试算结果。

## 技术栈与目录

- FastAPI + SQLite（标准库 `sqlite3`，WAL 模式），无 ORM。
- 领域算法在 `app/domain.py`，是不依赖 Web/DB 的纯函数，便于单测。

```
app/
  domain.py     # 关账试算纯领域逻辑
  lookup.py     # 旧日报反查台账提交的纯领域逻辑（增量扫描，不逐版重建）
  database.py   # SQLite 建表与访问
  schemas.py    # Pydantic 请求/响应模型（时间强制带时区）
  main.py       # FastAPI 路由
tests/          # pytest：领域单测 + API 集成测试
scripts/
  demo.sh       # curl 全流程演示（含暂时对齐后又变动）
  verify_demo.py# 对运行中服务做断言复核（仅标准库）
  demo_lookup.sh        # 旧日报反查 curl 演示（匹配中断后恢复、跨日期提交）
  verify_lookup_demo.py # 反查演示断言复核（仅标准库）
Dockerfile
docker-compose.yml
```

## 启动

### Docker Compose（交付方式）

```bash
docker compose up --build -d
curl http://localhost:8000/health      # {"status":"ok"}
# 交互式文档：http://localhost:8000/docs
```

SQLite 数据持久化在 compose 卷 `airport-data`（容器内 `/data/airport.db`）。

### 本地虚拟环境（无 Docker 时）

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
APP_DB_PATH=./data/airport.db .venv/bin/python -m uvicorn app.main:app --port 8000
```

## API 一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/flights` | 登记某日应报航班（幂等），生成提交 |
| POST | `/api/revisions` | 录入一批状态修订（整批校验，失败回滚），生成提交 |
| GET  | `/api/flights?report_date=` | 查询应报航班 |
| GET  | `/api/commits`、`/api/commits/{id}` | 台账提交（快照）列表/详情 |
| POST | `/api/trials` | 创建试算；可带 `ledger_commit_id` 固定台账快照 |
| GET  | `/api/trials`、`/api/trials/{id}` | 历史试算查询 |
| POST | `/api/ledger-lookups` | 旧日报反查：按日期+复核时刻+逐班状态找匹配的提交号区间（只读，不产生提交） |

所有时间字段必须是带时区的 ISO-8601（推荐 UTC，后缀 `Z`），状态可用中文
（准点/延误/取消）或英文枚举（`ON_TIME`/`DELAYED`/`CANCELLED`）。

### 能试出“暂时对齐后又变动”的请求

CA1001 在 08:30 已与复核结果（准点）一致，09:00 又变延误，10:00 才恢复准点——
因此它不能在 08:30 关账，最早稳定时刻被推迟到 10:00：

```bash
curl -X POST http://localhost:8000/api/flights -H 'Content-Type: application/json' -d '{
  "report_date": "2026-11-28",
  "flight_nos": ["CA1001", "CA1002", "CA1003"]
}'

curl -X POST http://localhost:8000/api/revisions -H 'Content-Type: application/json' -d '{
  "report_date": "2026-11-28",
  "revisions": [
    {"flight_no": "CA1001", "revision": 1, "ingested_at": "2026-11-28T08:30:00Z", "status": "准点"},
    {"flight_no": "CA1001", "revision": 2, "ingested_at": "2026-11-28T09:00:00Z", "status": "延误"},
    {"flight_no": "CA1001", "revision": 3, "ingested_at": "2026-11-28T10:00:00Z", "status": "准点"},
    {"flight_no": "CA1002", "revision": 1, "ingested_at": "2026-11-28T09:30:00Z", "status": "取消"},
    {"flight_no": "CA1002", "revision": 2, "ingested_at": "2026-11-28T11:00:00Z", "status": "延误"}
  ]
}'

# CA1003 尚未报送 → close_at=null，missing_flights=["CA1003"]
curl -X POST http://localhost:8000/api/trials -H 'Content-Type: application/json' -d '{
  "report_date": "2026-11-28",
  "trial_start": "2026-11-28T08:00:00Z",
  "review_at":    "2026-11-28T12:00:00Z"
}'
```

完整序列（含缺报、回填、同刻入仓取最高修订号、旧快照复算）见 `scripts/demo.sh`，
可直接对运行中的服务执行：

```bash
scripts/demo.sh                       # 打印每步原始 JSON
.venv/bin/python -I scripts/verify_demo.py   # 对结果做断言复核
```

## 旧离港日报反查台账提交

一份旧离港日报只留得下来三项：**日报日期、复核时刻、逐班状态**。档案员用这三项
反查当时可能用过哪些台账提交。

### 口径

1. 只扫描该日的航班登记与状态修订（按提交号增量重放一次），不逐版重建整张日报，
   也不触碰其他日期的数据。
2. 已登记但截至复核时刻尚无入仓记录的航班记为**缺报**（`MISSING`/缺报）；
   每班有效状态取截至复核时刻已入仓（`ingested_at <= review_at`）的**最高修订号**，
   晚于复核时刻入仓的修订对本次查验不可见。
3. 补录的修订从其**实际所在提交**起才纳入——更早的快照里看不到它。
4. 候选提交必须同时满足：应报名单与旧档**完全一致**（无多无少）、逐班状态
   （含缺报）也完全相同。返回所有匹配的**连续提交号区间**（含两端），并给出
   本次查验的**提交号上界** `upper_commit_id`（查验开始时已提交的最大提交号）；
   没有匹配返回空列表。
5. 区间可**跨过其他日期的提交**：那些提交不改变该日台账，匹配状态原样延续。
6. 查验期间可继续补录：接口只读、不产生提交，在同一连接内取上界，
   结果以查验开始时的已提交台账为准。

### 请求与响应

```bash
curl -X POST http://localhost:8000/api/ledger-lookups \
  -H 'Content-Type: application/json' -d '{
    "report_date": "2026-11-29",
    "review_at": "2026-11-29T12:00:00Z",
    "flight_statuses": [
      {"flight_no": "CA2001", "status": "准点"},
      {"flight_no": "CA2002", "status": "延误"}
    ]
  }'
# {
#   "report_date": "2026-11-29",
#   "review_at": "2026-11-29T12:00:00Z",
#   "upper_commit_id": 6,
#   "matched_ranges": [
#     {"first_commit_id": 4, "last_commit_id": 4},
#     {"first_commit_id": 6, "last_commit_id": 6}
#   ]
# }
```

状态接受中文（准点/延误/取消/**缺报**）或英文枚举（`ON_TIME`/`DELAYED`/
`CANCELLED`/`MISSING`）；库中尚无任何提交时 `upper_commit_id` 为 `null`。

### 演示“匹配中断后恢复”的请求序列

`scripts/demo_lookup.sh` 打印每步原始 JSON，
`scripts/verify_lookup_demo.py` 对运行中的服务做断言复核（仅标准库）：

```bash
scripts/demo_lookup.sh
python -I scripts/verify_lookup_demo.py
```

序列要点（复核时刻 12:00，旧档 CA2001=准点、CA2002=延误）：
登记 → CA2001 准点（CA2002 缺报，不匹配）→ **另一日期的提交（区间跨过它）** →
CA2002 延误（首次匹配）→ CA2001 改延误（**中断**）→ CA2001 恢复准点（**恢复**，
出现两段区间）→ 查验期间补录（上界推进、历史区间不变）→ 无匹配返回空列表 →
晚于复核入仓的修订不可见。

## 自测

```bash
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pytest tests/ -q
```

覆盖要点：

- 暂时对齐后又变动 → 关账时刻正确后推，且 `changed_at_close` 只含关账时刻变更的航班；
- 同一时刻入仓按最高修订号生效，不产生多余状态跳变；
- 高修订号先入仓、低修订号后入仓时，高修订号始终有效；
- 缺报 → `close_at=null` 且列出缺报航班；
- 试算起点前钳制、晚于复核的入仓不可见、跨零点窗口；
- 回填期间用旧 `ledger_commit_id` 复算结果不变；
- 修订号冲突 409、未登记航班 404、无时区时间/非法状态 422；
- 航班登记幂等、提交与历史试算可查询；
- 旧日报反查：匹配中断后恢复、区间跨过其他日期提交、缺报口径、补录从实际提交起
  纳入、晚于复核入仓不可见、查验期间补录不改变历史区间、无匹配返回空列表、
  反查只读不产生提交。

## 已知限制 / 剩余工作

- 本开发环境未安装 Docker（且无 sudo 安装权限），Compose 文件已做 YAML 与配置静态校验，
  实际 `docker compose up` 需在有 Docker 的机器上执行；本地以 uvicorn 等价启动并完成了全流程自测。
- 当前为单实例 SQLite + WAL，写入靠 `busy_timeout` 串行化；如需多实例水平扩展，
  可将 `database.py` 替换为 Postgres 实现，领域层与 API 无需改动。
- 修订只做“同航班修订号唯一”校验，暂未校验修订号必须连续或入仓时刻单调。
- 反查接口当前为同步请求、不落库；如档案员需要保存反查历史，可参照 `trials` 表
  增加一张查询记录表。
