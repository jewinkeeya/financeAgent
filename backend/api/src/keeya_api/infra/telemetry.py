from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import JSON, Column, DateTime, MetaData, String, Table, select
from sqlalchemy import inspect as sqlalchemy_inspect
from sqlalchemy.engine import Connection

from keeya_api.infra.database import get_engine
from keeya_api.infra.module_pipeline_telemetry import (
    ModulePipelineTelemetryConfig,
    build_module_pipeline_telemetry_events,
)
from keeya_api.infra.module_pipeline_telemetry import (
    build_task_telemetry_event as _build_module_task_telemetry_event,
)
from keeya_api.infra.module_pipeline_telemetry import (
    compute_cost_usd as compute_cost_usd,
)
from keeya_api.infra.module_pipeline_telemetry import (
    metadata_dict as _module_metadata_dict,
)
from keeya_api.infra.module_pipeline_telemetry import (
    non_negative_int as _module_non_negative_int,
)
from keeya_api.infra.module_pipeline_telemetry import (
    telemetry_occurred_at as _module_telemetry_occurred_at,
)
from keeya_domain import Channel, RequestSource, RequiredActionType, TaskState, VerificationStatus

logger = logging.getLogger(__name__)
OCR_MODULE_NAME = "ocr"
REPORTING_MODULE_NAME = "reporting"
ANALYSIS_MODULE_NAME = "analysis"
DOWNLOAD_EVENT_TYPE = "download_event"
INTENT_CLASSIFICATION_EVENT_TYPE = "intent_classification_event"
UPLOAD_EVENT_TYPE = "upload_event"
# 中文注释：PRD15.5 新增的上传链路细分事件仍然复用既有 telemetry sink，
# 这里只暴露稳定常量，避免各调用点散落硬编码字符串后出现 dashboard 口径漂移。
UPLOAD_ROUTE_DECIDED_EVENT_TYPE = "upload.route_decided"
UPLOAD_NO_BUSINESS_RESULT_EVENT_TYPE = "upload.no_business_result"
MANUAL_INTERVENTION_REQUIRED_EVENT_TYPE = "manual_intervention.required"
DISPATCH_EVENT_TYPE = "dispatch_event"
CHAT_LINK_EVENT_TYPE = "chat_link_event"
BATCH_SUMMARY_EVENT_TYPE = "batch.summary"
BATCH_PARTIAL_PROCESSED_EVENT_TYPE = "batch.partial_processed"
TELEMETRY_TABLE_CANDIDATES: tuple[str, ...] = ("telemetry", "telemetry_events")
TELEMETRY_RAW_QUERY_MAX_LENGTH = 1000
OCR_FORMAL_EVENT_TYPES: tuple[str, ...] = (
    "task.created",
    "task.state_changed",
    "prompt.requested",
    "prompt.completed",
    "verification.completed",
    "business.result_persisted",
)

OCR_PROMPT_EVENT_TYPES: tuple[str, str] = ("prompt.requested", "prompt.completed")
OCR_PROMPT_STATUS_COMPLETED = "completed"
OCR_PROMPT_STATUS_ERROR = "error"
VERIFIER_FAILURE_REASON_CODES: tuple[str, ...] = (
    "verifier_unavailable",
    "verifier_model_not_independent",
    "verifier_provider_error",
    "verifier_provider_timeout",
    "verifier_provider_network_error",
    "verifier_provider_response_invalid",
    "verifier_provider_invalid_json",
    "verifier_schema_invalid",
)


@dataclass(frozen=True, slots=True)
class _TelemetryTableBinding:
    table: Table
    company_column_name: str
    identity_column_name: str | None


_INVOICE_TELEMETRY_CHAIN = ModulePipelineTelemetryConfig(
    module=OCR_MODULE_NAME,
    job_type="invoice_ocr",
    result_ref_type="invoice",
)
_STATEMENT_TELEMETRY_CHAIN = ModulePipelineTelemetryConfig(
    module=OCR_MODULE_NAME,
    job_type="bank_statement_parse",
    result_ref_type="bank_statement",
)


class TelemetryEventSourceUnavailableError(RuntimeError):
    """Raised when no external telemetry table can store or read event metadata."""


def normalize_backend_task_role(role: str) -> str:
    if role == "employee":
        return "employee"
    if role == "department_head":
        return "department_head"
    if role == "owner":
        return "owner"
    return "finance"


def record_download_event(
    company_id: str,
    artifact_id: str,
    file_size: int,
    mime_type: str,
    latency_ms: int,
    *,
    role: str | None = None,
    channel: str | None = None,
) -> dict[str, object] | None:
    occurred_at = datetime.now(UTC)
    event_id = str(uuid4())
    metadata: dict[str, object] = {
        "event_id": event_id,
        "event_type": DOWNLOAD_EVENT_TYPE,
        "occurred_at": _telemetry_occurred_at(occurred_at),
        "company_ref": company_id,
        "module": REPORTING_MODULE_NAME,
        "artifact_id": artifact_id,
        "file_size": _non_negative_int(file_size),
        "mime_type": mime_type,
        "latency_ms": _non_negative_int(latency_ms),
    }
    if role is not None:
        metadata["role"] = normalize_backend_task_role(role)
    if channel is not None:
        metadata["channel"] = channel

    try:
        # 下载埋点只写外部既有 telemetry 表的 metadata JSON，不创建
        # 表或列。观测链路不可用时只能 warning，不能阻断已经通过鉴权和文件
        # 完整性检查的下载响应。
        _insert_external_telemetry_event(
            company_id=company_id,
            event_id=event_id,
            event_type=DOWNLOAD_EVENT_TYPE,
            occurred_at=occurred_at,
            metadata=metadata,
        )
    except Exception:
        logger.warning(
            "failed to record download telemetry",
            extra={"company_id": company_id, "artifact_id": artifact_id},
            exc_info=True,
        )
        return None
    return metadata


