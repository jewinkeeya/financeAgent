from __future__ import annotations

from datetime import UTC, datetime

from keeya_domain import (
    BusinessState,
    RequestSource,
    RequiredActionType,
    SourceChannel,
)

# 本文件由 store facade 行为保持拆分而来，只移动既有实现边界。
# 拆分目标是降低单文件维护成本；不得在这里变更任务状态机、幂等 key、恢复或通知语义。
from .models import (
    _REQUEST_SOURCE_BY_SOURCE_CHANNEL,
    OCR_JOB_TYPE,
)


def _build_deeplink(job_id: str) -> str:
    return f"/tasks/{job_id}"


def _build_job_dedupe_key(source_file_id: str) -> str:
    return f"{OCR_JOB_TYPE}:{source_file_id}"


def _request_source_for_source_channel(source_channel: SourceChannel) -> RequestSource:
    return _REQUEST_SOURCE_BY_SOURCE_CHANNEL[source_channel]


def _required_actor_for_action(
    *,
    source_channel: SourceChannel,
    initiator_id: str,
    action_type: RequiredActionType,
) -> tuple[str, str | None]:
    # `mark_invalid` 的责任人规则和 `confirm_fields` 不同：
    # desktop 来源必须锁到当前 finance actor，避免同角色串单；
    # team_bot 来源当前没有细粒度财务派单器，因此只能先锁角色不锁个人，再由 finance desktop 接手。
    if action_type is RequiredActionType.MARK_INVALID:
        if source_channel is SourceChannel.TEAM_BOT:
            return "finance", None
        return "finance", initiator_id
    if action_type is RequiredActionType.CONFIRM_FIELDS:
        if source_channel is SourceChannel.TEAM_BOT:
            return "employee", initiator_id
        return "finance", initiator_id
    if source_channel is SourceChannel.TEAM_BOT:
        return "employee", initiator_id
    return "finance", initiator_id


def _invoice_confirmation_status(action_type: RequiredActionType | None) -> str:
    if action_type is None:
        return "confirmed"
    if action_type in {
        RequiredActionType.CONFIRM_FIELDS,
        RequiredActionType.MARK_INVALID,
    }:
        return "pending_review"
    return "pending_upload"


def _business_state_for_action(action_type: RequiredActionType) -> BusinessState:
    if action_type in {
        RequiredActionType.CONFIRM_FIELDS,
        RequiredActionType.MARK_INVALID,
    }:
        return BusinessState.PENDING_FINANCE_REVIEW
    return BusinessState.PENDING_SUPPLEMENTAL


def _format_reason_codes(reason_codes: tuple[str, ...]) -> str | None:
    if not reason_codes:
        return None
    return ",".join(reason_codes)


def _as_utc_datetime(value: datetime | str | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _coerce_optional_int(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return None
    return None


def _build_ocr_action_object_version(
    *,
    job_id: str,
    job_item_id: str,
    job_version: int,
    message_version: int,
) -> str:
    # object_version 是 Teams 员工动作卡片的乐观并发锚点。
    # 该字符串格式沿用原 store 实现，不能在拆分重构中调整，否则旧卡片、
    # late action 和 CAS 冲突判定都会失去兼容性。
    return f"ocr_action:{job_id}:{job_item_id}:{job_version}:{message_version}"


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _isoformat(value: datetime | str) -> str:
    parsed = _as_utc_datetime(value)
    if parsed is None:
        raise ValueError("cannot format missing datetime")
    return parsed.isoformat(timespec="seconds").replace("+00:00", "Z")
