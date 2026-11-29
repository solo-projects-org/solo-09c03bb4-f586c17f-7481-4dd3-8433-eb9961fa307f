"""反查 API 集成测试：匹配中断后恢复、跨日期提交、缺报、查验期间补录隔离、校验。"""
from __future__ import annotations

DAY = "2026-11-29"
OTHER_DAY = "2026-11-30"


def _register(client, flights, day=DAY):
    return client.post(
        "/api/flights",
        json={"report_date": day, "flight_nos": list(flights)},
    )


def _add(client, flight, rev, hhmm, status, day=DAY):
    return client.post(
        "/api/revisions",
        json={
            "report_date": day,
            "revisions": [
                {
                    "flight_no": flight,
                    "revision": rev,
                    "ingested_at": f"{day}T{hhmm}:00Z",
                    "status": status,
                }
            ],
        },
    )


def _lookup(client, statuses, review="12:00", day=DAY):
    return client.post(
        "/api/ledger-lookups",
        json={
            "report_date": day,
            "review_at": f"{day}T{review}:00Z",
            "flight_statuses": [
                {"flight_no": f, "status": s} for f, s in statuses
            ],
        },
    )


def test_lookup_match_interrupts_then_recovers_across_other_day_commit(client) -> None:
    c1 = _register(client, ["CA1", "CA2"]).json()["commit_id"]
    c2 = _add(client, "CA1", 1, "09:00", "准点").json()["commit_id"]
    # 另一日期的提交：不改变该日台账，匹配区间应跨过它
    c_other = _register(client, ["ZZ9"], day=OTHER_DAY).json()["commit_id"]
    c4 = _add(client, "CA2", 1, "10:00", "延误").json()["commit_id"]
    c5 = _add(client, "CA1", 2, "11:00", "延误").json()["commit_id"]
    c6 = _add(client, "CA1", 3, "11:30", "准点").json()["commit_id"]
    assert c_other == c4 - 1  # 提交号连续，跨日期提交夹在中间

    resp = _lookup(client, [("CA1", "准点"), ("CA2", "延误")])
    assert resp.status_code == 200, resp.text
    body = resp.json()

    # 提交 c4 首次全员对齐；c5 中断；c6 恢复并一直匹配到上界
    assert body["upper_commit_id"] == c6
    assert body["matched_ranges"] == [
        {"first_commit_id": c4, "last_commit_id": c4},
        {"first_commit_id": c6, "last_commit_id": c6},
    ]

    # 登记后、CA2 入仓前：旧档若记 CA2 缺报，则 c2..c_other 匹配（跨过其他日期提交）
    resp_missing = _lookup(client, [("CA1", "准点"), ("CA2", "缺报")])
    ranges_missing = resp_missing.json()["matched_ranges"]
    assert {"first_commit_id": c2, "last_commit_id": c_other} in ranges_missing
    assert all(r["last_commit_id"] < c4 for r in ranges_missing)


def test_lookup_no_match_returns_empty_list(client) -> None:
    _register(client, ["CA1"])
    _add(client, "CA1", 1, "09:00", "准点")

    resp = _lookup(client, [("CA1", "取消")])
    assert resp.status_code == 200
    body = resp.json()
    assert body["matched_ranges"] == []
    assert body["upper_commit_id"] is not None

    # 名单不一致（旧档多一个航班）也不匹配
    resp_roster = _lookup(client, [("CA1", "准点"), ("CA2", "缺报")])
    assert resp_roster.json()["matched_ranges"] == []


def test_lookup_roster_extra_registration_breaks_match(client) -> None:
    _register(client, ["CA1"])
    _add(client, "CA1", 1, "09:00", "准点")
    c3 = _register(client, ["CA2"]).json()["commit_id"]  # 补登 CA2（缺报）

    body = _lookup(client, [("CA1", "准点")]).json()
    # 补登之后名单不再一致：所有匹配区间都早于 c3
    assert body["matched_ranges"]
    assert all(r["last_commit_id"] < c3 for r in body["matched_ranges"])

    body2 = _lookup(client, [("CA1", "准点"), ("CA2", "缺报")]).json()
    assert any(r["first_commit_id"] == c3 for r in body2["matched_ranges"])


