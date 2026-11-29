"""反查领域逻辑单测：匹配/中断/恢复、跨日期提交、缺报、复核时刻不可见、补录纳入点。"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.lookup import (
    LookupEvent,
    MISSING,
    lookup_ledger,
    normalize_lookup_status,
)

UTC = timezone.utc


def t(h: int, m: int = 0, day: int = 1) -> datetime:
    return datetime(2026, 11, day, h, m, tzinfo=UTC)


def reg(commit: int, flight: str) -> LookupEvent:
    return LookupEvent(commit_id=commit, kind="register", flight_no=flight)


def rev(commit: int, flight: str, n: int, at: datetime, status: str) -> LookupEvent:
    return LookupEvent(
        commit_id=commit, kind="revision", flight_no=flight,
        revision=n, ingested_at=at, status=status,
    )


def ranges(result) -> list[tuple[int, int]]:
    return [(r.first_commit_id, r.last_commit_id) for r in result.matched_ranges]


def test_match_interrupts_then_recovers_and_crosses_other_day_commits() -> None:
    # 提交 1：登记 CA1/CA2；提交 2：CA1 准点（CA2 缺报）；提交 3：其他日期提交（无事件）；
    # 提交 4：CA2 延误 -> 与旧档（CA1 准点、CA2 延误）对齐；提交 5：CA1 变延误 -> 中断；
    # 提交 6：CA1 恢复准点 -> 再次匹配。
    events = [
        reg(1, "CA1"), reg(1, "CA2"),
        rev(2, "CA1", 1, t(9), "ON_TIME"),
        rev(4, "CA2", 1, t(10), "DELAYED"),
        rev(5, "CA1", 2, t(11), "DELAYED"),
        rev(6, "CA1", 3, t(11, 30), "ON_TIME"),
    ]
    expected = {"CA1": "ON_TIME", "CA2": "DELAYED"}
    result = lookup_ledger(expected, events, t(12), upper_commit_id=7)

    # 提交 3 是其他日期提交，区间 [4,4] 不应受影响；上界 7 也无该日事件，状态沿用
    assert ranges(result) == [(4, 4), (6, 7)]
    assert result.upper_commit_id == 7


def test_missing_flight_is_explicit_status_and_roster_must_match_exactly() -> None:
    events = [
        reg(1, "CA1"), reg(1, "CA2"),
        rev(2, "CA1", 1, t(9), "ON_TIME"),
        # 提交 3 补登 CA3：名单变了，旧档（仅 CA1/CA2，CA2 缺报）从此不再匹配
        reg(3, "CA3"),
    ]
    expected = {"CA1": "ON_TIME", "CA2": MISSING}
    result = lookup_ledger(expected, events, t(12), upper_commit_id=3)
    assert ranges(result) == [(2, 2)]

    # 旧档若含 CA3 缺报，则提交 3 起匹配
    expected_with_ca3 = {"CA1": "ON_TIME", "CA2": MISSING, "CA3": MISSING}
    result3 = lookup_ledger(expected_with_ca3, events, t(12), upper_commit_id=3)
    assert ranges(result3) == [(3, 3)]


def test_ingestion_after_review_is_invisible_until_it_would_count() -> None:
    # rev2 入仓时刻晚于复核：对 12:00 的旧日报始终不可见，状态保持 rev1
    events = [
        reg(1, "CA1"),
        rev(2, "CA1", 1, t(9), "ON_TIME"),
        rev(3, "CA1", 2, t(13), "DELAYED"),
    ]
    result = lookup_ledger({"CA1": "ON_TIME"}, events, t(12), upper_commit_id=4)
    assert ranges(result) == [(2, 4)]


def test_backfill_revision_enters_only_from_its_own_commit() -> None:
    # 高修订号 rev3 在提交 4 才补录入台账：提交 2、3 的快照里没有它
    events = [
        reg(1, "CA1"),
        rev(2, "CA1", 1, t(9), "ON_TIME"),
        rev(4, "CA1", 3, t(10), "DELAYED"),
    ]
    # 旧档复核结果为延误：只有提交 4 起才可能匹配
    result = lookup_ledger({"CA1": "DELAYED"}, events, t(12), upper_commit_id=4)
    assert ranges(result) == [(4, 4)]
    # 旧档复核结果为准点：提交 2、3 匹配，提交 4 补录后中断
    result_ot = lookup_ledger({"CA1": "ON_TIME"}, events, t(12), upper_commit_id=4)
    assert ranges(result_ot) == [(2, 3)]


def test_highest_revision_wins_even_when_ingested_out_of_order() -> None:
    # rev2 先入仓、rev1 后入仓：有效状态始终由最高修订号 rev2 决定
    events = [
        reg(1, "CA1"),
        rev(2, "CA1", 2, t(9), "CANCELLED"),
        rev(3, "CA1", 1, t(10), "ON_TIME"),
    ]
    result = lookup_ledger({"CA1": "CANCELLED"}, events, t(12), upper_commit_id=3)
    assert ranges(result) == [(2, 3)]


def test_no_commit_returns_empty_and_null_upper_bound() -> None:
    result = lookup_ledger({"CA1": "ON_TIME"}, [], t(12), upper_commit_id=None)
    assert result.matched_ranges == []
    assert result.upper_commit_id is None


def test_never_matching_returns_empty_list() -> None:
    events = [
        reg(1, "CA1"),
        rev(2, "CA1", 1, t(9), "ON_TIME"),
    ]
    result = lookup_ledger({"CA1": "DELAYED"}, events, t(12), upper_commit_id=2)
    assert result.matched_ranges == []
    assert result.upper_commit_id == 2


def test_events_newer_than_upper_bound_are_ignored() -> None:
    # 查验期间继续补录：上界之后的事件不影响本次结果
    events = [
        reg(1, "CA1"),
        rev(2, "CA1", 1, t(9), "ON_TIME"),
        rev(5, "CA1", 2, t(10), "DELAYED"),  # 查验开始后才提交
    ]
    result = lookup_ledger({"CA1": "ON_TIME"}, events, t(12), upper_commit_id=3)
    assert ranges(result) == [(2, 3)]


def test_duplicate_registration_is_idempotent() -> None:
    events = [
        reg(1, "CA1"),
        reg(2, "CA1"),  # 重复登记，名单不变
    ]
    result = lookup_ledger({"CA1": MISSING}, events, t(12), upper_commit_id=2)
    assert ranges(result) == [(1, 2)]


def test_input_validation() -> None:
    with pytest.raises(ValueError):
        lookup_ledger({}, [], t(12), upper_commit_id=1)
    with pytest.raises(ValueError):
        lookup_ledger(
            {"CA1": "ON_TIME"}, [],
            datetime(2026, 11, 1, 12), upper_commit_id=1,  # 无时区
        )


def test_normalize_lookup_status_aliases() -> None:
    assert normalize_lookup_status("缺报") == MISSING
    assert normalize_lookup_status(" MISSING ") == MISSING
    assert normalize_lookup_status("延误") == "DELAYED"
    with pytest.raises(ValueError):
        normalize_lookup_status("备降")