def record_intent_classification(
    company_id: str,
    raw_query: str,
    intent_label: str,
    confidence: float,
    gold_label: str | None = None,
    *,
    role: str | None = None,
    channel: str | None = None,
) -> dict[str, object] | None:
    occurred_at = datetime.now(UTC)
    event_id = str(uuid4())
    normalized_gold_label = gold_label.strip() if gold_label is not None else None
    metadata: dict[str, object] = {
        "event_id": event_id,
        "event_type": INTENT_CLASSIFICATION_EVENT_TYPE,
        "occurred_at": _telemetry_occurred_at(occurred_at),
        "company_ref": company_id,
        "module": ANALYSIS_MODULE_NAME,
        "raw_query": raw_query[:TELEMETRY_RAW_QUERY_MAX_LENGTH],
        "intent_label": intent_label,
        "confidence": float(confidence),
    }
    if role is not None:
        metadata["role"] = normalize_backend_task_role(role)
    if channel is not None:
        metadata["channel"] = channel
    if normalized_gold_label:
        metadata["gold_label"] = normalized_gold_label
        metadata["gold_match"] = intent_label == normalized_gold_label

    try:
        # intent 埋点服务 IRA 观测，不参与 NL2SQL 执行判定。
        # 因此写入失败必须降级为 warning；同步查询仍继续走既有 audit log、
        # guardrail 和只读 SQL 路径，避免把监控故障误报成业务失败。
        _insert_external_telemetry_event(
            company_id=company_id,
            event_id=event_id,
            event_type=INTENT_CLASSIFICATION_EVENT_TYPE,
            occurred_at=occurred_at,
            metadata=metadata,
        )
    except Exception:
        logger.warning(
            "failed to record intent classification telemetry",
            extra={"company_id": company_id, "intent_label": intent_label},
            exc_info=True,
        )
        return None
    return metadata


def aggregate_intent_classification_ira(
    *,
    company_id: str,
    window_start: datetime,
    window_end: datetime,
) -> float:
    try:
        with get_engine().begin() as connection:
            binding = _resolve_external_telemetry_table(connection)
            statement = (
                select(binding.table.c["metadata"])
                .where(binding.table.c[binding.company_column_name] == company_id)
                .where(binding.table.c["event_type"] == INTENT_CLASSIFICATION_EVENT_TYPE)
                .where(binding.table.c["occurred_at"] >= window_start)
                .where(binding.table.c["occurred_at"] <= window_end)
            )
            metadata_values = connection.execute(statement).scalars().all()
    except Exception:
        logger.warning(
            "failed to aggregate intent classification telemetry",
            extra={"company_id": company_id},
            exc_info=True,
        )
        return 0.0

    total = 0
    matched = 0
    for metadata_value in metadata_values:
        metadata = _metadata_dict(metadata_value)
        gold_label = metadata.get("gold_label")
        if not isinstance(gold_label, str) or not gold_label.strip():
            continue
        total += 1
        if metadata.get("gold_match") is True:
            matched += 1
    if total == 0:
        return 0.0
    return matched / total


def _insert_external_telemetry_event(
    *,
    company_id: str,
    event_id: str,
    event_type: str,
    occurred_at: datetime,
    metadata: dict[str, object],
) -> None:
    with get_engine().begin() as connection:
        binding = _resolve_external_telemetry_table(connection)
        values: dict[str, object] = {
            binding.company_column_name: company_id,
            "event_type": event_type,
            "occurred_at": occurred_at,
            "metadata": metadata,
        }
        if binding.identity_column_name is not None:
            values[binding.identity_column_name] = event_id
        connection.execute(binding.table.insert().values(values))


def _resolve_external_telemetry_table(connection: Connection) -> _TelemetryTableBinding:
    inspector = sqlalchemy_inspect(connection)
    table_names = set(inspector.get_table_names())
    for table_name in TELEMETRY_TABLE_CANDIDATES:
        if table_name not in table_names:
            continue
        column_names = {str(column["name"]) for column in inspector.get_columns(table_name)}
        company_column_name = _telemetry_company_column_name(column_names)
        if (
            company_column_name is None
            or "event_type" not in column_names
            or "occurred_at" not in column_names
            or "metadata" not in column_names
        ):
            continue
        identity_column_name = _telemetry_identity_column_name(column_names)
        # 中文注释：这里按运行时反射结果拼只读 telemetry 表 descriptor；
        # SQLAlchemy stub 对动态列名和类型实例推断较弱，因此逐列保留 arg-type 忽略。
        columns: list[Column[object]] = [
            Column(company_column_name, String(64)),  # type: ignore[arg-type]
            Column("event_type", String(64)),  # type: ignore[arg-type]
            Column("occurred_at", DateTime(timezone=True)),  # type: ignore[arg-type]
            Column("metadata", JSON()),
        ]
        if identity_column_name is not None:
            columns.append(
                Column(identity_column_name, String(64), primary_key=True)  # type: ignore[arg-type]
            )
        return _TelemetryTableBinding(
            table=Table(table_name, MetaData(), *columns),
            company_column_name=company_column_name,
            identity_column_name=identity_column_name,
        )
    raise TelemetryEventSourceUnavailableError("telemetry event source is unavailable")


