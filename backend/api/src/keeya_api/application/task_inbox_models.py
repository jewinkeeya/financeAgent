from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

TaskInboxActionState = Literal[
    "actionable",
    "readonly",
    "open_latest",
    "expired",
    "not_allowed",
]
TaskInboxRefType = Literal["notification", "job", "work_item"]
TaskInboxSurface = Literal["desktop", "teams"]
TaskInboxBlockerSurface = Literal["verifier", "checker", "storage", "parser"]
TaskInboxRecommendedAction = Literal["retry_after_fix", "mark_invalid", "contact_admin"]
TaskInboxOcrCandidateSource = Literal["normalized_value"]
TaskInboxOcrConfirmationStatus = Literal["candidate", "confirmed"]


class TaskInboxOcrCandidateFieldContract(BaseModel):
    """Task Detail 展示的 OCR 待确认字段。

    字段值来自 OCR 归一化层或确认层的持久化记录；当前任务只暴露 normalized
    candidate，不承诺这些值已经进入正式业务结果。`source` 让前端能明确标识
    “待确认候选值”，避免用户把 OCR 输出误解为 confirmed value。
    """

    model_config = ConfigDict(extra="forbid")

    key: str
    label: str
    value: str | int | float | bool | None
    source: TaskInboxOcrCandidateSource


class TaskInboxOcrCandidateContract(BaseModel):
    """OCR confirm_fields 任务详情的候选字段投影。"""

    model_config = ConfigDict(extra="forbid")

    source: TaskInboxOcrCandidateSource
    confirmation_status: TaskInboxOcrConfirmationStatus
    confirmed_fields_present: bool
    reason_codes: list[str]
    fields: list[TaskInboxOcrCandidateFieldContract]


class TaskInboxItemContract(BaseModel):
    """Task Inbox 对前端暴露的单条任务视图。

    该模型是 Inbox API 的局部契约，刻意不写入
    shared contract（共享契约文件），避免扩大跨包高风险改动；
    后端 OpenAPI 与前端 source contract（无官方全称，这里指“源代码层契约测试”）
    测试负责防漂移。
    `action_token` 虽然允许为 null，但字段必须始终存在，防止前端靠字段缺失推断权限。
    """

    model_config = ConfigDict(extra="forbid")

    item_id: str
    item_ref_type: TaskInboxRefType
    job_id: str
    job_type: str
    job_state: str
    job_version: int
    verification_status: str
    business_ref_type: str
    business_ref_id: str
    business_title: str | None = None
    business_context: str | None = None
    submitter_label: str | None = None
    submitted_at: datetime | None = None
    source_file_id: str | None
    blocker_surface: TaskInboxBlockerSurface | None
    recommended_action: TaskInboxRecommendedAction | None
    reason_code: str | None
    reason_message: str | None
    ocr_candidate: TaskInboxOcrCandidateContract | None = None
    work_item_id: str | None
    work_item_state: str | None
    latest_notification_id: str | None
    message_version: int | None
    requested_message_version: int | None
    is_latest_message: bool
    message_status: str
    required_actor_role: str | None
    required_actor_ref: str | None
    next_action: str | None
    action_round: str | None
    deeplink_url: str | None
    latest_deeplink_url: str | None
    deadline_at: datetime | None
    action_state: TaskInboxActionState
    action_token: str | None
    action_expires_at: datetime | None
    latest_job_id: str | None
    stale_reason: str | None
    display_summary: str = Field(min_length=1)
    latest_message: str | None


class TaskInboxListResponseContract(BaseModel):
    """Task Inbox 列表响应。

    `count` 是当前响应 items 的数量，不是全公司任务总数，
    `total` 是当前 viewer 在当前筛选下可见的列表总量；
    当调用方没有请求分页时，`page/page_size` 返回 null，避免旧调用方把
    “未分页全量列表”误解成固定大小的分页切片。
    """

    model_config = ConfigDict(extra="forbid")

    items: list[TaskInboxItemContract]
    count: int
    total: int
    page: int | None = None
    page_size: int | None = None
