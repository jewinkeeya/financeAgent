from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select, update
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.infra.database import get_engine
from keeya_api.infra.task_notification_store import insert_task_notification
from migrations.schema import (
    jobs,
    notifications,
    source_files,
    work_items,
)

logger = logging.getLogger(__name__)

_FINALIZER_DEDUPE_MARKER = "ingestion_task_message_finalizer"
_VERIFIER_UNAVAILABLE_FALLBACK_TEXT = "解析完成但复核服务不可用，未写入交易；请联系管理员或稍后重试"
_DISPATCH_FAILURE_REASON_CODES = frozenset(
    {
        "dispatch_failed",
        "terminal_job_reparse_forbidden",
    }
)
_SUPPLIER_NAME_REASON_CODES = frozenset(
    {
        "missing_supplier_name",
        "missing_core_fields:supplier_name",
    }
)


@dataclass(frozen=True, slots=True)
class FinalizeResult:
    written: bool
    skipped_reason: str | None
    message: str | None
    event_type: str | None
    notification_id: str | None = None


def finalize_ingestion_chat(
    *,
    job_id: str,
    job_type: str,
    source_file_id: str,
    terminal_state: str,
    checker_payload: Mapping[str, object],
    latest_message: str | None,
) -> FinalizeResult:
    """Write the terminal ingestion message into the durable task-message bridge.

    当前仓库没有后台 worker 可直接追加 CopilotKit SSE/chat thread 正文的
    持久化接口。按 task 40 merge-plan 的 Strategy A，本 finalizer 只复用既有
    `notifications` 与 `jobs.latest_message` 这条 Task Inbox 可读链路，作为 chat
    盲区的 durable bridge；不得在这里新建聊天表、改任务状态机或改全局 dedup。
    """

    try:
        return _finalize_ingestion_chat(
            job_id=job_id,
            job_type=job_type,
            source_file_id=source_file_id,
            terminal_state=terminal_state,
            checker_payload=checker_payload,
            latest_message=latest_message,
        )
    except Exception:
        logger.warning(
            "failed to finalize ingestion chat message",
            extra={
                "job_id": job_id,
                "job_type": job_type,
                "source_file_id": source_file_id,
                "terminal_state": terminal_state,
            },
            exc_info=True,
        )
        return FinalizeResult(
            written=False,
            skipped_reason="finalizer_error",
            message=None,
            event_type=None,
        )


def _finalize_ingestion_chat(
    *,
    job_id: str,
    job_type: str,
    source_file_id: str,
    terminal_state: str,
    checker_payload: Mapping[str, object],
    latest_message: str | None,
) -> FinalizeResult:
    engine = get_engine()
    with engine.begin() as connection:
        job_row = _load_job(connection, job_id=job_id)
        if job_row is None:
            return FinalizeResult(False, "job_not_found", None, None)
        job_source_file_id = str(job_row["business_ref_id"])
        # 普通 worker completion 必须严格匹配当前 job 的 source_file，
        # 防止跨文件误写；dispatch_failed 例外是“新上传文件命中旧终态 job”，
        # 此时消息应回写到旧 job 的 durable thread，因此读取 job 自身的 source_file。
        effective_source_file_id = (
            job_source_file_id if terminal_state == "dispatch_failed" else source_file_id
        )
        source_file_row = _load_source_file(
            connection,
            company_id=str(job_row["company_id"]),
            source_file_id=effective_source_file_id,
        )
        if source_file_row is None:
            return FinalizeResult(False, "source_file_not_found", None, None)
        if job_source_file_id != effective_source_file_id:
            return FinalizeResult(False, "source_file_mismatch", None, None)

        existing = _load_existing_finalizer_notification(connection, job_id=job_id)
        if existing is not None:
            return FinalizeResult(
                written=False,
                skipped_reason="already_finalized",
                message=str(existing["summary"]),
                event_type=str(existing["event_type"]),
                notification_id=str(existing["id"]),
            )

        open_work_item = _load_open_work_item(connection, job_id=job_id)
        message = _compose_terminal_message(
            file_name=_file_name(source_file_row, checker_payload),
            terminal_state=terminal_state,
            checker_payload=checker_payload,
            latest_message=latest_message,
            work_item_id=(str(open_work_item["id"]) if open_work_item is not None else None),
        )
        event_type = _event_type(
            terminal_state=terminal_state,
            checker_payload=checker_payload,
        )
        notification = insert_task_notification(
            connection,
            job_id=job_id,
            company_id=str(job_row["company_id"]),
            recipient_id=_recipient_id(job_row),
            channel=str(job_row["source_channel"]),
            event_type=event_type,
            job_type=job_type or str(job_row["job_type"]),
            task_state=str(job_row["task_state"]),
            object_type=str(job_row["business_ref_type"]),
            object_id=str(job_row["business_ref_id"]),
            summary=message,
            required_actor_role=_optional_str(job_row["required_actor_role"]),
            next_action=_next_action(checker_payload),
            deeplink_url=f"/tasks/{job_id}",
            deadline_at=None,
            dedupe_key=_dedupe_key(job_id),
            on_conflict="return_existing",
        )
        if notification is None:
            return FinalizeResult(False, "dedupe_conflict", message, event_type)

        # 这一步只把“正在解析中”替换为终态可读摘要，不改变 task_state、
        # verification_status、job_version 或任何恢复语义。若消息已由并发事务写入，
        # 上面的 finalizer-local dedupe 会让这里最多重复写同一段 latest_message。
        connection.execute(
            update(jobs)
            .where(jobs.c.id == job_id)
            .values(latest_message=notification.summary)
        )
        return FinalizeResult(
            written=True,
            skipped_reason=None,
            message=notification.summary,
            event_type=notification.event_type,
            notification_id=notification.notification_id,
        )