def _telemetry_company_column_name(column_names: set[str]) -> str | None:
    if "company_id" in column_names:
        return "company_id"
    if "company_ref" in column_names:
        return "company_ref"
    return None


def _telemetry_identity_column_name(column_names: set[str]) -> str | None:
    if "id" in column_names:
        return "id"
    if "event_id" in column_names:
        return "event_id"
    return None


def _telemetry_occurred_at(value: datetime) -> str:
    return _module_telemetry_occurred_at(value)


def _non_negative_int(value: int) -> int:
    return _module_non_negative_int(value)


def _metadata_dict(value: object) -> dict[str, object]:
    return _module_metadata_dict(value)


def log_backend_task_lifecycle_events(
    *,
    logger: logging.Logger,
    message_template: str,
    module: str,
    company_id: str,
    role: str,
    channel: str,
    tool_name: str | None,
    business_ref_type: str,
    business_ref_id: str,
    task_state: str = TaskState.SUCCEEDED.value,
    verification_status: str = VerificationStatus.PENDING.value,
    job_type: str | None = None,
    required_action_type: str | None = None,
    created_extra_fields: dict[str, object] | None = None,
    completed_extra_fields: dict[str, object] | None = None,
) -> list[dict[str, object]]:
    occurred_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    telemetry_events = build_backend_task_lifecycle_events(
        module=module,
        company_id=company_id,
        role=role,
        channel=channel,
        task_state=task_state,
        verification_status=verification_status,
        tool_name=tool_name,
        job_id=str(uuid4()),
        business_ref_type=business_ref_type,
        business_ref_id=business_ref_id,
        occurred_at=occurred_at,
        job_type=job_type,
        required_action_type=required_action_type,
        created_extra_fields=created_extra_fields,
        completed_extra_fields=completed_extra_fields,
    )
    for event in telemetry_events:
        logger.info(message_template, event)
    return telemetry_events


def build_backend_task_lifecycle_events(
    *,
    module: str,
    company_id: str,
    role: str,
    channel: str,
    task_state: str,
    verification_status: str,
    tool_name: str | None,
    job_id: str,
    business_ref_type: str,
    business_ref_id: str,
    occurred_at: str,
    job_type: str | None = None,
    required_action_type: str | None = None,
    created_extra_fields: dict[str, object] | None = None,
    completed_extra_fields: dict[str, object] | None = None,
) -> list[dict[str, object]]:
    final_task_state = TaskState(task_state)
    final_verification_status = VerificationStatus(verification_status)
    normalized_created_fields = dict(created_extra_fields or {})
    if job_type is not None:
        normalized_created_fields.setdefault("job_type", job_type)

    return [
        _build_task_telemetry_event(
            module=module,
            event_type="task.created",
            occurred_at=occurred_at,
            company_id=company_id,
            role=role,
            channel=channel,
            job_id=job_id,
            business_ref_type=business_ref_type,
            business_ref_id=business_ref_id,
            tool_name=tool_name,
            task_state=TaskState.QUEUED,
            verification_status=VerificationStatus.PENDING,
            extra_fields=normalized_created_fields or None,
        ),
        _build_task_telemetry_event(
            module=module,
            event_type="task.state_changed",
            occurred_at=occurred_at,
            company_id=company_id,
            role=role,
            channel=channel,
            job_id=job_id,
            business_ref_type=business_ref_type,
            business_ref_id=business_ref_id,
            tool_name=tool_name,
            task_state=TaskState.RUNNING,
            verification_status=VerificationStatus.PENDING,
            extra_fields={
                "previous_task_state": TaskState.QUEUED.value,
                "next_task_state": TaskState.RUNNING.value,
            },
        ),
        _build_task_telemetry_event(
            module=module,
            event_type="task.state_changed",
            occurred_at=occurred_at,
            company_id=company_id,
            role=role,
            channel=channel,
            job_id=job_id,
            business_ref_type=business_ref_type,
            business_ref_id=business_ref_id,
            tool_name=tool_name,
            task_state=final_task_state,
            verification_status=final_verification_status,
            required_action_type=(
                RequiredActionType(required_action_type)
                if required_action_type is not None
                else None
            ),
            extra_fields={
                "previous_task_state": TaskState.RUNNING.value,
                "next_task_state": final_task_state.value,
                **(completed_extra_fields or {}),
            },
        ),
    ]


