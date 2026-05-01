from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import select

from keeya_api.infra.database import get_engine
from keeya_api.infra.module_pipeline_telemetry import (
    metadata_dict as _metadata_dict,
)
from keeya_api.infra.module_pipeline_telemetry import (
    non_negative_int as _non_negative_int,
)
from keeya_api.infra.module_pipeline_telemetry import (
    telemetry_occurred_at as _telemetry_occurred_at,
)
from keeya_api.infra.telemetry import (
    CHAT_LINK_EVENT_TYPE,
    DISPATCH_EVENT_TYPE,
    MANUAL_INTERVENTION_REQUIRED_EVENT_TYPE,
    OCR_MODULE_NAME,
    UPLOAD_EVENT_TYPE,
    UPLOAD_NO_BUSINESS_RESULT_EVENT_TYPE,
    UPLOAD_ROUTE_DECIDED_EVENT_TYPE,
    TelemetryEventSourceUnavailableError,
    _insert_external_telemetry_event,
    _resolve_external_telemetry_table,
)

logger = logging.getLogger(__name__)

_TELEMETRY_UNAVAILABLE_TTL_SECONDS = 60.0
_unavailable_until: float | None = None
_UPLOAD_SURFACES = frozenset({"main_chat", "task_inbox", "ingestion_panel", "api"})
_UPLOAD_SOURCE_FILE_KINDS = frozenset(
    {"bank_statement", "invoice", "receipt", "non_voucher"}
)
_UPLOAD_INTAKE_ROUTES = frozenset(
    {
        "expense_claim",
        "service_purchase_request",
        "ambiguous_payment",
        "bank_statement_intake",
        "voucher_intake",
    }
)
_UPLOAD_PRIMARY_REASON_CODES = frozenset(
    # 中文注释：上传链路的 primary_reason_code 需要接收 invoice OCR provider
    # 四类结构化失败码，方便 no-business-result 事件直接下钻；这里只扩展
    # allowlist，不改变 telemetry schema、sink、router 或 dashboard 聚合口径。
    {
        "OCR_FAIL",
        "MISSING_CORE_FIELD",
        "NON_VOUCHER",
        "DUPLICATE",
        "PROVIDER_QUOTA",
        "PROVIDER_QUOTA_EXCEEDED",
        "PROVIDER_EMPTY_RESPONSE",
        "PROVIDER_TIMEOUT",
        "PROVIDER_NETWORK_ERROR",
        "UNKNOWN",
    }
)
_UPLOAD_NEXT_ACTIONS = frozenset({"retry_ocr", "manual_review", "user_confirm", "discard"})

__all__ = [
    "record_chat_link_event",
    "record_dispatch_event",
    "record_manual_intervention_required",
    "record_upload_no_business_result",
    "record_upload_received",
    "record_upload_route_decided",
    "record_upload_event",
]


def record_upload_received(
    company_id: str,
    actor_id: str,
    source_file_id: str,
    mime: str,
    size: int,
    latency_ms: int,
    channel: str,
    *,
    dedup_hit: bool,
) -> dict[str, object] | None:
    # 中文注释：`received` 事件继续承载原有 upload_event 字段集合，
    # 让既有调用方和 dashboard 下游在不改 sink/表结构的前提下继续兼容。
    return _record_upload_telemetry_event(
        event_type=UPLOAD_EVENT_TYPE,
        company_id=company_id,
        actor_id=actor_id,
        source_file_id=source_file_id,
        latency_ms=latency_ms,
        extra_metadata={
            "mime": mime,
            "size": _non_negative_int(size),
            "channel": channel,
            "dedup_hit": bool(dedup_hit),
        },
    )


def record_upload_route_decided(
    company_id: str,
    actor_id: str,
    source_file_id: str,
    latency_ms: int,
    *,
    surface: str,
    source_file_kind: str,
    intake_route: str,
) -> dict[str, object] | None:
    # 中文注释：route_decided 只记录上传入口已经显式做出的分流结论，
    # 不读取 OCR/worker 下游真相，也不把 dedup 这类 upload 接收态字段下沉到新事件。
    return _record_upload_telemetry_event(
        event_type=UPLOAD_ROUTE_DECIDED_EVENT_TYPE,
        company_id=company_id,
        actor_id=actor_id,
        source_file_id=source_file_id,
        latency_ms=latency_ms,
        extra_metadata={
            "surface": _allowed_upload_value(
                surface,
                allowed_values=_UPLOAD_SURFACES,
                field_name="surface",
            ),
            "source_file_kind": _allowed_upload_value(
                source_file_kind,
                allowed_values=_UPLOAD_SOURCE_FILE_KINDS,
                field_name="source_file_kind",
            ),
            "intake_route": _allowed_upload_value(
                intake_route,
                allowed_values=_UPLOAD_INTAKE_ROUTES,
                field_name="intake_route",
            ),
        },
    )


