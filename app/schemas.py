"""请求/响应模型。时间一律要求带时区（前端请传 UTC ISO-8601）。"""
from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field, field_validator, model_validator

from .domain import normalize_status
from .lookup import normalize_lookup_status

StatusLiteral = Literal["ON_TIME", "DELAYED", "CANCELLED", "准点", "延误", "取消"]


class FlightIngestRequest(BaseModel):
    report_date: date = Field(..., description="报表日期（应报日）")
    flight_nos: list[str] = Field(..., min_length=1)

    @field_validator("flight_nos")
    @classmethod
    def _strip_and_dedupe(cls, values: list[str]) -> list[str]:
        cleaned = [v.strip() for v in values if v.strip()]
        if not cleaned:
            raise ValueError("flight_nos 不能为空")
        # 去重但保序
        return list(dict.fromkeys(cleaned))


class RevisionItem(BaseModel):
    flight_no: str = Field(..., min_length=1)
    revision: int = Field(..., ge=1, description="修订号，越大越新")
    ingested_at: AwareDatetime = Field(..., description="入仓 UTC 时刻，带时区")
    status: StatusLiteral

    @field_validator("status")
    @classmethod
    def _normalize_status(cls, v: str) -> str:
        return normalize_status(v)

    @field_validator("flight_no")
    @classmethod
    def _strip_flight(cls, v: str) -> str:
        return v.strip()


class RevisionIngestRequest(BaseModel):
    report_date: date
    revisions: list[RevisionItem] = Field(..., min_length=1)


class TrialRequest(BaseModel):
    report_date: date
    trial_start: AwareDatetime = Field(..., description="试算起点，带时区")
    review_at: AwareDatetime = Field(..., description="复核时刻，带时区")
    ledger_commit_id: int | None = Field(
        None, description="所用台账快照（提交号）；缺省取最新已提交台账"
    )

    @model_validator(mode="after")
    def _check_order(self) -> "TrialRequest":
        if self.trial_start > self.review_at:
            raise ValueError("trial_start 不能晚于 review_at")
        return self


class TransitionOut(BaseModel):
    at: datetime
    revision: int
    from_status: Literal["ON_TIME", "DELAYED", "CANCELLED"] | None
    to_status: Literal["ON_TIME", "DELAYED", "CANCELLED"]


class FlightTrialOut(BaseModel):
    flight_no: str
    missing: bool
    final_status: Literal["ON_TIME", "DELAYED", "CANCELLED"] | None
    stable_from: datetime | None
    transitions: list[TransitionOut]


class TrialOut(BaseModel):
    id: int
    report_date: str
    trial_start: datetime
    review_at: datetime
    ledger_commit_id: int
    close_at: datetime | None
    missing_flights: list[str]
    changed_at_close: list[str]
    flights: list[FlightTrialOut]
    created_at: datetime


class CommitOut(BaseModel):
    id: int
    committed_at: datetime


class LookupFlightStatus(BaseModel):
    """旧离港日报里某个应报航班的逐班状态（缺报用 MISSING/缺报）。"""

    flight_no: str = Field(..., min_length=1)
    status: Literal[
        "ON_TIME", "DELAYED", "CANCELLED", "MISSING",
        "准点", "延误", "取消", "缺报",
    ]

    @field_validator("status")
    @classmethod
    def _normalize_status(cls, v: str) -> str:
        return normalize_lookup_status(v)

    @field_validator("flight_no")
    @classmethod
    def _strip_flight(cls, v: str) -> str:
        return v.strip()


class LedgerLookupRequest(BaseModel):
    """旧日报反查：日报日期 + 复核时刻 + 逐班状态（键集合即应报名单）。"""

    report_date: date
    review_at: AwareDatetime = Field(..., description="旧日报复核时刻，带时区")
    flight_statuses: list[LookupFlightStatus] = Field(..., min_length=1)

    @field_validator("flight_statuses")
    @classmethod
    def _dedupe_flights(cls, values: list[LookupFlightStatus]) -> list[LookupFlightStatus]:
        seen: set[str] = set()
        for item in values:
            if item.flight_no in seen:
                raise ValueError(f"航班 {item.flight_no} 的逐班状态重复")
            seen.add(item.flight_no)
        return values


class MatchedRangeOut(BaseModel):
    first_commit_id: int
    last_commit_id: int


class LedgerLookupOut(BaseModel):
    report_date: str
    review_at: datetime
    upper_commit_id: int | None = Field(
        ..., description="本次查验的提交号上界：查验开始时已提交的最大提交号"
    )
    matched_ranges: list[MatchedRangeOut]


class SimpleAck(BaseModel):
    commit_id: int
    report_date: str
    accepted: list[str] = []
    ignored_duplicates: list[str] = []