def build_report_generation_telemetry_events(
    *,
    company_id: str,
    role: str,
    channel: str,
    job_id: str,
    business_ref_type: str,
    business_ref_id: str,
    occurred_at: str,
    task_state: str,
    verification_status: str,
    tool_name: str,
    request_source: str,
    operation: str,
    result_ref_id: str | None = None,
    result_ref_type: str = "report_artifact",
    reason_codes: Sequence[str] | None = None,
    error_code: str | None = None,
) -> list[dict[str, object]]:
    final_task_state = TaskState(task_state)
    final_verification_status = VerificationStatus(verification_status)
    normalized_reason_codes = [str(code) for code in reason_codes or ()]

    # report generation 目前没有接入通用 jobs 持久化，这里用统一 builder
    # 显式补齐“queued -> running -> terminal”的最小任务闭环，确保 reporting 模块
    # 的埋点口径能和 OCR/分类/过账链路保持一致，而不会把 artifact 真相源直接混成任务记录。
    events = [
        _build_task_telemetry_event(
            module=REPORTING_MODULE_NAME,
            event_type="task.created",
            occurred_at=occurred_at,
            company_id=company_id,
            role=role,
            channel=channel,
            job_id=job_id,
            business_ref_type=business_ref_type,
            business_ref_id=business_ref_id,
            tool_name=tool_name,
            task_state=TaskState.QUEUED,
            verification_status=VerificationStatus.PENDING,
            extra_fields={
                "job_type": "report_generation",
                "request_source": RequestSource(request_source).value,
                "operation": operation,
            },
        ),
        _build_task_telemetry_event(
            module=REPORTING_MODULE_NAME,
            event_type="task.state_changed",
            occurred_at=occurred_at,
            company_id=company_id,
            role=role,
            channel=channel,
            job_id=job_id,
            business_ref_type=business_ref_type,
            business_ref_id=business_ref_id,
            tool_name=tool_name,
            task_state=TaskState.RUNNING,
            verification_status=VerificationStatus.PENDING,
            extra_fields={
                "previous_task_state": TaskState.QUEUED.value,
                "next_task_state": TaskState.RUNNING.value,
            },
        ),
    ]
    if final_task_state is TaskState.SUCCEEDED:
        events.append(
            _build_task_telemetry_event(
                module=REPORTING_MODULE_NAME,
                event_type="verification.completed",
                occurred_at=occurred_at,
                company_id=company_id,
                role=role,
                channel=channel,
                job_id=job_id,
                business_ref_type=business_ref_type,
                business_ref_id=business_ref_id,
                tool_name=tool_name,
                task_state=final_task_state,
                verification_status=final_verification_status,
                reason_codes=normalized_reason_codes or None,
            )
        )
        if result_ref_id is not None:
            events.append(
                _build_task_telemetry_event(
                    module=REPORTING_MODULE_NAME,
                    event_type="business.result_persisted",
                    occurred_at=occurred_at,
                    company_id=company_id,
                    role=role,
                    channel=channel,
                    job_id=job_id,
                    business_ref_type=business_ref_type,
                    business_ref_id=business_ref_id,
                    tool_name=tool_name,
                    task_state=final_task_state,
                    verification_status=final_verification_status,
                    extra_fields={
                        "result_ref_type": result_ref_type,
                        "result_ref_id": result_ref_id,
                    },
                )
            )
    events.append(
        _build_task_telemetry_event(
            module=REPORTING_MODULE_NAME,
            event_type="task.state_changed",
            occurred_at=occurred_at,
            company_id=company_id,
            role=role,
            channel=channel,
            job_id=job_id,
            business_ref_type=business_ref_type,
            business_ref_id=business_ref_id,
            tool_name=tool_name,
            task_state=final_task_state,
            verification_status=final_verification_status,
            extra_fields={
                "previous_task_state": TaskState.RUNNING.value,
                "next_task_state": final_task_state.value,
                "error_code": error_code,
            },
        )
    )
    return events


def build_ocr_telemetry_events(
    *,
    company_id: str,
    role: str,
    channel: str,
    task_state: str,
    verification_status: str,
    tool_name: str,
    job_id: str,
    business_ref_type: str,
    business_ref_id: str,
    occurred_at: str,
    prompt_id: str | None = None,
    prompt_version: str | None = None,
    prompt_path: str | None = None,
    module_hint: str | None = None,
    prompt_status: str | None = None,
    reason_codes: Sequence[str] | None = None,
    reason_code: str | None = None,
    required_action_type: str | None = None,
    failure_type: str | None = None,
    latency_ms: int | None = None,
    model_version: str | None = None,
    token_in: int | None = None,
    token_out: int | None = None,
    error_code: str | None = None,
    result_ref_type: str | None = None,
    result_ref_id: str | None = None,
    confirmation_status: str | None = None,
    notification_event_type: str | None = None,
    notification_message_version: int | None = None,
    notification_delivery_status: str | None = None,
    notification_delivery_attempt: int | None = None,
    notification_recipient_id: str | None = None,
) -> list[dict[str, object]]:
    return _build_parse_chain_telemetry_events(
        chain_config=_INVOICE_TELEMETRY_CHAIN,
        company_id=company_id,
        role=role,
        channel=channel,
        task_state=task_state,
        verification_status=verification_status,
        tool_name=tool_name,
        job_id=job_id,
        business_ref_type=business_ref_type,
        business_ref_id=business_ref_id,
        occurred_at=occurred_at,
        prompt_id=prompt_id,
        prompt_version=prompt_version,
        prompt_path=prompt_path,
        module_hint=module_hint,
        prompt_status=prompt_status,
        reason_codes=reason_codes,
        reason_code=reason_code,
        required_action_type=required_action_type,
        failure_type=failure_type,
        latency_ms=latency_ms,
        model_version=model_version,
        token_in=token_in,
        token_out=token_out,
        error_code=error_code,
        result_ref_type=result_ref_type,
        result_ref_id=result_ref_id,
        confirmation_status=confirmation_status,
        notification_event_type=notification_event_type,
        notification_message_version=notification_message_version,
        notification_delivery_status=notification_delivery_status,
        notification_delivery_attempt=notification_delivery_attempt,
        notification_recipient_id=notification_recipient_id,
    )