def record_upload_no_business_result(
    company_id: str,
    actor_id: str,
    source_file_id: str,
    latency_ms: int,
    *,
    primary_reason_code: str,
    next_action: str,
) -> dict[str, object] | None:
    # 中文注释：该事件专门表达“上传请求已经结束，但当前没有形成正式业务结果”。
    # `business_result_generated=false` 在这里作为结构化事实显式落地，避免 dashboard
    # 再从失败 reason 或任务状态反推。
    return _record_upload_telemetry_event(
        event_type=UPLOAD_NO_BUSINESS_RESULT_EVENT_TYPE,
        company_id=company_id,
        actor_id=actor_id,
        source_file_id=source_file_id,
        latency_ms=latency_ms,
        extra_metadata={
            "business_result_generated": False,
            "primary_reason_code": _allowed_upload_value(
                primary_reason_code,
                allowed_values=_UPLOAD_PRIMARY_REASON_CODES,
                field_name="primary_reason_code",
            ),
            "next_action": _allowed_upload_value(
                next_action,
                allowed_values=_UPLOAD_NEXT_ACTIONS,
                field_name="next_action",
            ),
        },
    )


def record_manual_intervention_required(
    company_id: str,
    actor_id: str,
    source_file_id: str,
    latency_ms: int,
    *,
    intake_route: str,
    blocking_item: str,
    next_action: str,
) -> dict[str, object] | None:
    # 中文注释：manual_intervention.required 只表达“当前上传链路已经明确进入人工处理边界”。
    # 这里记录 blocking_item 供 dashboard/审计下钻，但不在 upload router 中新建 work_item。
    return _record_upload_telemetry_event(
        event_type=MANUAL_INTERVENTION_REQUIRED_EVENT_TYPE,
        company_id=company_id,
        actor_id=actor_id,
        source_file_id=source_file_id,
        latency_ms=latency_ms,
        extra_metadata={
            "intake_route": _allowed_upload_value(
                intake_route,
                allowed_values=_UPLOAD_INTAKE_ROUTES,
                field_name="intake_route",
            ),
            "blocking_item": _required_upload_text(
                blocking_item,
                field_name="blocking_item",
            ),
            "next_action": _allowed_upload_value(
                next_action,
                allowed_values=_UPLOAD_NEXT_ACTIONS,
                field_name="next_action",
            ),
        },
    )


def record_upload_event(
    company_id: str,
    actor_id: str,
    source_file_id: str,
    mime: str,
    size: int,
    latency_ms: int,
    channel: str,
    *,
    dedup_hit: bool,
) -> dict[str, object] | None:
    # 中文注释：旧入口保留为兼容别名，避免既有调用方、测试和外部引用在本轮事件拆分中断。
    return record_upload_received(
        company_id,
        actor_id,
        source_file_id,
        mime,
        size,
        latency_ms,
        channel,
        dedup_hit=dedup_hit,
    )


def _record_upload_telemetry_event(
    *,
    event_type: str,
    company_id: str,
    actor_id: str,
    source_file_id: str,
    latency_ms: int,
    extra_metadata: dict[str, object],
) -> dict[str, object] | None:
    if _should_skip_external_telemetry():
        return None

    occurred_at = datetime.now(UTC)
    event_id = str(uuid4())
    metadata: dict[str, object] = {
        "event_id": event_id,
        "event_type": event_type,
        "occurred_at": _telemetry_occurred_at(occurred_at),
        "company_id": company_id,
        "company_ref": company_id,
        "module": OCR_MODULE_NAME,
        "actor_id": actor_id,
        "source_file_id": source_file_id,
        "latency_ms": _non_negative_int(latency_ms),
        **extra_metadata,
    }
    try:
        # 中文注释：上传链路细分事件全部复用既有外部 telemetry 表，不改 schema、
        # sink 或持久化路径；任一事件写入失败都只能降级为 warning，不能回滚上传主链路。
        _insert_external_telemetry_event(
            company_id=company_id,
            event_id=event_id,
            event_type=event_type,
            occurred_at=occurred_at,
            metadata=metadata,
        )
    except TelemetryEventSourceUnavailableError:
        _mark_external_telemetry_unavailable(
            operation=f"record {event_type} telemetry",
            extra={"company_id": company_id, "source_file_id": source_file_id},
        )
        return None
    except Exception:
        logger.warning(
            "failed to record upload pipeline telemetry",
            extra={
                "company_id": company_id,
                "source_file_id": source_file_id,
                "event_type": event_type,
            },
            exc_info=True,
        )
        return None
    _clear_external_telemetry_unavailable()
    return metadata


