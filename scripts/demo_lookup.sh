#!/usr/bin/env bash
# 旧日报反查演示：匹配 -> 被其他日期提交跨过 -> 中断 -> 恢复 -> 查验期间补录。
#
# 场景（日报日期 2026-11-29，复核时刻 12:00Z）：
#   旧日报逐班状态：CA2001=准点，CA2002=延误
#   台账演进：
#     提交A 登记 CA2001/CA2002（CA2002 缺报，不匹配）
#     提交B CA2001 09:00 准点（CA2002 仍缺报，不匹配）
#     提交C 另一日期(2026-11-30)的登记——不改变本日台账
#     提交D CA2002 10:00 延误 ---------- 首次匹配 [D, D]
#     提交E CA2001 11:00 改延误 -------- 匹配中断
#     提交F CA2001 11:30 恢复准点 ------ 匹配恢复 [F, ...]
#     提交G 查验期间补录 CA2001 11:40 延误（新上界，旧匹配区间不受影响）
#
# 用法：
#   BASE_URL=http://localhost:8000 scripts/demo_lookup.sh
# 依赖：curl。断言复核见 scripts/verify_lookup_demo.py（仅标准库）。
set -euo pipefail

BASE_URL="${BASE_URL:-http://localhost:8000}"
DAY="${DAY:-2026-11-29}"
OTHER_DAY="${OTHER_DAY:-2026-11-30}"
TS="${DAY}T"

post() {  # post <path> <json>
  curl -sS -X POST "${BASE_URL}$1" \
    -H 'Content-Type: application/json' \
    -d "$2"
  echo
}

echo "== A. 登记 ${DAY} 应报航班 CA2001 / CA2002 =="
post /api/flights "{
  \"report_date\": \"${DAY}\",
  \"flight_nos\": [\"CA2001\", \"CA2002\"]
}"

echo "== B. CA2001 09:00 准点（CA2002 此时仍缺报） =="
post /api/revisions "{
  \"report_date\": \"${DAY}\",
  \"revisions\": [
    {\"flight_no\": \"CA2001\", \"revision\": 1,
     \"ingested_at\": \"${TS}09:00:00Z\", \"status\": \"准点\"}
  ]
}"

echo "== B2. 旧档若记 CA2002=缺报：此刻起应已匹配（区间含后续跨日期提交） =="
post /api/ledger-lookups "{
  \"report_date\": \"${DAY}\",
  \"review_at\": \"${TS}12:00:00Z\",
  \"flight_statuses\": [
    {\"flight_no\": \"CA2001\", \"status\": \"准点\"},
    {\"flight_no\": \"CA2002\", \"status\": \"缺报\"}
  ]
}"

echo "== C. 另一日期 ${OTHER_DAY} 的登记提交（本日台账不变，区间可跨过它） =="
post /api/flights "{
  \"report_date\": \"${OTHER_DAY}\",
  \"flight_nos\": [\"ZZ9000\"]
}"

echo "== D. CA2002 10:00 延误：与旧档（准点/延误）首次对齐 =="
post /api/revisions "{
  \"report_date\": \"${DAY}\",
  \"revisions\": [
    {\"flight_no\": \"CA2002\", \"revision\": 1,
     \"ingested_at\": \"${TS}10:00:00Z\", \"status\": \"延误\"}
  ]
}"

echo "== D2. 反查旧档（准点/延误）：应只有一段单点匹配区间 =="
post /api/ledger-lookups "{
  \"report_date\": \"${DAY}\",
  \"review_at\": \"${TS}12:00:00Z\",
  \"flight_statuses\": [
    {\"flight_no\": \"CA2001\", \"status\": \"准点\"},
    {\"flight_no\": \"CA2002\", \"status\": \"延误\"}
  ]
}"

echo "== E. CA2001 11:00 改延误：匹配中断 =="
post /api/revisions "{
  \"report_date\": \"${DAY}\",
  \"revisions\": [
    {\"flight_no\": \"CA2001\", \"revision\": 2,
     \"ingested_at\": \"${TS}11:00:00Z\", \"status\": \"延误\"}
  ]
}"

echo "== E2. 反查：匹配区间仍是 D 那一段，没有新增 =="
post /api/ledger-lookups "{
  \"report_date\": \"${DAY}\",
  \"review_at\": \"${TS}12:00:00Z\",
  \"flight_statuses\": [
    {\"flight_no\": \"CA2001\", \"status\": \"准点\"},
    {\"flight_no\": \"CA2002\", \"status\": \"延误\"}
  ]
}"

echo "== F. CA2001 11:30 恢复准点：匹配恢复 =="
post /api/revisions "{
  \"report_date\": \"${DAY}\",
  \"revisions\": [
    {\"flight_no\": \"CA2001\", \"revision\": 3,
     \"ingested_at\": \"${TS}11:30:00Z\", \"status\": \"准点\"}
  ]
}"

echo "== F2. 反查：应出现两段区间 [D,D] 与 [F,上界] =="
post /api/ledger-lookups "{
  \"report_date\": \"${DAY}\",
  \"review_at\": \"${TS}12:00:00Z\",
  \"flight_statuses\": [
    {\"flight_no\": \"CA2001\", \"status\": \"准点\"},
    {\"flight_no\": \"CA2002\", \"status\": \"延误\"}
  ]
}"

echo "== G. 查验期间继续补录：CA2001 11:40 又改延误（新提交成为新上界） =="
post /api/revisions "{
  \"report_date\": \"${DAY}\",
  \"revisions\": [
    {\"flight_no\": \"CA2001\", \"revision\": 4,
     \"ingested_at\": \"${TS}11:40:00Z\", \"status\": \"延误\"}
  ]
}"

echo "== G2. 再反查：旧档区间停在 F；新上界已推进到 G，补录不改变历史结论 =="
post /api/ledger-lookups "{
  \"report_date\": \"${DAY}\",
  \"review_at\": \"${TS}12:00:00Z\",
  \"flight_statuses\": [
    {\"flight_no\": \"CA2001\", \"status\": \"准点\"},
    {\"flight_no\": \"CA2002\", \"status\": \"延误\"}
  ]
}"

echo "== H. 无匹配示例：旧档记 CA2001=取消，任何提交都对不上 -> 空列表 =="
post /api/ledger-lookups "{
  \"report_date\": \"${DAY}\",
  \"review_at\": \"${TS}12:00:00Z\",
  \"flight_statuses\": [
    {\"flight_no\": \"CA2001\", \"status\": \"取消\"},
    {\"flight_no\": \"CA2002\", \"status\": \"延误\"}
  ]
}"

echo "== I. 晚于复核时刻入仓不可见：CA2002 rev2 13:00 取消，12:00 旧档仍认延误 =="
post /api/revisions "{
  \"report_date\": \"${DAY}\",
  \"revisions\": [
    {\"flight_no\": \"CA2002\", \"revision\": 2,
     \"ingested_at\": \"${TS}13:00:00Z\", \"status\": \"取消\"}
  ]
}"
post /api/ledger-lookups "{
  \"report_date\": \"${DAY}\",
  \"review_at\": \"${TS}12:00:00Z\",
  \"flight_statuses\": [
    {\"flight_no\": \"CA2001\", \"status\": \"准点\"},
    {\"flight_no\": \"CA2002\", \"status\": \"延误\"}
  ]
}"