def build_batch_ocr_telemetry_events(
    *,
    company_id: str,
    role: str,
    channel: str,
    job_id: str,
    batch_id: str,
    source_batch_id: str,
    batch_hash: str | None,
    file_count: int,
    success_count: int,
    warn_count: int,
    fail_count: int,
    reason_code: str | None,
    required_action_type: str | None,
    prompt_version: str | None,
    model_version: str | None,
    occurred_at: str,
    partial_processed: bool,
) -> list[dict[str, object]]:
    # 批量 OCR telemetry 只记录运行闭环的结构化摘要，不携带凭证全文、流水明细、
    # raw_values、confirmed_values、token 或 API key。正式业务可信度仍由每个
    # child invoice_ocr 的 checker/confirmed result 决定，telemetry 只用于观测。
    event_type = (
        BATCH_PARTIAL_PROCESSED_EVENT_TYPE
        if partial_processed
        else BATCH_SUMMARY_EVENT_TYPE
    )
    event: dict[str, object] = {
        "event_id": str(uuid4()),
        "event_type": event_type,
        "occurred_at": occurred_at,
        "company_ref": company_id,
        "role": normalize_backend_task_role(role),
        "channel": channel,
        "module": OCR_MODULE_NAME,
        "job_type": "batch_attachment_process",
        "job_id": job_id,
        "batch_id": batch_id,
        "source_batch_id": source_batch_id,
        "file_count": _non_negative_int(file_count),
        "success_count": _non_negative_int(success_count),
        "warn_count": _non_negative_int(warn_count),
        "fail_count": _non_negative_int(fail_count),
        "partial_processed": partial_processed,
    }
    if batch_hash is not None:
        event["batch_hash"] = batch_hash
    if reason_code is not None:
        event["reason_code"] = reason_code
    if required_action_type is not None:
        event["required_action_type"] = required_action_type
    if prompt_version is not None:
        event["prompt_version"] = prompt_version
    if model_version is not None:
        event["model_version"] = model_version
    return [event]


def build_verifier_telemetry_events(
    *,
    company_id: str,
    role: str,
    channel: str,
    tool_name: str,
    job_id: str,
    business_ref_type: str,
    business_ref_id: str,
    occurred_at: str,
    task_state: str,
    verification_status: str,
    provider: str,
    model_version: str,
    model_family: str,
    prompt_id: str,
    prompt_version: str,
    schema_version: str,
    reason_code: str,
    trigger_reason_code: str | None,
    latency_ms: int | None,
    token_in: int | None,
    token_out: int | None,
    evidence_hash: str | None,
    provider_error_code: str | None,
) -> list[dict[str, object]]:
    final_task_state = TaskState(task_state)
    final_verification_status = VerificationStatus(verification_status)
    base_extra: dict[str, object] = {
        "provider": provider,
        "model_version": model_version,
        "model_family": model_family,
        "prompt_id": prompt_id,
        "prompt_version": prompt_version,
        "schema_version": schema_version,
        "trigger_reason_code": trigger_reason_code,
        "evidence_hash": evidence_hash,
    }
    degraded = provider_error_code is not None or reason_code in VERIFIER_FAILURE_REASON_CODES
    if degraded:
        terminal_event_type = "verifier.degraded"
    elif final_verification_status is VerificationStatus.PASS:
        terminal_event_type = "verifier.passed"
    elif final_verification_status is VerificationStatus.WARN:
        terminal_event_type = "verifier.warned"
    else:
        terminal_event_type = "verifier.failed"
    legacy_terminal_event_type = (
        "verifier.failed" if degraded else "verifier.completed"
    )

    # Verifier telemetry 是运行审计，不是业务结果事实源。
    # 这里只记录模型身份、prompt 版本、token/latency 和 reason code，不记录
    # 完整发票图片、聊天正文或未脱敏证据包，避免日志承载财务敏感内容。
    invoked = _build_task_telemetry_event(
            module=OCR_MODULE_NAME,
            event_type="verifier.invoked",
            occurred_at=occurred_at,
            company_id=company_id,
            role=role,
            channel=channel,
            job_id=job_id,
            business_ref_type=business_ref_type,
            business_ref_id=business_ref_id,
            tool_name=tool_name,
            task_state=TaskState.RUNNING,
            verification_status=VerificationStatus.PENDING,
            extra_fields=base_extra,
        )
    requested_alias = _build_task_telemetry_event(
            module=OCR_MODULE_NAME,
            event_type="verifier.requested",
            occurred_at=occurred_at,
            company_id=company_id,
            role=role,
            channel=channel,
            job_id=job_id,
            business_ref_type=business_ref_type,
            business_ref_id=business_ref_id,
            tool_name=tool_name,
            task_state=TaskState.RUNNING,
            verification_status=VerificationStatus.PENDING,
            extra_fields={**base_extra, "compat_alias_of": "verifier.invoked"},
        )
    terminal = _build_task_telemetry_event(
            module=OCR_MODULE_NAME,
            event_type=terminal_event_type,
            occurred_at=occurred_at,
            company_id=company_id,
            role=role,
            channel=channel,
            job_id=job_id,
            business_ref_type=business_ref_type,
            business_ref_id=business_ref_id,
            tool_name=tool_name,
            task_state=final_task_state,
            verification_status=final_verification_status,
            extra_fields={
                **base_extra,
                "reason_code": reason_code,
                "degraded": degraded,
                "latency_ms": latency_ms,
                "token_in": token_in,
                "token_out": token_out,
                "provider_error_code": provider_error_code,
            },
        )
    terminal_alias = _build_task_telemetry_event(
            module=OCR_MODULE_NAME,
            event_type=legacy_terminal_event_type,
            occurred_at=occurred_at,
            company_id=company_id,
            role=role,
            channel=channel,
            job_id=job_id,
            business_ref_type=business_ref_type,
            business_ref_id=business_ref_id,
            tool_name=tool_name,
            task_state=final_task_state,
            verification_status=final_verification_status,
            extra_fields={
                **base_extra,
                "reason_code": reason_code,
                "degraded": degraded,
                "latency_ms": latency_ms,
                "token_in": token_in,
                "token_out": token_out,
                "provider_error_code": provider_error_code,
                "compat_alias_of": terminal_event_type,
            },
        )
    return [invoked, requested_alias, terminal, terminal_alias]