def test_lookup_revisions_after_review_are_invisible(client) -> None:
    _register(client, ["CA1"])
    _add(client, "CA1", 1, "09:00", "准点")
    _add(client, "CA1", 2, "13:00", "延误")  # 晚于 12:00 复核，不可见

    body = _lookup(client, [("CA1", "准点")], review="12:00").json()
    # 修订入了台账但对本次查验不可见 -> 自首次匹配起一直匹配到上界
    assert len(body["matched_ranges"]) == 1
    assert body["matched_ranges"][0]["last_commit_id"] == body["upper_commit_id"]

    # 复核时刻后移到 14:00 后，同一台账的反查结果应反映延误
    body2 = _lookup(client, [("CA1", "延误")], review="14:00").json()
    assert body2["upper_commit_id"] == body["upper_commit_id"]
    assert body2["matched_ranges"]


def test_lookup_upper_bound_freezes_during_inspection(client) -> None:
    _register(client, ["CA1"])
    c2 = _add(client, "CA1", 1, "09:00", "准点").json()["commit_id"]

    first = _lookup(client, [("CA1", "准点")]).json()
    assert first["upper_commit_id"] == c2

    # 查验期间继续补录（反查本身只读、不产生提交）
    c3 = _add(client, "CA1", 2, "10:00", "延误").json()["commit_id"]

    # 用上界固定为 c2 的旧条件重查：补录的提交不在范围内，结果仍是准点
    again = _lookup(client, [("CA1", "准点")]).json()
    assert again["upper_commit_id"] == c3
    old_ranges = [r for r in again["matched_ranges"] if r["last_commit_id"] <= c2]
    assert any(r["first_commit_id"] == c2 and r["last_commit_id"] == c2
               for r in old_ranges)
    # 新提交起状态为延误
    delayed = _lookup(client, [("CA1", "延误")]).json()
    assert delayed["matched_ranges"][0]["first_commit_id"] == c3


def test_lookup_does_not_create_commits(client) -> None:
    _register(client, ["CA1"])
    before = client.get("/api/commits").json()
    _lookup(client, [("CA1", "缺报")])
    _lookup(client, [("CA1", "缺报")])
    after = client.get("/api/commits").json()
    assert before == after


def test_lookup_validation_errors(client) -> None:
    # 无时区复核时刻 -> 422
    bad_tz = client.post(
        "/api/ledger-lookups",
        json={
            "report_date": DAY,
            "review_at": f"{DAY}T12:00:00",
            "flight_statuses": [{"flight_no": "CA1", "status": "准点"}],
        },
    )
    assert bad_tz.status_code == 422

    # 非法状态 -> 422
    bad_status = client.post(
        "/api/ledger-lookups",
        json={
            "report_date": DAY,
            "review_at": f"{DAY}T12:00:00Z",
            "flight_statuses": [{"flight_no": "CA1", "status": "备降"}],
        },
    )
    assert bad_status.status_code == 422

    # 空逐班状态 / 重复航班 -> 422
    empty = client.post(
        "/api/ledger-lookups",
        json={
            "report_date": DAY,
            "review_at": f"{DAY}T12:00:00Z",
            "flight_statuses": [],
        },
    )
    assert empty.status_code == 422
    dup = client.post(
        "/api/ledger-lookups",
        json={
            "report_date": DAY,
            "review_at": f"{DAY}T12:00:00Z",
            "flight_statuses": [
                {"flight_no": "CA1", "status": "准点"},
                {"flight_no": "CA1", "status": "延误"},
            ],
        },
    )
    assert dup.status_code == 422


def test_lookup_english_and_chinese_status_equivalent(client) -> None:
    _register(client, ["CA1", "CA2"])
    _add(client, "CA1", 1, "09:00", "准点")
    _add(client, "CA2", 1, "10:00", "取消")

    zh = _lookup(client, [("CA1", "准点"), ("CA2", "取消")]).json()
    en = _lookup(client, [("CA1", "ON_TIME"), ("CA2", "CANCELLED")]).json()
    assert zh["matched_ranges"] == en["matched_ranges"]
    assert zh["matched_ranges"] != []


def test_lookup_on_empty_ledger_returns_null_upper_bound_and_empty_list(client) -> None:
    resp = _lookup(client, [("CA1", "缺报")])
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["upper_commit_id"] is None
    assert body["matched_ranges"] == []
    # 空库反查同样不产生提交
    assert client.get("/api/commits").json() == []
