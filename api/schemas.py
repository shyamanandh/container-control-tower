"""Request and response models. Requests refuse unknown fields; responses list exactly what may
leave the server (no secrets, no server paths)."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from core import iso6346

Status = Literal["processing", "needs_human", "pending", "approved", "edited", "rejected"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EmailRequest(Strict):
    email: str = Field(min_length=1)  # the upper limit comes from policy.yaml (api.max_email_chars)

    @field_validator("email")
    @classmethod
    def no_nul(cls, v: str) -> str:
        if "\x00" in v:
            raise ValueError("the email contains a NUL character")
        if not v.strip():
            raise ValueError("the email is empty")
        return v


class RiskAlertRequest(Strict):
    container_no: str

    @field_validator("container_no")
    @classmethod
    def valid_container(cls, v: str) -> str:
        v = v.strip().upper()
        if not re.fullmatch(r"[A-Z]{3}[UJZ]\d{7}", v) or not iso6346.is_valid(v):
            raise ValueError("not a valid container number (shape or check digit is wrong)")
        return v


class DecisionRequest(Strict):
    decision: Literal["approve", "edit", "reject"]
    reviewer_note: str | None = Field(default=None, max_length=1000)
    edited_text: str | None = Field(default=None, max_length=5000)


class Accepted(BaseModel):
    id: int
    status: Literal["processing"] = "processing"


class DecisionResult(BaseModel):
    id: int
    status: Status
    reviewer_note: str | None
    final_text: str | None


# ------------------------------------------------------------------ issues / risk / meta
class IssueOut(BaseModel):
    id: int
    rule_id: str
    severity: str
    container_no: str | None
    message: str
    source_file: str | None


class IssueCounts(BaseModel):
    total: int
    errors: int
    warnings: int  # counted from severity = 'warning' rows, never a constant
    by_rule: dict[str, int]


class IssuesResponse(BaseModel):
    data_as_of: datetime | None
    items: list[IssueOut]
    matching: int  # rows matching the filters (before limit/offset)
    counts: IssueCounts  # whole table, ignoring the filters
    limit: int
    offset: int


class ReasonOut(BaseModel):
    feature: str  # always one of the real model feature names
    value: str | float | int | None
    effect: float
    direction: str


class RiskItem(BaseModel):
    container_no: str
    customer: str | None
    vessel_id: str | None
    iso_type: str | None
    score: float
    band: str | None  # lower / about / higher than usual; None once free time has expired
    free_time_expired: bool | None
    free_time_ended_on: str | None
    note: str | None
    top_reasons: list[ReasonOut]
    model_version: str | None


class RiskResponse(BaseModel):
    data_as_of: datetime | None
    items: list[RiskItem]
    matching: int
    limit: int
    offset: int


class Meta(BaseModel):
    data_as_of: datetime | None
    files: int
    containers: int
    issues_total: int
    issues_errors: int
    issues_warnings: int
    risk_scores: int
    drafts_by_status: dict[str, int]
    model_version: str | None
    max_upload_bytes: int
    max_upload_files: int
    llm_configured: bool  # True/False only; the key itself is never exposed


# ------------------------------------------------------------------ approvals
class ApprovalItem(BaseModel):
    id: int
    trigger: str
    status: Status
    intent: str | None
    container_nos: list[str]
    route_reason: str | None
    route_reason_text: str | None
    confidence: float | None
    has_draft: bool
    email_preview: str | None
    created_at: datetime
    updated_at: datetime


class ApprovalsResponse(BaseModel):
    data_as_of: datetime | None
    items: list[ApprovalItem]
    matching: int
    limit: int
    offset: int


class HistoryItem(BaseModel):
    status: str
    at: datetime
    reviewer_note: str | None


class ApprovalDetail(ApprovalItem):
    email_text: str | None
    draft_text: str  # the ORIGINAL draft ("" = none was written)
    final_text: str | None
    reviewer_note: str | None
    as_of: datetime | None
    decided_at: datetime | None
    blocked_draft: bool  # True = a draft exists but a check blocked it: do not send it
    history: list[HistoryItem]
    review: dict  # reviewer-only material: tool results, facts, checks, risk score + reasons


# ------------------------------------------------------------------ upload
class FileResult(BaseModel):
    filename: str
    status: Literal["loaded", "replaced", "unchanged", "rejected", "conflict"]
    http_status: int
    reason: str | None = None
    message_type: str | None = None
    events: int | None = None
    containers: int | None = None
    received_at: datetime | None = None
    issues_by_rule: dict[str, int] = {}


class UploadResponse(BaseModel):
    ok: bool  # True if every file was accepted (loaded, replaced or unchanged)
    applied: int  # files that changed the database
    data_as_of_before: datetime | None
    data_as_of_after: datetime | None
    issues_total: int | None
    issues_by_rule: dict[str, int]
    risk_refreshed: bool
    results: list[FileResult]