def build_bank_statement_telemetry_events(
    *,
    company_id: str,
    role: str,
    channel: str,
    task_state: str,
    verification_status: str,
    tool_name: str,
    job_id: str,
    business_ref_type: str,
    business_ref_id: str,
    occurred_at: str,
    prompt_id: str | None = None,
    prompt_version: str | None = None,
    prompt_path: str | None = None,
    module_hint: str | None = None,
    prompt_status: str | None = None,
    reason_codes: Sequence[str] | None = None,
    reason_code: str | None = None,
    required_action_type: str | None = None,
    failure_type: str | None = None,
    latency_ms: int | None = None,
    model_version: str | None = None,
    token_in: int | None = None,
    token_out: int | None = None,
    error_code: str | None = None,
    result_ref_type: str | None = None,
    result_ref_id: str | None = None,
    confirmation_status: str | None = None,
    notification_event_type: str | None = None,
    notification_message_version: int | None = None,
    notification_delivery_status: str | None = None,
    notification_delivery_attempt: int | None = None,
    notification_recipient_id: str | None = None,
) -> list[dict[str, object]]:
    return _build_parse_chain_telemetry_events(
        chain_config=_STATEMENT_TELEMETRY_CHAIN,
        company_id=company_id,
        role=role,
        channel=channel,
        task_state=task_state,
        verification_status=verification_status,
        tool_name=tool_name,
        job_id=job_id,
        business_ref_type=business_ref_type,
        business_ref_id=business_ref_id,
        occurred_at=occurred_at,
        prompt_id=prompt_id,
        prompt_version=prompt_version,
        prompt_path=prompt_path,
        module_hint=module_hint,
        prompt_status=prompt_status,
        reason_codes=reason_codes,
        reason_code=reason_code,
        required_action_type=required_action_type,
        failure_type=failure_type,
        latency_ms=latency_ms,
        model_version=model_version,
        token_in=token_in,
        token_out=token_out,
        error_code=error_code,
        result_ref_type=result_ref_type,
        result_ref_id=result_ref_id,
        confirmation_status=confirmation_status,
        notification_event_type=notification_event_type,
        notification_message_version=notification_message_version,
        notification_delivery_status=notification_delivery_status,
        notification_delivery_attempt=notification_delivery_attempt,
        notification_recipient_id=notification_recipient_id,
    )


def build_ocr_action_protection_event(
    *,
    company_id: str,
    role: str,
    channel: str,
    job_id: str,
    business_ref_type: str,
    business_ref_id: str,
    occurred_at: str,
    verification_status: str,
    reason_code: str = "action_protection:superseded_by_newer_version",
) -> dict[str, object]:
    return _build_ocr_telemetry_event(
        event_type="task.state_changed",
        occurred_at=occurred_at,
        company_id=company_id,
        role=role,
        channel=channel,
        job_id=job_id,
        business_ref_type=business_ref_type,
        business_ref_id=business_ref_id,
        tool_name=None,
        task_state=TaskState.EXPIRED,
        verification_status=VerificationStatus(verification_status),
        extra_fields={
            "reason_code": reason_code,
            "previous_task_state": TaskState.REQUIRES_USER_ACTION.value,
            "next_task_state": TaskState.EXPIRED.value,
        },
    )


