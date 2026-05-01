"""CopilotKit 聊天附件上下文解析与自动派单任务绑定。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from importlib import import_module
from typing import Any, Protocol, TypeVar, cast

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from keeya_api.infra import recent_upload_index
from keeya_api.infra.database import get_engine
from keeya_contracts.auth import AuthContext

_ACTIVE_JOB_TYPES = frozenset({"invoice_ocr", "bank_statement_parse"})
_TERMINAL_TASK_STATES = frozenset({"succeeded", "failed", "cancelled", "expired"})
_SOURCE_FILE_BINDING_INTENTS = frozenset({"ocr", "approval_intake"})
_SINGLE_SOURCE_FILE_KEYS = ("source_file_id", "sourceFileId", "file_id", "fileId")
_MULTI_SOURCE_FILE_KEYS = ("source_file_ids", "sourceFileIds")


class AttachmentIntakeContext(Protocol):
    auto_dispatch_skipped_reason: str | None
    auto_dispatched_job: dict[str, str] | None
    source_file_id: str | None


TAttachmentContext = TypeVar("TAttachmentContext", bound=AttachmentIntakeContext)


def extract(
    message_metadata: object,
    actor_id: str,
    *,
    allow_fallback: bool = True,
    company_id: str | None = None,
    uploader_id: str | None = None,
    window_sec: int = 300,
    limit: int = 5,
    now: datetime | None = None,
) -> list[str]:
    """从 CopilotKit metadata 或最近上传索引中提取 source_file_id 列表。"""

    source_file_ids = _extract_source_file_ids(message_metadata)
    if source_file_ids:
        return source_file_ids[:limit]

    if not allow_fallback or company_id is None:
        return []

    # metadata 是强信号；只有当前消息没有显式附件引用时，才走
    # actor/company/uploader 限定的最近上传兜底，避免历史聊天附件误路由。
    return recent_upload_index.list_recent(
        company_id=company_id,
        actor_id=actor_id,
        uploader_id=uploader_id,
        window_sec=window_sec,
        limit=limit,
        now=now,
    )


def bind_attachment_context(
    context: TAttachmentContext,
    request_payload: Mapping[str, object],
    auth_context: AuthContext,
    *,
    intent: str,
    now: datetime | None = None,
) -> TAttachmentContext:
    """把最近上传的 SourceFile 与已自动派发的 active job 绑定到 orchestrator context。"""

    explicit_source_file_ids = _dedupe_preserving_order(
        [
            *_optional_singleton(context.source_file_id),
            *extract(request_payload, auth_context.actor_id, allow_fallback=False),
        ]
    )
    if context.auto_dispatched_job is not None:
        return context
    # 中文注释：审批准备和 OCR 都依赖持久化 source_file_id；其他聊天意图不读取
    # 最近上传兜底，避免历史附件污染报表、分析或普通聊天。
    if intent not in _SOURCE_FILE_BINDING_INTENTS and not explicit_source_file_ids:
        return context

    source_file_ids = explicit_source_file_ids or extract(
        request_payload,
        auth_context.actor_id,
        allow_fallback=True,
        company_id=auth_context.company_id,
        uploader_id=auth_context.user_id,
        now=now,
    )
    accessible_source_file_ids = _filter_accessible_source_files(
        company_id=auth_context.company_id,
        uploader_id=auth_context.user_id,
        source_file_ids=source_file_ids,
    )
    if not accessible_source_file_ids:
        return context

    # 显式 metadata 一旦通过授权校验，就写回短时进程索引，支撑同一会话
    # 后续 OCR 类追问；索引本身仍不绕过下面的 DB active job 校验。
    for source_file_id in accessible_source_file_ids:
        recent_upload_index.push(
            company_id=auth_context.company_id,
            actor_id=auth_context.actor_id,
            source_file_id=source_file_id,
            uploaded_at=now,
        )

    active_binding = _load_first_active_auto_dispatched_job(
        company_id=auth_context.company_id,
        source_file_ids=accessible_source_file_ids,
    )
    if active_binding is None:
        return _replace_context(context, source_file_id=accessible_source_file_ids[0])

    bound_source_file_id, auto_dispatched_job = active_binding
    return _replace_context(
        context,
        source_file_id=bound_source_file_id,
        auto_dispatched_job=auto_dispatched_job,
    )


def _extract_source_file_ids(value: object) -> list[str]:
    candidates = _metadata_candidates(value)
    source_file_ids: list[str] = []
    for candidate in candidates:
        _collect_source_file_ids(candidate, source_file_ids)
    return _dedupe_preserving_order(source_file_ids)


def _metadata_candidates(value: object) -> list[object]:
    if not isinstance(value, Mapping):
        return [value]

    if "messages" in value:
        # 完整 run payload 只能读取本轮 forwardedProps/state/context
        # 和最新用户消息；不能递归扫描历史 messages，否则旧附件会污染新的 OCR 追问。
        candidates: list[object] = [
            value.get("metadata"),
            value.get("forwardedProps"),
            value.get("state"),
            value.get("context"),
            _latest_user_message_metadata(value),
            _latest_user_message_content(value),
        ]
    else:
        candidates = [value, value.get("metadata")]
    return [candidate for candidate in candidates if candidate is not None]


def _latest_user_message_metadata(value: Mapping[object, object]) -> object | None:
    latest_message = _latest_user_message(value)
    if latest_message is None:
        return None
    metadata = latest_message.get("metadata")
    if metadata is None and isinstance(latest_message.get("content"), Mapping):
        content = cast(Mapping[object, object], latest_message["content"])
        metadata = content.get("metadata")
    return metadata


def _latest_user_message_content(value: Mapping[object, object]) -> object | None:
    latest_message = _latest_user_message(value)
    return None if latest_message is None else latest_message.get("content")


def _latest_user_message(value: Mapping[object, object]) -> Mapping[object, object] | None:
    messages = value.get("messages")
    if not isinstance(messages, Sequence) or isinstance(messages, (str, bytes, bytearray)):
        return None
    for message in reversed(messages):
        if isinstance(message, Mapping) and message.get("role") == "user":
            return message
    return None


def _collect_source_file_ids(value: object, source_file_ids: list[str]) -> None:
    if isinstance(value, Mapping):
        for key in _MULTI_SOURCE_FILE_KEYS:
            raw_values = value.get(key)
            if isinstance(raw_values, Sequence) and not isinstance(
                raw_values, (str, bytes, bytearray)
            ):
                for raw_value in raw_values:
                    _append_source_file_id(source_file_ids, raw_value)
        for key in _SINGLE_SOURCE_FILE_KEYS:
            _append_source_file_id(source_file_ids, value.get(key))
        for nested_value in value.values():
            _collect_source_file_ids(nested_value, source_file_ids)
        return

    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for nested_value in value:
            _collect_source_file_ids(nested_value, source_file_ids)


def _append_source_file_id(source_file_ids: list[str], raw_value: object) -> None:
    if isinstance(raw_value, str) and raw_value.strip():
        source_file_ids.append(raw_value.strip())


def _filter_accessible_source_files(
    *,
    company_id: str,
    uploader_id: str | None,
    source_file_ids: list[str],
) -> list[str]:
    if uploader_id is None or not uploader_id.strip() or not source_file_ids:
        return []

    source_files = _schema_table("source_files")
    query = select(source_files.c.id).where(
        source_files.c.company_id == company_id,
        source_files.c.uploader_id == uploader_id,
        source_files.c.id.in_(source_file_ids),
    )
    try:
        engine = get_engine()
        with engine.begin() as connection:
            accessible_ids = {str(row_id) for row_id in connection.execute(query).scalars().all()}
    except SQLAlchemyError:
        # 授权校验失败时不能乐观绑定附件；返回空集合让 orchestrator
        # 继续走原有缺文件/不支持分支。
        return []

    return [
        source_file_id
        for source_file_id in source_file_ids
        if source_file_id in accessible_ids
    ]


def _load_first_active_auto_dispatched_job(
    *,
    company_id: str,
    source_file_ids: list[str],
) -> tuple[str, dict[str, str]] | None:
    active_jobs = load_active_auto_dispatched_jobs(
        company_id=company_id,
        source_file_ids=source_file_ids,
    )
    return active_jobs[0] if active_jobs else None


def load_active_auto_dispatched_jobs(
    *,
    company_id: str,
    source_file_ids: list[str],
) -> list[tuple[str, dict[str, str]]]:
    """按本轮附件顺序读取仍未终态的自动派发 OCR / 流水任务。"""

    # AI 编辑注释：Main Chat 报销卡可能一次绑定多张凭证。这里保持只读 DB 查询，
    # 不创建、不取消、不重排 job，只把本轮已授权附件对应的 active job 按附件顺序
    # 返回给 orchestrator，让审批卡生成前能同步推进每个等待中的 OCR job。
    active_jobs: list[tuple[str, dict[str, str]]] = []
    for source_file_id in _dedupe_preserving_order(source_file_ids):
        job = _load_active_job_for_source_file(company_id=company_id, source_file_id=source_file_id)
        if job is not None:
            active_jobs.append((source_file_id, job))
    return active_jobs


def _load_active_job_for_source_file(
    *,
    company_id: str,
    source_file_id: str,
) -> dict[str, str] | None:
    jobs = _schema_table("jobs")
    query = (
        select(jobs.c.id, jobs.c.job_type, jobs.c.task_state)
        .where(
            jobs.c.company_id == company_id,
            jobs.c.business_ref_type == "source_file",
            jobs.c.business_ref_id == source_file_id,
            jobs.c.job_type.in_(_ACTIVE_JOB_TYPES),
            jobs.c.task_state.not_in(_TERMINAL_TASK_STATES),
        )
        .order_by(jobs.c.created_at.asc(), jobs.c.id.asc())
        .limit(1)
    )
    try:
        engine = get_engine()
        with engine.begin() as connection:
            row = connection.execute(query).mappings().one_or_none()
    except SQLAlchemyError:
        return None
    if row is None:
        return None
    return {
        "job_id": str(row["id"]),
        "job_type": str(row["job_type"]),
        "task_state": str(row["task_state"]),
    }


def _replace_context(
    context: TAttachmentContext,
    **changes: object,
) -> TAttachmentContext:
    return cast(TAttachmentContext, replace(cast(Any, context), **changes))


def _optional_singleton(value: str | None) -> list[str]:
    if value is None or not value.strip():
        return []
    return [value.strip()]


def _dedupe_preserving_order(source_file_ids: list[str]) -> list[str]:
    seen: set[str] = set()
    deduped: list[str] = []
    for source_file_id in source_file_ids:
        if source_file_id in seen:
            continue
        seen.add(source_file_id)
        deduped.append(source_file_id)
    return deduped


def _schema_table(name: str) -> Any:
    # schema 表定义仍来自 migrations.schema；这里用运行时解析规避
    # 根目录单文件 mypy 的 import-untyped 误报，避免为本任务修改 migrations 包。
    return getattr(import_module("migrations.schema"), name)


__all__ = ["bind_attachment_context", "extract", "load_active_auto_dispatched_jobs"]