def _load_job(connection: Connection, *, job_id: str) -> RowMapping | None:
    return (
        connection.execute(select(jobs).where(jobs.c.id == job_id))
        .mappings()
        .one_or_none()
    )


def _load_source_file(
    connection: Connection,
    *,
    company_id: str,
    source_file_id: str,
) -> RowMapping | None:
    return (
        connection.execute(
            select(source_files).where(
                source_files.c.company_id == company_id,
                source_files.c.id == source_file_id,
            )
        )
        .mappings()
        .one_or_none()
    )


def _load_existing_finalizer_notification(
    connection: Connection,
    *,
    job_id: str,
) -> RowMapping | None:
    # 这里使用 finalizer 专属 marker 做每个 job 一条终态消息的幂等栅栏。
    # 它不会复用或改写普通 task notification 的 dedupe_key，因此不会改变 accepted、
    # completed、requires_user_action 等既有消息版本策略。
    return (
        connection.execute(
            select(notifications)
            .where(
                notifications.c.job_id == job_id,
                notifications.c.dedupe_key.like(f"{_dedupe_key(job_id)}%"),
            )
            .order_by(notifications.c.message_version.asc())
        )
        .mappings()
        .first()
    )


def _load_open_work_item(connection: Connection, *, job_id: str) -> RowMapping | None:
    return (
        connection.execute(
            select(work_items).where(
                work_items.c.job_id == job_id,
                work_items.c.closed_at.is_(None),
            )
        )
        .mappings()
        .one_or_none()
    )


def _compose_terminal_message(
    *,
    file_name: str,
    terminal_state: str,
    checker_payload: Mapping[str, object],
    latest_message: str | None,
    work_item_id: str | None,
) -> str:
    status = _status(checker_payload, terminal_state=terminal_state)
    primary_reason_code = _primary_reason_code(checker_payload) or status
    prefix = f"{status} / {primary_reason_code}"
    if primary_reason_code in {"SCANNED_PDF_DETECTED", "SCANNED_PDF_UNRECOGNIZED"}:
        # 中文注释：银行流水扫描 PDF 会先尝试专用 OCR provider 兜底；
        # 若仍不可识别，用户可见消息只描述银行流水链路失败和可操作的重新上传格式，
        # 不能暗示已经进入凭证 OCR 或 PRD09 下游。
        return (
            f"{prefix}：{file_name} 是扫描件或缺少可读文本层，"
            "请上传电子版银行流水 PDF、CSV 或 OFX"
        )
    if primary_reason_code in _SUPPLIER_NAME_REASON_CODES:
        if work_item_id is not None:
            return (
                f"{prefix}：已登记到 Pending（work_item_id={work_item_id}）；"
                "请前往 Pending 处理后重试"
            )
        # 中文注释：OCR 失败不再创建 Pending/work_item。没有 open work_item 时，
        # 用户下一步只能在审批单确认页替换或移除该材料，避免把 OCR 失败误导成
        # 独立待办队列。
        return (
            f"{prefix}：未识别到供应商名；"
            "请在审批单确认页替换为更清晰的正式凭证，或移除该材料"
        )
    if primary_reason_code in _DISPATCH_FAILURE_REASON_CODES:
        if work_item_id is not None:
            return (
                f"{prefix}：已登记到 Pending（work_item_id={work_item_id}）；"
                "请前往 Pending 处理后重试"
            )
        if primary_reason_code == "terminal_job_reparse_forbidden":
            return (
                f"{prefix}：{file_name} 未能重新派单，不能重复解析；"
                "请在 Pending 查看原任务，或重新上传不同文件"
            )
        return f"{prefix}：{file_name} 未能重新派单，未写入交易；请联系管理员或重新上传不同文件"
    if terminal_state == "requires_user_action":
        if work_item_id is not None:
            # AI 编辑注释：Pending 引导必须绑定真实 open work_item；否则用户会被
            # 导向空列表。这里使用数据库读取到的 work_item_id，而不是 checker 文本
            # 自称的 next_action，保证 Main Chat copy 与 Pending 生命周期一致。
            return (
                f"{prefix}：已登记到 Pending（work_item_id={work_item_id}）；"
                "请前往 Pending 处理后重试"
            )
        follow_up = _follow_up_action_text(checker_payload)
        fallback = follow_up or latest_message or _VERIFIER_UNAVAILABLE_FALLBACK_TEXT
        if "Pending" in fallback:
            fallback = _VERIFIER_UNAVAILABLE_FALLBACK_TEXT
        return f"{prefix}：{fallback}"
    if status in {"PASS", "WARN"}:
        record_count = _record_count(checker_payload)
        if record_count is not None:
            return f"{prefix}：{file_name} 解析完成，识别到 {record_count} 条记录"
        if work_item_id is not None:
            # AI 编辑注释：即使 checker 状态是 WARN，只有数据库中已有 open
            # work_item 时才能引导 Pending；普通解析完成态只描述任务结果。
            return (
                f"{prefix}：已登记到 Pending（work_item_id={work_item_id}）；"
                "请前往 Pending 处理后重试"
            )
        fallback = latest_message or f"{file_name} 解析完成，未写入真实交易；请在任务详情查看结果"
        if "Pending" in fallback:
            fallback = f"{file_name} 解析完成，未写入真实交易；请在任务详情查看结果"
        return f"{prefix}：{fallback}"
    fallback_message = (
        latest_message or _checker_message(checker_payload) or "解析失败，请重新上传文件"
    )
    return f"{prefix}：{fallback_message}"