def _build_parse_chain_telemetry_events(
    *,
    chain_config: ModulePipelineTelemetryConfig,
    company_id: str,
    role: str,
    channel: str,
    task_state: str,
    verification_status: str,
    tool_name: str,
    job_id: str,
    business_ref_type: str,
    business_ref_id: str,
    occurred_at: str,
    prompt_id: str | None = None,
    prompt_version: str | None = None,
    prompt_path: str | None = None,
    module_hint: str | None = None,
    prompt_status: str | None = None,
    reason_codes: Sequence[str] | None = None,
    reason_code: str | None = None,
    required_action_type: str | None = None,
    failure_type: str | None = None,
    latency_ms: int | None = None,
    model_version: str | None = None,
    token_in: int | None = None,
    token_out: int | None = None,
    error_code: str | None = None,
    result_ref_type: str | None = None,
    result_ref_id: str | None = None,
    confirmation_status: str | None = None,
    notification_event_type: str | None = None,
    notification_message_version: int | None = None,
    notification_delivery_status: str | None = None,
    notification_delivery_attempt: int | None = None,
    notification_recipient_id: str | None = None,
) -> list[dict[str, object]]:
    final_task_state = TaskState(task_state)
    final_verification_status = VerificationStatus(verification_status)
    resolved_required_action_type = _resolve_required_action_type(
        task_state=final_task_state,
        verification_status=final_verification_status,
        required_action_type=required_action_type,
    )
    # 中文注释：OCR / 银行流水旧 wrapper 仍负责 OCR 专属 required_action 推断，
    # 但正式事件序列、cost_usd 注入和字段 schema 统一委托给 module pipeline
    # helper，避免 `telemetry.py` 继续承载跨模块新职责。
    events = build_module_pipeline_telemetry_events(
        config=chain_config,
        company_id=company_id,
        role=role,
        channel=channel,
        task_state=final_task_state.value,
        verification_status=final_verification_status.value,
        tool_name=tool_name,
        job_id=job_id,
        business_ref_type=business_ref_type,
        business_ref_id=business_ref_id,
        occurred_at=occurred_at,
        prompt_id=prompt_id,
        prompt_version=prompt_version,
        prompt_path=prompt_path,
        module_hint=module_hint,
        prompt_status=prompt_status,
        reason_codes=reason_codes,
        reason_code=reason_code,
        required_action_type=resolved_required_action_type,
        failure_type=failure_type,
        latency_ms=latency_ms,
        model_version=model_version,
        token_in=token_in,
        token_out=token_out,
        error_code=error_code,
        result_ref_type=result_ref_type,
        result_ref_id=result_ref_id,
        confirmation_status=confirmation_status,
    )
    if notification_event_type is not None:
        events.insert(
            -1,
            _build_ocr_telemetry_event(
                event_type="notification.logged",
                occurred_at=occurred_at,
                company_id=company_id,
                role=role,
                channel=channel,
                job_id=job_id,
                business_ref_type=business_ref_type,
                business_ref_id=business_ref_id,
                tool_name=tool_name,
                task_state=final_task_state,
                verification_status=final_verification_status,
                required_action_type=resolved_required_action_type,
                extra_fields={
                    "notification_event_type": notification_event_type,
                    "notification_message_version": notification_message_version,
                    "notification_delivery_status": notification_delivery_status,
                    "notification_delivery_attempt": notification_delivery_attempt,
                    "notification_recipient_id": notification_recipient_id,
                },
            )
        )
    return events


def build_ocr_prompt_requested_event(
    *,
    company_id: str,
    role: str,
    channel: str,
    tool_name: str,
    job_id: str,
    business_ref_type: str,
    business_ref_id: str,
    occurred_at: str,
    prompt_id: str,
    prompt_version: str,
    prompt_path: str,
    module_hint: str,
) -> dict[str, object]:
    return _build_ocr_telemetry_event(
        event_type="prompt.requested",
        occurred_at=occurred_at,
        company_id=company_id,
        role=role,
        channel=channel,
        job_id=job_id,
        business_ref_type=business_ref_type,
        business_ref_id=business_ref_id,
        tool_name=tool_name,
        task_state=TaskState.RUNNING,
        verification_status=VerificationStatus.PENDING,
        extra_fields={
            "prompt_id": prompt_id,
            "prompt_version": prompt_version,
            "prompt_path": prompt_path,
            "module_hint": module_hint,
        },
    )