def _allowed_upload_value(
    value: str,
    *,
    allowed_values: frozenset[str],
    field_name: str,
) -> str:
    normalized = _required_upload_text(value, field_name=field_name)
    if normalized not in allowed_values:
        raise ValueError(f"unsupported {field_name}: {normalized}")
    return normalized


def _required_upload_text(value: str, *, field_name: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{field_name} must not be empty")
    return normalized


def record_dispatch_event(
    company_id: str,
    source_file_id: str,
    dispatch_kind: str,
    job_id: str | None = None,
    reason_code: str | None = None,
) -> dict[str, object] | None:
    if _should_skip_external_telemetry():
        return None

    occurred_at = datetime.now(UTC)
    event_id = str(uuid4())
    metadata: dict[str, object] = {
        "event_id": event_id,
        "event_type": DISPATCH_EVENT_TYPE,
        "occurred_at": _telemetry_occurred_at(occurred_at),
        "company_ref": company_id,
        "module": OCR_MODULE_NAME,
        "source_file_id": source_file_id,
        "dispatch_kind": dispatch_kind,
    }
    if job_id is not None:
        metadata["job_id"] = job_id
    if reason_code is not None:
        metadata["reason_code"] = reason_code
    try:
        # 派单 telemetry 记录的是 adapter 决策，不替代 jobs 表中的
        # 任务状态，也不能因观测表不可用影响 source_file 上传后的降级响应。
        _insert_external_telemetry_event(
            company_id=company_id,
            event_id=event_id,
            event_type=DISPATCH_EVENT_TYPE,
            occurred_at=occurred_at,
            metadata=metadata,
        )
    except TelemetryEventSourceUnavailableError:
        _mark_external_telemetry_unavailable(
            operation="record dispatch telemetry",
            extra={
                "company_id": company_id,
                "source_file_id": source_file_id,
                "dispatch_kind": dispatch_kind,
            },
        )
        return None
    except Exception:
        logger.warning(
            "failed to record dispatch telemetry",
            extra={
                "company_id": company_id,
                "source_file_id": source_file_id,
                "dispatch_kind": dispatch_kind,
            },
            exc_info=True,
        )
        return None
    _clear_external_telemetry_unavailable()
    return metadata


def record_chat_link_event(
    company_id: str,
    chat_session_id: str | None,
    source_file_id: str | None = None,
    job_id: str | None = None,
    intent: str = "unknown",
) -> dict[str, object] | None:
    if _should_skip_external_telemetry():
        return None

    occurred_at = datetime.now(UTC)
    event_id = str(uuid4())
    metadata: dict[str, object] = {
        "event_id": event_id,
        "event_type": CHAT_LINK_EVENT_TYPE,
        "occurred_at": _telemetry_occurred_at(occurred_at),
        "company_ref": company_id,
        "module": OCR_MODULE_NAME,
        "intent": intent,
    }
    if chat_session_id is not None and chat_session_id.strip():
        metadata["chat_session_id"] = chat_session_id
    if source_file_id is not None:
        metadata["source_file_id"] = source_file_id
    if job_id is not None:
        metadata["job_id"] = job_id
    try:
        # chat link 只保存受控 ID 之间的关联；当上游无法提供
        # `chat_session_id` 时，仍允许记录 source/job 关联，避免 telemetry 缺失
        # 反向阻断主链路。这里不得把聊天正文或附件自由文本写入 telemetry。
        _insert_external_telemetry_event(
            company_id=company_id,
            event_id=event_id,
            event_type=CHAT_LINK_EVENT_TYPE,
            occurred_at=occurred_at,
            metadata=metadata,
        )
    except TelemetryEventSourceUnavailableError:
        _mark_external_telemetry_unavailable(
            operation="record chat link telemetry",
            extra={"company_id": company_id, "source_file_id": source_file_id, "job_id": job_id},
        )
        return None
    except Exception:
        logger.warning(
            "failed to record chat link telemetry",
            extra={"company_id": company_id, "source_file_id": source_file_id, "job_id": job_id},
            exc_info=True,
        )
        return None
    _clear_external_telemetry_unavailable()
    return metadata


def _attach_chat_session_id_from_recent_chat_link(
    telemetry_events: Sequence[dict[str, object]],
    *,
    company_id: str,
    source_file_id: str | None,
    job_id: str | None,
) -> list[dict[str, object]]:
    chat_session_id = _lookup_recent_chat_session_id(
        company_id=company_id,
        source_file_id=source_file_id,
        job_id=job_id,
    )
    if chat_session_id is None:
        return list(telemetry_events)

    # worker 已经构造好的 telemetry dict 可能还会被测试或调用方复用。
    # 这里返回拷贝并只追加 `chat_session_id`，避免原地修改造成隐式副作用。
    return [{**event, "chat_session_id": chat_session_id} for event in telemetry_events]


def _lookup_recent_chat_session_id(
    *,
    company_id: str,
    source_file_id: str | None,
    job_id: str | None,
) -> str | None:
    if not job_id and not source_file_id:
        return None
    if _should_skip_external_telemetry():
        return None

    try:
        with get_engine().begin() as connection:
            binding = _resolve_external_telemetry_table(connection)
            statement = (
                select(binding.table.c["metadata"])
                .where(binding.table.c[binding.company_column_name] == company_id)
                .where(binding.table.c["event_type"] == CHAT_LINK_EVENT_TYPE)
                .order_by(binding.table.c["occurred_at"].desc())
            )
            if binding.identity_column_name is not None:
                statement = statement.order_by(
                    binding.table.c[binding.identity_column_name].desc()
                )
            metadata_values = connection.execute(statement).scalars().all()
    except TelemetryEventSourceUnavailableError:
        _mark_external_telemetry_unavailable(
            operation="lookup chat link telemetry",
            extra={"company_id": company_id, "source_file_id": source_file_id, "job_id": job_id},
        )
        return None
    except Exception:
        logger.warning(
            "failed to lookup chat link telemetry",
            extra={"company_id": company_id, "source_file_id": source_file_id, "job_id": job_id},
            exc_info=True,
        )
        return None

    _clear_external_telemetry_unavailable()
    if job_id:
        matched = _first_chat_session_id(metadata_values, field="job_id", expected=job_id)
        if matched is not None:
            return matched
    if source_file_id:
        return _first_chat_session_id(
            metadata_values,
            field="source_file_id",
            expected=source_file_id,
        )
    return None


def _first_chat_session_id(
    metadata_values: Sequence[object],
    *,
    field: str,
    expected: str,
) -> str | None:
    for value in metadata_values:
        metadata = _metadata_dict(value)
        if metadata.get(field) != expected:
            continue
        chat_session_id = metadata.get("chat_session_id")
        if isinstance(chat_session_id, str) and chat_session_id.strip():
            return chat_session_id
    return None


def _current_unix_ts() -> float:
    return time.time()


def _should_skip_external_telemetry() -> bool:
    """进程内静默窗只保护 telemetry 观测链路。

    上游上传、派单、worker 和聊天主链路不能因为外部 telemetry 表缺失而失败；
    因此在 60 秒窗口内直接返回，不再打开数据库连接，也不再重复打印 traceback。
    """

    return _unavailable_until is not None and _current_unix_ts() < _unavailable_until


def _mark_external_telemetry_unavailable(
    *,
    operation: str,
    extra: dict[str, object],
) -> None:
    """只在静默窗外第一次观测到源不可用时 warning 并刷新 TTL。

    这里专门捕获 `TelemetryEventSourceUnavailableError`，不吞掉其他异常类型；
    其他异常仍走各调用点原有 warning + traceback，便于区分 schema 缺失和真实写入故障。
    """

    global _unavailable_until

    now = _current_unix_ts()
    _unavailable_until = now + _TELEMETRY_UNAVAILABLE_TTL_SECONDS
    logger.warning(
        "external telemetry source unavailable; %s will be skipped for %.0f seconds",
        operation,
        _TELEMETRY_UNAVAILABLE_TTL_SECONDS,
        extra={
            **extra,
            "telemetry_unavailable_until": _unavailable_until,
        },
    )


def _clear_external_telemetry_unavailable() -> None:
    """TTL 过期后若尝试成功，清空陈旧状态，让后续调用正常写入。"""

    global _unavailable_until

    _unavailable_until = None
