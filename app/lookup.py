"""旧离港日报反查台账提交的纯领域逻辑（不依赖 FastAPI / SQLite）。

业务口径
--------
1. 档案员手上只有旧日报的三项：日报日期、复核时刻、逐班状态。
2. 对每个**已提交**台账（commit），只用其中该日的登记与修订重放一次：
   - 已登记但截至复核时刻尚无入仓记录的航班记为**缺报**（MISSING）；
   - 某航班的有效状态取截至复核时刻已入仓（ingested_at <= review_at）
     记录中的最高修订号；晚于复核时刻入仓的修订对本次查验不可见；
   - 补录的修订从其实际所在提交起才纳入（commit_id 之前的快照看不到它）。
3. 候选提交必须同时满足：应报名单与旧档**完全一致**（逐个航班、无多无少）、
   逐班状态（含缺报）也完全相同。
4. 返回所有匹配的**连续提交号区间**，并注明区间两端与本次查验的提交号上界
   （= 查验开始时已提交的最大 commit id）。区间可跨过其他日期的提交：
   那些提交不改变该日台账，状态保持不变，区间自然跨越。
5. 只按提交增量推进一次状态，不逐版重建整张日报。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from .domain import STATUS_ALIASES, STATUS_VALUES

# 缺报：已登记但复核时没有任何入仓状态
MISSING = "MISSING"

LookupStatus = Literal["ON_TIME", "DELAYED", "CANCELLED", "MISSING"]

LOOKUP_STATUS_ALIASES: dict[str, str] = {
    **STATUS_ALIASES,
    "缺报": MISSING,
    MISSING: MISSING,
}
LOOKUP_STATUS_LABELS: dict[str, str] = {
    "ON_TIME": "准点",
    "DELAYED": "延误",
    "CANCELLED": "取消",
    MISSING: "缺报",
}


def normalize_lookup_status(value: str) -> LookupStatus:
    """把中文/英文状态（含缺报）统一成英文枚举。"""
    v = value.strip()
    if v in LOOKUP_STATUS_ALIASES:
        return LOOKUP_STATUS_ALIASES[v]  # type: ignore[return-value]
    if v in STATUS_VALUES:
        return v  # type: ignore[return-value]
    allowed = "ON_TIME/DELAYED/CANCELLED/MISSING 或 准点/延误/取消/缺报"
    raise ValueError(f"非法状态 {value!r}，应为 {allowed}")


@dataclass(frozen=True)
class LookupEvent:
    """一次与该日台账有关的提交事件。

    kind="register" 表示应报航班登记（幂等，重复登记不会重复入名单）；
    kind="revision" 表示一条状态修订入台账。
    """

    commit_id: int
    kind: Literal["register", "revision"]
    flight_no: str
    revision: int | None = None
    ingested_at: datetime | None = None
    status: str | None = None


@dataclass(frozen=True)
class MatchedRange:
    """一段连续的、与旧档完全匹配的提交号区间（含两端）。"""

    first_commit_id: int
    last_commit_id: int


@dataclass
class LookupResult:
    review_at: datetime
    upper_commit_id: int | None
    matched_ranges: list[MatchedRange] = field(default_factory=list)


def _build_segments(
    flags: list[tuple[int, bool]], upper_commit_id: int
) -> list[tuple[int, int, bool]]:
    """把各事件提交上的匹配标志展开成覆盖 1..upper_commit_id 的连续段。

    两个相邻事件提交之间（含其他日期的提交）保持前一事件提交上的状态；
    首个事件提交之前没有任何该日数据，不可能与非空旧档匹配。
    相邻且标志相同的段（含事件提交与跨日期空档）合并为一段。
    """
    raw: list[tuple[int, int, bool]] = []
    prev_commit = 0
    prev_flag = False
    for commit_id, flag in flags:
        if commit_id > prev_commit + 1:
            raw.append((prev_commit + 1, commit_id - 1, prev_flag))
        raw.append((commit_id, commit_id, flag))
        prev_commit, prev_flag = commit_id, flag
    if prev_commit < upper_commit_id:
        raw.append((prev_commit + 1, upper_commit_id, prev_flag))

    segments: list[tuple[int, int, bool]] = []
    for lo, hi, flag in raw:
        if segments and segments[-1][2] == flag and segments[-1][1] + 1 == lo:
            segments[-1] = (segments[-1][0], hi, flag)
        else:
            segments.append((lo, hi, flag))
    return segments


def lookup_ledger(
    expected: dict[str, str],
    events: list[LookupEvent],
    review_at: datetime,
    upper_commit_id: int | None,
) -> LookupResult:
    """反查可能用过哪些台账提交。

    expected: 旧日报逐班状态 {航班号: 状态}，键集合即应报名单（须非空）。
    events:   该日全部登记/修订事件，可乱序，内部按提交号排序。
    upper_commit_id: 查验开始时已提交的最大提交号；无任何提交时为 None。
    """
    if review_at.tzinfo is None:
        raise ValueError("review_at 必须带时区")
    if not expected:
        raise ValueError("旧日报至少包含一个航班的逐班状态")

    if upper_commit_id is None:
        return LookupResult(review_at=review_at, upper_commit_id=None,
                            matched_ranges=[])

    ordered = sorted(
        events,
        key=lambda e: (e.commit_id, 0 if e.kind == "register" else 1),
    )

    # 增量状态：当前应报名单与各班有效状态。
    roster_set: set[str] = set()
    # 各班当前有效（截至复核时刻已入仓）的最高修订号与状态
    effective_rev: dict[str, int] = {}
    effective_status: dict[str, str] = {}

    flags: list[tuple[int, bool]] = []
    idx = 0
    while idx < len(ordered):
        commit_id = ordered[idx].commit_id
        if commit_id > upper_commit_id:
            break  # 查验开始之后才提交的台账不纳入

        # 同一提交可能含多个事件，全部应用后在提交末统一评估一次
        while idx < len(ordered) and ordered[idx].commit_id == commit_id:
            ev = ordered[idx]
            if ev.kind == "register":
                # 登记幂等由 DB 唯一约束保证，这里同样去重
                roster_set.add(ev.flight_no)
                # 新登记航班尚无入仓记录 -> 缺报，不进入 effective_status
            else:
                assert ev.ingested_at is not None and ev.status is not None
                # 截至复核时刻已入仓才可见；同航班取最高修订号
                if ev.ingested_at <= review_at and (
                    ev.flight_no not in effective_rev
                    or ev.revision > effective_rev[ev.flight_no]
                ):
                    effective_rev[ev.flight_no] = ev.revision  # type: ignore[assignment]
                    effective_status[ev.flight_no] = ev.status
            idx += 1

        matched = roster_set == set(expected)
        if matched:
            for flight_no, want in expected.items():
                if effective_status.get(flight_no, MISSING) != want:
                    matched = False
                    break
        flags.append((commit_id, matched))

    segments = _build_segments(flags, upper_commit_id)
    matched_ranges = [
        MatchedRange(first_commit_id=lo, last_commit_id=hi)
        for lo, hi, flag in segments
        if flag
    ]
    return LookupResult(
        review_at=review_at,
        upper_commit_id=upper_commit_id,
        matched_ranges=matched_ranges,
    )
