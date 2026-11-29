#!/usr/bin/env python
"""对运行中的服务跑旧日报反查演示断言（仅用标准库）。

用法：python -I scripts/verify_lookup_demo.py [base_url]
会自行构造一整套台账（独立日报日期，避免与其他演示数据互相干扰），
重点演示：匹配 -> 跨日期提交 -> 中断 -> 恢复，以及查验期间补录不改变历史结论。
"""
from __future__ import annotations

import json
import sys
import urllib.request

DAY = "2026-12-02"
OTHER_DAY = "2026-12-03"


def call(method: str, url: str, payload: dict | None = None) -> dict:
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method=method,
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode())


def ts(hhmm: str, day: str = DAY) -> str:
    return f"{day}T{hhmm}:00Z"


def lookup(base: str, statuses: list[tuple[str, str]], review: str = "12:00") -> dict:
    return call("POST", f"{base}/api/ledger-lookups", {
        "report_date": DAY,
        "review_at": ts(review),
        "flight_statuses": [
            {"flight_no": f, "status": s} for f, s in statuses
        ],
    })


def main(base: str) -> int:
    old_report = [("CA2001", "准点"), ("CA2002", "延误")]

    def post_flights(day: str, flights: list[str]) -> int:
        return call("POST", f"{base}/api/flights",
                    {"report_date": day, "flight_nos": flights})["commit_id"]

    def post_rev(flight: str, rev: int, hhmm: str, status: str) -> int:
        return call("POST", f"{base}/api/revisions", {
            "report_date": DAY,
            "revisions": [{
                "flight_no": flight, "revision": rev,
                "ingested_at": ts(hhmm), "status": status,
            }],
        })["commit_id"]

    # A/B：登记 + CA2001 准点，CA2002 仍缺报
    c_a = post_flights(DAY, ["CA2001", "CA2002"])
    c_b = post_rev("CA2001", 1, "09:00", "准点")

    # 缺报口径：旧档若记 CA2002=缺报，B 起匹配，区间向右延伸
    miss = lookup(base, [("CA2001", "准点"), ("CA2002", "缺报")])
    assert any(r["first_commit_id"] == c_b for r in miss["matched_ranges"]), miss
    assert miss["upper_commit_id"] == c_b
    print(f"[OK] 缺报口径：提交 {c_b} 起匹配（CA2002 已登记但无入仓状态）")

    # C：其他日期的提交，夹在中间
    c_other = post_flights(OTHER_DAY, ["ZZ9000"])
    assert c_other == c_b + 1

    # D：CA2002 延误，首次与正式旧档对齐
    c_d = post_rev("CA2002", 1, "10:00", "延误")
    body_d = lookup(base, old_report)
    assert body_d["matched_ranges"] == [
        {"first_commit_id": c_d, "last_commit_id": c_d}
    ], body_d
    print(f"[OK] 首次匹配：区间 [{c_d}, {c_d}]（跨日期提交 {c_other} 在其之前，不影响本日台账）")

    # E：CA2001 改延误，匹配中断
    c_e = post_rev("CA2001", 2, "11:00", "延误")
    body_e = lookup(base, old_report)
    assert body_e["matched_ranges"] == [
        {"first_commit_id": c_d, "last_commit_id": c_d}
    ], body_e
    assert body_e["upper_commit_id"] == c_e
    print(f"[OK] 提交 {c_e} 状态变化后匹配中断，历史区间保持 [{c_d}, {c_d}]")

    # F：CA2001 恢复准点，匹配恢复（第二段从 F 延伸到上界）
    c_f = post_rev("CA2001", 3, "11:30", "准点")
    body_f = lookup(base, old_report)
    assert body_f["matched_ranges"] == [
        {"first_commit_id": c_d, "last_commit_id": c_d},
        {"first_commit_id": c_f, "last_commit_id": c_f},
    ], body_f
    assert body_f["upper_commit_id"] == c_f
    print(f"[OK] 提交 {c_f} 恢复匹配：两段区间 [{c_d},{c_d}] 与 [{c_f},{c_f}]")

    # G：查验期间继续补录，新提交成为新上界，但旧匹配区间端点不变
    c_g = post_rev("CA2001", 4, "11:40", "延误")
    body_g = lookup(base, old_report)
    assert body_g["upper_commit_id"] == c_g
    assert body_g["matched_ranges"] == [
        {"first_commit_id": c_d, "last_commit_id": c_d},
        {"first_commit_id": c_f, "last_commit_id": c_f},
    ], body_g
    print(f"[OK] 查验期间补录提交 {c_g}：上界推进到 {c_g}，历史区间不变（结果以查验开始时台账为准）")

    # H：无匹配 -> 空列表
    no_match = lookup(base, [("CA2001", "取消"), ("CA2002", "延误")])
    assert no_match["matched_ranges"] == [] and no_match["upper_commit_id"] == c_g
    print("[OK] 无任何提交与旧档一致时返回空列表")

    # I：晚于复核时刻入仓的修订不可见
    c_i = post_rev("CA2002", 2, "13:00", "取消")
    invisible = lookup(base, old_report, review="12:00")
    assert invisible["upper_commit_id"] == c_i
    # 12:00 复核看不到 13:00 的取消，F 段继续向右延伸（G 不匹配，故止于 F）
    assert invisible["matched_ranges"] == [
        {"first_commit_id": c_d, "last_commit_id": c_d},
        {"first_commit_id": c_f, "last_commit_id": c_f},
    ], invisible
    # 复核时刻后移到 14:00 后，同一台账反查能看到取消
    shifted = lookup(base, [("CA2001", "延误"), ("CA2002", "取消")], review="14:00")
    assert shifted["matched_ranges"], shifted
    assert shifted["matched_ranges"][-1]["last_commit_id"] == c_i
    print("[OK] 晚于复核时刻入仓的修订对该次查验不可见，复核时刻后移后才纳入")

    # J：反查只读，不产生提交
    commits_before = call("GET", f"{base}/api/commits")
    lookup(base, old_report)
    lookup(base, old_report)
    commits_after = call("GET", f"{base}/api/commits")
    assert commits_before == commits_after
    print("[OK] 反查为只读操作，不新增台账提交")

    print("全部断言通过。")
    return 0


if __name__ == "__main__":
    base_url = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"
    raise SystemExit(main(base_url.rstrip("/")))