def _status(checker_payload: Mapping[str, object], *, terminal_state: str) -> str:
    if terminal_state in {"failed", "dispatch_failed"}:
        return "FAIL"
    raw = checker_payload.get("verification_status", checker_payload.get("status"))
    if isinstance(raw, str) and raw.strip():
        return raw.strip().upper()
    if terminal_state == "succeeded":
        return "PASS"
    if terminal_state == "requires_user_action":
        return "WARN"
    return "FAIL"


def _primary_reason_code(checker_payload: Mapping[str, object]) -> str | None:
    reason_codes = checker_payload.get("reason_codes")
    if isinstance(reason_codes, Sequence) and not isinstance(reason_codes, str):
        for code in reason_codes:
            normalized = str(code).strip()
            if normalized:
                return normalized
    reason_code = checker_payload.get("reason_code")
    if isinstance(reason_code, str) and reason_code.strip():
        return reason_code.strip()
    return None


def _record_count(checker_payload: Mapping[str, object]) -> int | None:
    # `None` 表示 checker 没提供可置信的记录数，此时消息应退回
    # latest_message/Pending 指引；显式的 0 仍然是有效终态结果，不能被当作缺省值。
    for key in (
        "record_count",
        "row_count",
        "transaction_count",
        "records_count",
        "parsed_record_count",
    ):
        value = checker_payload.get(key)
        if isinstance(value, int):
            return max(value, 0)
        if isinstance(value, float) and value.is_integer():
            return max(int(value), 0)
    for key in ("normalized_rows", "raw_rows"):
        value = checker_payload.get(key)
        if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
            return len(value)
    if isinstance(checker_payload.get("normalized_values"), Mapping) or isinstance(
        checker_payload.get("raw_values"),
        Mapping,
    ):
        return 1
    return None


def _file_name(
    source_file_row: RowMapping,
    checker_payload: Mapping[str, object],
) -> str:
    file_name = checker_payload.get("file_name")
    if isinstance(file_name, str) and file_name.strip():
        return file_name.strip()
    storage_key = str(source_file_row["storage_key"])
    return Path(storage_key).name or str(source_file_row["id"])


def _checker_message(checker_payload: Mapping[str, object]) -> str | None:
    message = checker_payload.get("checker_message", checker_payload.get("summary"))
    if isinstance(message, str) and message.strip():
        return message.strip()
    return None


def _follow_up_action_text(checker_payload: Mapping[str, object]) -> str | None:
    for key in ("follow_up_action", "next_action_text", "next_action"):
        value = checker_payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _next_action(checker_payload: Mapping[str, object]) -> str | None:
    for key in ("required_action_type", "next_action"):
        value = checker_payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _event_type(
    *,
    terminal_state: str,
    checker_payload: Mapping[str, object],
) -> str:
    status = _status(checker_payload, terminal_state=terminal_state)
    if terminal_state == "requires_user_action":
        return "requires_user_action"
    if terminal_state == "failed" or status == "FAIL":
        return "failed"
    if status == "WARN":
        return "completed_with_warning"
    return "completed"


def _recipient_id(job_row: RowMapping) -> str:
    required_actor_ref = _optional_str(job_row["required_actor_ref"])
    if required_actor_ref is not None:
        return required_actor_ref
    return str(job_row["initiator_id"])


def _optional_str(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value
    return None


def _dedupe_key(job_id: str) -> str:
    return f"{job_id}:{_FINALIZER_DEDUPE_MARKER}"


__all__ = ["FinalizeResult", "finalize_ingestion_chat"]