def build_ocr_prompt_completed_event(
    *,
    company_id: str,
    role: str,
    channel: str,
    tool_name: str,
    job_id: str,
    business_ref_type: str,
    business_ref_id: str,
    occurred_at: str,
    task_state: str,
    verification_status: str,
    prompt_id: str,
    prompt_version: str,
    prompt_path: str,
    module_hint: str,
    prompt_status: str,
    required_action_type: str | None = None,
    latency_ms: int | None = None,
    model_version: str | None = None,
    token_in: int | None = None,
    token_out: int | None = None,
    reason_code: str | None = None,
    error_code: str | None = None,
    failure_type: str | None = None,
) -> dict[str, object]:
    return _build_ocr_telemetry_event(
        event_type="prompt.completed",
        occurred_at=occurred_at,
        company_id=company_id,
        role=role,
        channel=channel,
        job_id=job_id,
        business_ref_type=business_ref_type,
        business_ref_id=business_ref_id,
        tool_name=tool_name,
        task_state=TaskState(task_state),
        verification_status=VerificationStatus(verification_status),
        required_action_type=(
            RequiredActionType(required_action_type)
            if required_action_type is not None
            else None
        ),
        failure_type=failure_type,
        extra_fields={
            "prompt_id": prompt_id,
            "prompt_version": prompt_version,
            "prompt_path": prompt_path,
            "module_hint": module_hint,
            "prompt_status": prompt_status,
            "latency_ms": latency_ms,
            "model_version": model_version,
            "token_in": token_in,
            "token_out": token_out,
            "reason_code": reason_code,
            "error_code": error_code,
        },
    )


def build_ocr_prompt_reference_log(
    *,
    job_id: str,
    business_ref_type: str,
    business_ref_id: str,
    prompt_id: str,
    prompt_version: str,
    prompt_path: str,
    tool_name: str,
    role: str,
    channel: str,
) -> dict[str, str]:
    return {
        "log_type": "prompt_reference",
        "job_id": job_id,
        "business_ref_type": business_ref_type,
        "business_ref_id": business_ref_id,
        "module": OCR_MODULE_NAME,
        "tool_name": tool_name,
        "role": role,
        "channel": Channel(channel).value,
        "prompt_id": prompt_id,
        "prompt_version": prompt_version,
        "prompt_path": prompt_path,
    }


def build_ocr_task_correlation_log(
    *,
    job_id: str,
    role: str,
    channel: str,
    tool_name: str,
    task_state: str,
    verification_status: str,
    business_ref_type: str,
    business_ref_id: str,
    request_source: str,
    operation: str,
    created_at: str,
    occurred_at: str,
) -> dict[str, str]:
    return {
        "log_type": "task_correlation",
        "job_id": job_id,
        "role": role,
        "channel": Channel(channel).value,
        "module": OCR_MODULE_NAME,
        "tool_name": tool_name,
        "task_state": TaskState(task_state).value,
        "verification_status": VerificationStatus(verification_status).value,
        "business_ref_type": business_ref_type,
        "business_ref_id": business_ref_id,
        "request_source": RequestSource(request_source).value,
        "operation": operation,
        "created_at": created_at,
        "occurred_at": occurred_at,
    }


def _build_ocr_telemetry_event(
    *,
    event_type: str,
    occurred_at: str,
    company_id: str,
    role: str,
    channel: str,
    job_id: str,
    business_ref_type: str,
    business_ref_id: str,
    tool_name: str | None,
    task_state: TaskState,
    verification_status: VerificationStatus,
    required_action_type: RequiredActionType | None = None,
    reason_codes: list[str] | None = None,
    failure_type: str | None = None,
    extra_fields: dict[str, object] | None = None,
) -> dict[str, object]:
    return _build_task_telemetry_event(
        module=OCR_MODULE_NAME,
        event_type=event_type,
        occurred_at=occurred_at,
        company_id=company_id,
        role=role,
        channel=channel,
        job_id=job_id,
        business_ref_type=business_ref_type,
        business_ref_id=business_ref_id,
        tool_name=tool_name,
        task_state=task_state,
        verification_status=verification_status,
        required_action_type=required_action_type,
        reason_codes=reason_codes,
        failure_type=failure_type,
        extra_fields=extra_fields,
    )


def _build_task_telemetry_event(
    *,
    module: str,
    event_type: str,
    occurred_at: str,
    company_id: str,
    role: str,
    channel: str,
    job_id: str,
    business_ref_type: str,
    business_ref_id: str,
    tool_name: str | None,
    task_state: TaskState,
    verification_status: VerificationStatus,
    required_action_type: RequiredActionType | None = None,
    reason_codes: list[str] | None = None,
    failure_type: str | None = None,
    extra_fields: dict[str, object] | None = None,
) -> dict[str, object]:
    return _build_module_task_telemetry_event(
        module=module,
        event_type=event_type,
        occurred_at=occurred_at,
        company_id=company_id,
        role=role,
        channel=channel,
        job_id=job_id,
        business_ref_type=business_ref_type,
        business_ref_id=business_ref_id,
        tool_name=tool_name,
        task_state=task_state,
        verification_status=verification_status,
        required_action_type=required_action_type,
        reason_codes=reason_codes,
        failure_type=failure_type,
        extra_fields=extra_fields,
    )


def _resolve_required_action_type(
    *,
    task_state: TaskState,
    verification_status: VerificationStatus,
    required_action_type: str | None,
) -> RequiredActionType | None:
    if required_action_type is not None:
        return RequiredActionType(required_action_type)
    if task_state is not TaskState.REQUIRES_USER_ACTION:
        return None
    if verification_status is VerificationStatus.WARN:
        return RequiredActionType.CONFIRM_FIELDS
    if verification_status is VerificationStatus.FAIL:
        return RequiredActionType.UPLOAD_MISSING_FILE
    return None
