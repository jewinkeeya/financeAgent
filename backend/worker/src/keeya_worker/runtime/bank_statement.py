from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence

from keeya_api.application.bank_statement import (
    BANK_STATEMENT_PARSE_PROMPT_ID,
    BANK_STATEMENT_PARSE_TOOL,
)
from keeya_api.application.ingestion_chat_finalizer import finalize_ingestion_chat
from keeya_api.application.ocr_runtime import (
    BANK_STATEMENT_PARSE_OPERATION,
    build_bank_statement_runtime_context,
)
from keeya_api.auth.policy import normalize_role
from keeya_api.auth.repository import load_user_company_access
from keeya_api.infra.bank_statement_task_store import (
    BankStatementJobRecord,
    BankStatementProcessingDecision,
    apply_bank_statement_processing_decision,
    apply_bank_statement_source_file_blocker,
    get_bank_statement_task_summary,
    get_next_queued_bank_statement_job,
    load_bank_statement_source_snapshot,
    mark_bank_statement_job_failed,
    mark_bank_statement_job_running,
)
from keeya_api.infra.ingestion_pipeline_telemetry import (
    _attach_chat_session_id_from_recent_chat_link,
)
from keeya_api.infra.ocr_prompt_reference import (
    build_ocr_prompt_runtime,
    resolve_ocr_prompt_reference,
)
from keeya_api.infra.structured_logging import structured_log_payload
from keeya_api.infra.telemetry import build_bank_statement_telemetry_events
from keeya_api.tool_runtime.dispatcher import dispatch_tool_call
from keeya_domain import AppRole, RequiredActionType, SourceChannel, TaskState, VerificationStatus
from keeya_skills.context import SkillContext
from keeya_skills.result import SkillResult

logger = logging.getLogger(__name__)
_SUCCESSFUL_SKILL_STATUSES = frozenset({"ok", "succeeded"})
BANK_STATEMENT_ROLE_FORBIDDEN = "BANK_STATEMENT_ROLE_FORBIDDEN"


class BankStatementSourceFileUnavailableError(RuntimeError):
    """worker 无法取得持久化 source_file 快照时的可恢复 storage blocker。"""


def process_queued_bank_statement_job(job_id: str | None = None) -> bool:
    queued_job = get_next_queued_bank_statement_job(job_id)
    if queued_job is None:
        return False

    running_job = mark_bank_statement_job_running(queued_job.job_id)
    logger.debug(
        "bank_statement_worker_job_claimed %s",
        structured_log_payload(
            _safe_worker_log_payload(
                event="job_claimed",
                job=running_job,
                task_state=TaskState.RUNNING.value,
                verification_status=running_job.verification_status.value,
            )
        ),
    )
    try:
        restored_role = _role_for_running_job(running_job)
        if restored_role is None:
            _fail_forbidden_bank_statement_job(running_job)
            return True
        source_file_snapshot = _load_required_source_snapshot(
            company_id=running_job.company_id,
            source_file_id=running_job.source_file_id,
        )
        runtime_context = build_bank_statement_runtime_context(
            actor_id=running_job.initiator_id,
            role=restored_role,
            channel=running_job.source_channel.value,
            source_channel=running_job.source_channel,
            company_id=running_job.company_id,
            operation=BANK_STATEMENT_PARSE_OPERATION,
        )
        prompt_reference = resolve_ocr_prompt_reference(
            BANK_STATEMENT_PARSE_PROMPT_ID,
            role=runtime_context.role,
            channel=runtime_context.channel.value,
        )
        prompt_runtime = build_ocr_prompt_runtime(
            prompt_reference=prompt_reference,
            runtime_context=runtime_context,
        )
        logger.debug(
            "bank_statement_worker_runtime_prepared %s",
            structured_log_payload(
                _safe_worker_runtime_log_payload(
                    job=running_job,
                    runtime_context=runtime_context.model_dump(mode="json"),
                    prompt_runtime=prompt_runtime.prompt_metadata.model_dump(mode="json"),
                    source_file_snapshot=source_file_snapshot,
                )
            ),
        )
        skill_result = _dispatch_parse_tool(
            company_id=running_job.company_id,
            source_file_id=running_job.source_file_id,
            source_file_snapshot=source_file_snapshot,
            runtime_context=runtime_context.model_dump(mode="json"),
            module_hint=runtime_context.module_hint,
            prompt_runtime=prompt_runtime.prompt_metadata.model_dump(mode="json"),
            prompt_id=prompt_runtime.prompt_id,
            prompt_version=prompt_runtime.prompt_version,
            prompt_path=prompt_runtime.prompt_path,
            prompt_template=prompt_runtime.prompt_text,
            prompt_layers=prompt_runtime.layers,
            system_prompt=prompt_runtime.assembled_prompt,
            task_envelope={
                "job_id": running_job.job_id,
                "business_ref_type": "source_file",
                "business_ref_id": running_job.source_file_id,
                "operation": BANK_STATEMENT_PARSE_OPERATION,
                "created_at": running_job.created_at,
            },
            role=runtime_context.role,
            channel=runtime_context.channel.value,
            locale=runtime_context.locale,
        )
        _raise_for_failed_skill_result(skill_result)
        logger.debug(
            "bank_statement_worker_skill_result %s",
            structured_log_payload(
                _safe_worker_skill_result_log_payload(
                    job=running_job,
                    payload=skill_result.payload,
                    status=skill_result.status,
                )
            ),
        )
        decision = _decision_from_skill_result(skill_result)
        # 这里优先消费 tool 回传的 source_file 快照；若 tool 未补充该块，
        # 则回退到任务受理时持久化的 snapshot，保证 worker 在不同 prompt/runtime
        # 版本下仍能拿到同一份原始文件上下文，不会因为字段缺失把候选记录写成不完整状态。
        resolved_source_file_snapshot = (
            _source_file_snapshot(skill_result.payload) or source_file_snapshot
        )
        raw_rows = _payload_sequence(skill_result.payload, "raw_rows")
        normalized_rows = _payload_sequence(skill_result.payload, "normalized_rows")
        checker_payload = _checker_payload(skill_result.payload)
        updated_job = apply_bank_statement_processing_decision(
            running_job,
            decision,
            source_file_snapshot=resolved_source_file_snapshot,
            raw_rows=raw_rows,
            normalized_rows=normalized_rows,
            checker_payload=checker_payload,
            prompt_runtime_metadata=prompt_runtime.prompt_metadata.model_dump(mode="json"),
        )
        logger.debug(
            "bank_statement_worker_job_applied %s",
            structured_log_payload(
                _safe_worker_log_payload(
                    event="job_applied",
                    job=updated_job,
                    task_state=updated_job.task_state.value,
                    verification_status=updated_job.verification_status.value,
                    checker_message=decision.checker_message,
                )
            ),
        )
        _log_bank_statement_worker_telemetry(
            job=updated_job,
            runtime_context=runtime_context.model_dump(mode="json"),
            prompt_id=prompt_runtime.prompt_id,
            prompt_version=prompt_runtime.prompt_version,
            prompt_path=prompt_runtime.prompt_path,
            module_hint=runtime_context.module_hint,
            decision=decision,
        )
        _finalize_bank_statement_ingestion_chat(
            job=updated_job,
            decision=decision,
            checker_payload=checker_payload,
            source_file_snapshot=resolved_source_file_snapshot,
            raw_rows=raw_rows,
            normalized_rows=normalized_rows,
        )
        return True
    except BankStatementSourceFileUnavailableError as exc:
        message = str(exc)
        try:
            updated_job = apply_bank_statement_source_file_blocker(
                running_job,
                message=message,
            )
        except Exception as blocker_exc:
            failure_message = f"复核服务不可用，未写入交易：{blocker_exc}"
            failed_job = mark_bank_statement_job_failed(running_job, failure_message)
            # AI 编辑注释：storage blocker 的 work_item 创建失败时，不能继续
            # 承诺 Pending。这里显式把 running job 收口为 failed，再让聊天
            # finalizer 使用无 required_action 的中性文案，随后抛出给 worker
            # 调度器按失败处理。
            _finalize_bank_statement_ingestion_chat(
                job=failed_job,
                decision=BankStatementProcessingDecision(
                    verification_status=VerificationStatus.FAIL,
                    required_action_type=None,
                    checker_message=failure_message,
                    reason_codes=(blocker_exc.__class__.__name__,),
                    failure_type="source_file_blocker_error",
                ),
                checker_payload={},
                source_file_snapshot=None,
                raw_rows=(),
                normalized_rows=(),
            )
            logger.exception("bank_statement storage blocker failed %s", failed_job.job_id)
            raise
        blocker_decision = BankStatementProcessingDecision(
            verification_status=VerificationStatus.FAIL,
            required_action_type=RequiredActionType.UPLOAD_MISSING_FILE,
            checker_message=message,
            reason_codes=("STORAGE_OBJECT_MISSING",),
            failure_type="source_file_missing",
            details={
                "blocker_surface": "storage",
                "recommended_action": "retry_after_fix",
                "source_file_id": running_job.source_file_id,
                "job_id": running_job.job_id,
            },
        )
        _finalize_bank_statement_ingestion_chat(
            job=updated_job,
            decision=blocker_decision,
            checker_payload={
                "verification_status": VerificationStatus.FAIL.value,
                "required_action_type": RequiredActionType.UPLOAD_MISSING_FILE.value,
                "checker_message": message,
                "reason_codes": ["STORAGE_OBJECT_MISSING"],
                "failure_type": "source_file_missing",
                "blocker_surface": "storage",
                "recommended_action": "retry_after_fix",
                "source_file_id": running_job.source_file_id,
                "job_id": running_job.job_id,
            },
            source_file_snapshot=None,
            raw_rows=(),
            normalized_rows=(),
        )
        return True
    except Exception as exc:
        failed_job = mark_bank_statement_job_failed(running_job, str(exc))
        _finalize_bank_statement_ingestion_chat(
            job=failed_job,
            decision=BankStatementProcessingDecision(
                verification_status=VerificationStatus.FAIL,
                required_action_type=None,
                checker_message=str(exc),
                reason_codes=(exc.__class__.__name__,),
                failure_type="worker_runtime_error",
            ),
            checker_payload={},
            source_file_snapshot=None,
            raw_rows=(),
            normalized_rows=(),
        )
        logger.exception("bank_statement_worker failed %s", failed_job.job_id)
        raise


def _dispatch_parse_tool(
    *,
    company_id: str,
    source_file_id: str,
    source_file_snapshot: Mapping[str, object],
    runtime_context: Mapping[str, object],
    module_hint: str,
    prompt_runtime: Mapping[str, object],
    prompt_id: str,
    prompt_version: str,
    prompt_path: str,
    prompt_template: str,
    prompt_layers: Mapping[str, object],
    system_prompt: str,
    task_envelope: Mapping[str, object],
    role: str,
    channel: str,
    locale: str,
) -> SkillResult:
    skill_context = SkillContext(
        company_id=company_id,
        role=role,
        channel=channel,
        locale=locale,
        metadata={
            "runtime_context": runtime_context,
            "module_hint": module_hint,
            "prompt_id": prompt_id,
            "prompt_version": prompt_version,
            "prompt_path": prompt_path,
            "prompt_runtime": prompt_runtime,
            "prompt_template": prompt_template,
            "prompt_layers": prompt_layers,
            "system_prompt": system_prompt,
            "task_envelope": task_envelope,
            "source_file": source_file_snapshot,
        },
    )
    return dispatch_tool_call(
        BANK_STATEMENT_PARSE_TOOL,
        skill_context,
        {"source_file_id": source_file_id},
    )


def _log_bank_statement_worker_telemetry(
    *,
    job: BankStatementJobRecord,
    runtime_context: Mapping[str, object],
    prompt_id: str,
    prompt_version: str,
    prompt_path: str,
    module_hint: str,
    decision: BankStatementProcessingDecision,
) -> None:
    # 银行流水 worker 过去没有独立 `bank_statement_telemetry` 日志。
    # 这里只补标准观测序列，字段来自任务记录和 prompt runtime；不记录 file_text、
    # 原始 rows、金额、银行账号或聊天正文，也不改变持久化和任务状态主路径。
    telemetry_events = build_bank_statement_telemetry_events(
        company_id=job.company_id,
        role=str(runtime_context["role"]),
        channel=str(runtime_context["channel"]),
        task_state=job.task_state.value,
        verification_status=job.verification_status.value,
        tool_name=BANK_STATEMENT_PARSE_TOOL,
        job_id=job.job_id,
        business_ref_type="source_file",
        business_ref_id=job.source_file_id,
        occurred_at=job.created_at,
        prompt_id=prompt_id,
        prompt_version=prompt_version,
        prompt_path=prompt_path,
        module_hint=module_hint,
        prompt_status="completed",
        reason_codes=decision.reason_codes,
        required_action_type=(
            decision.required_action_type.value
            if decision.required_action_type is not None
            else None
        ),
        failure_type=decision.failure_type,
        result_ref_id=job.job_id if job.task_state is TaskState.SUCCEEDED else None,
    )
    if job.task_state is not TaskState.SUCCEEDED:
        telemetry_events = [
            event
            for event in telemetry_events
            if event["event_type"] != "business.result_persisted"
        ]
    telemetry_events = _attach_chat_session_id_from_recent_chat_link(
        telemetry_events,
        company_id=job.company_id,
        source_file_id=job.source_file_id,
        job_id=job.job_id,
    )
    for telemetry_event in telemetry_events:
        logger.info("bank_statement_telemetry %s", telemetry_event)


def _role_for_source_channel(source_channel: SourceChannel) -> str:
    # 中文注释：source_channel 只能决定 worker 的展示/承接端形态，不能决定
    # 银行流水权限。历史 team_bot 流水任务在进入这里前会按发起人角色二次校验；
    # 允许的 finance/owner 任务统一恢复为 finance runtime。
    if source_channel is SourceChannel.DESKTOP:
        return "finance"
    if source_channel is SourceChannel.TEAM_BOT:
        return "finance"
    raise ValueError(f"unsupported bank statement source channel: {source_channel.value}")


def _role_for_running_job(job: BankStatementJobRecord) -> str | None:
    if job.source_channel is SourceChannel.DESKTOP:
        return "finance"
    if job.source_channel is not SourceChannel.TEAM_BOT:
        return None

    membership = load_user_company_access(
        company_id=job.company_id,
        user_id=job.initiator_id,
    )
    if membership is None:
        return None
    role = normalize_role(str(membership["role"]))
    if role in {AppRole.FINANCE, AppRole.OWNER}:
        return "finance"
    return None


def _fail_forbidden_bank_statement_job(job: BankStatementJobRecord) -> BankStatementJobRecord:
    message = "bank statement parse is only allowed for finance or owner role"
    failed_job = mark_bank_statement_job_failed(job, message)
    # 中文注释：这是历史越权 team_bot 流水任务的 fail-closed 兜底。
    # 不创建 required action、不重试、不调 parser/checker，也不产出交易或 PRD09 intake。
    _finalize_bank_statement_ingestion_chat(
        job=failed_job,
        decision=BankStatementProcessingDecision(
            verification_status=VerificationStatus.FAIL,
            required_action_type=None,
            checker_message=message,
            reason_codes=(BANK_STATEMENT_ROLE_FORBIDDEN,),
            failure_type="permission_forbidden",
        ),
        checker_payload={
            "verification_status": VerificationStatus.FAIL.value,
            "reason_codes": [BANK_STATEMENT_ROLE_FORBIDDEN],
            "checker_message": message,
            "failure_type": "permission_forbidden",
        },
        source_file_snapshot=None,
        raw_rows=(),
        normalized_rows=(),
    )
    return failed_job


def _load_required_source_snapshot(
    *,
    company_id: str,
    source_file_id: str,
) -> dict[str, object]:
    snapshot = load_bank_statement_source_snapshot(
        company_id=company_id,
        source_file_id=source_file_id,
    )
    if snapshot is None:
        raise BankStatementSourceFileUnavailableError(
            f"bank statement source snapshot missing for source_file_id={source_file_id}"
        )

    file_text = snapshot.get("file_text")
    file_name = snapshot.get("file_name")
    if not isinstance(file_text, str) or file_text == "":
        raise BankStatementSourceFileUnavailableError(
            f"bank statement source snapshot missing file_text for source_file_id={source_file_id}"
        )
    if not isinstance(file_name, str) or file_name == "":
        raise BankStatementSourceFileUnavailableError(
            f"bank statement source snapshot missing file_name for source_file_id={source_file_id}"
        )

    normalized = {str(key): value for key, value in snapshot.items()}
    normalized["source_file_id"] = source_file_id
    return normalized


def _raise_for_failed_skill_result(skill_result: SkillResult) -> None:
    if skill_result.status in _SUCCESSFUL_SKILL_STATUSES:
        return
    message = skill_result.payload.get("message")
    if isinstance(message, str) and message != "":
        raise RuntimeError(message)
    raise RuntimeError(f"bank statement parse tool returned status={skill_result.status}")


def _decision_from_skill_result(skill_result: SkillResult) -> BankStatementProcessingDecision:
    checker = _checker_payload(skill_result.payload)
    verification_value = checker.get("verification_status", checker.get("status", "FAIL"))
    checker_message = checker.get(
        "checker_message",
        checker.get(
            "summary",
            skill_result.payload.get("message", "bank statement processing completed"),
        ),
    )
    reason_codes_payload = checker.get("reason_codes", ())
    if isinstance(reason_codes_payload, Sequence) and not isinstance(reason_codes_payload, str):
        reason_codes = tuple(str(code) for code in reason_codes_payload)
    else:
        reason_codes = ()
    failure_type = checker.get("failure_type")
    required_action_type: RequiredActionType | None = None
    if VerificationStatus(str(verification_value)) is VerificationStatus.WARN:
        required_action_type = RequiredActionType.CONFIRM_FIELDS
    return BankStatementProcessingDecision(
        verification_status=VerificationStatus(str(verification_value)),
        required_action_type=required_action_type,
        checker_message=str(checker_message),
        reason_codes=reason_codes,
        failure_type=str(failure_type) if isinstance(failure_type, str) else None,
    )


def _checker_payload(payload: Mapping[str, object]) -> Mapping[str, object]:
    checker = payload.get("checker")
    if isinstance(checker, Mapping):
        return checker
    return {}


def _source_file_snapshot(payload: Mapping[str, object]) -> dict[str, object] | None:
    source_file = payload.get("source_file")
    if isinstance(source_file, Mapping):
        return {str(key): value for key, value in source_file.items()}
    return None


def _safe_worker_log_payload(
    *,
    event: str,
    job: BankStatementJobRecord,
    **extra_fields: object,
) -> dict[str, object]:
    return {
        "event": event,
        "company_id": job.company_id,
        "job_id": job.job_id,
        "source_file_id": job.source_file_id,
        "source_channel": job.source_channel.value,
        "initiator_id": job.initiator_id,
        **extra_fields,
    }


def _safe_worker_runtime_log_payload(
    *,
    job: BankStatementJobRecord,
    runtime_context: Mapping[str, object],
    prompt_runtime: Mapping[str, object],
    source_file_snapshot: Mapping[str, object],
) -> dict[str, object]:
    # AI 编辑注释：worker runtime 的 debug 日志需要说明“这次 job 是用什么上下文和
    # 什么 prompt 版本跑的”，但绝不能把 source_file 正文或 prompt 模板全文写入日志。
    # 因此这里只保留 role/channel/operation、prompt id/version/path，以及文件名、
    # mime_type、是否带文本层等诊断字段，帮助判断是 runtime 构造问题还是解析问题。
    return _safe_worker_log_payload(
        event="runtime_prepared",
        job=job,
        role=str(runtime_context.get("role")),
        channel=str(runtime_context.get("channel")),
        module_hint=str(runtime_context.get("module_hint")),
        operation=str(runtime_context.get("operation")),
        prompt_id=str(prompt_runtime.get("prompt_id")),
        prompt_version=str(prompt_runtime.get("prompt_version")),
        prompt_path=str(prompt_runtime.get("prompt_path")),
        file_name=source_file_snapshot.get("file_name"),
        mime_type=source_file_snapshot.get("mime_type"),
        detected_format=source_file_snapshot.get("detected_format"),
        has_file_text=bool(source_file_snapshot.get("file_text")),
    )


def _safe_worker_skill_result_log_payload(
    *,
    job: BankStatementJobRecord,
    payload: Mapping[str, object],
    status: str,
) -> dict[str, object]:
    checker_payload = _checker_payload(payload)
    source_file_payload = _source_file_snapshot(payload) or {}
    return _safe_worker_log_payload(
        event="skill_result",
        job=job,
        skill_status=status,
        detected_format=source_file_payload.get("detected_format"),
        raw_row_count=len(_payload_sequence(payload, "raw_rows")),
        normalized_row_count=len(_payload_sequence(payload, "normalized_rows")),
        checker_status=checker_payload.get("status")
        or checker_payload.get("verification_status"),
        reason_codes=list(_reason_codes_from_checker_payload(checker_payload)),
        required_action_type=checker_payload.get("required_action_type"),
    )


def _reason_codes_from_checker_payload(checker_payload: Mapping[str, object]) -> tuple[str, ...]:
    value = checker_payload.get("reason_codes")
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        return ()
    return tuple(str(item) for item in value if str(item).strip())


def _payload_sequence(payload: Mapping[str, object], key: str) -> list[dict[str, object]]:
    value = payload.get(key)
    if not isinstance(value, Sequence) or isinstance(value, str):
        return []
    rows: list[dict[str, object]] = []
    for item in value:
        if isinstance(item, Mapping):
            rows.append({str(field): field_value for field, field_value in item.items()})
    return rows


def _finalize_bank_statement_ingestion_chat(
    *,
    job: BankStatementJobRecord,
    decision: BankStatementProcessingDecision,
    checker_payload: Mapping[str, object],
    source_file_snapshot: Mapping[str, object] | None,
    raw_rows: Sequence[Mapping[str, object]],
    normalized_rows: Sequence[Mapping[str, object]],
) -> None:
    # 银行流水 worker 只在任务 store 完成终态更新后补写聊天闭环消息。
    # 这里不重新解析流水、不改 checker schema，也不改变普通通知 dedupe；finalizer
    # 失败只记录 warning，不能阻塞已经完成的 task_state 提交。
    try:
        task_summary = get_bank_statement_task_summary(
            company_id=job.company_id,
            job_id=job.job_id,
        )
        finalizer_payload = _finalizer_payload_from_bank_decision(
            job=job,
            decision=decision,
            checker_payload=checker_payload,
            source_file_snapshot=source_file_snapshot,
            raw_rows=raw_rows,
            normalized_rows=normalized_rows,
        )
        finalize_ingestion_chat(
            job_id=job.job_id,
            job_type="bank_statement_parse",
            source_file_id=job.source_file_id,
            terminal_state=task_summary.task_state.value,
            checker_payload=finalizer_payload,
            latest_message=task_summary.latest_message or decision.checker_message,
        )
    except Exception:
        logger.warning(
            "bank statement chat finalizer hook failed",
            extra={"job_id": job.job_id, "source_file_id": job.source_file_id},
            exc_info=True,
        )


def _finalizer_payload_from_bank_decision(
    *,
    job: BankStatementJobRecord,
    decision: BankStatementProcessingDecision,
    checker_payload: Mapping[str, object],
    source_file_snapshot: Mapping[str, object] | None,
    raw_rows: Sequence[Mapping[str, object]],
    normalized_rows: Sequence[Mapping[str, object]],
) -> dict[str, object]:
    payload: dict[str, object] = {
        "verification_status": job.verification_status.value,
        "reason_codes": list(decision.reason_codes),
        "checker_message": decision.checker_message,
        "record_count": len(normalized_rows) if normalized_rows else len(raw_rows),
    }
    required_action_type = _authoritative_bank_required_action(
        job=job,
        checker_payload=checker_payload,
    )
    if required_action_type is not None:
        payload["required_action_type"] = required_action_type
        payload["follow_up_action"] = "请确认或标记该流水文件后继续"
    if decision.failure_type is not None:
        payload["failure_type"] = decision.failure_type
    if source_file_snapshot is not None:
        file_name = source_file_snapshot.get("file_name")
        if isinstance(file_name, str) and file_name.strip():
            payload["file_name"] = file_name.strip()
    if raw_rows:
        payload["raw_rows"] = [dict(row) for row in raw_rows]
    if normalized_rows:
        payload["normalized_rows"] = [dict(row) for row in normalized_rows]
    return payload


def _authoritative_bank_required_action(
    *,
    job: BankStatementJobRecord,
    checker_payload: Mapping[str, object],
) -> str | None:
    # `apply_bank_statement_processing_decision()` 可能在 store 内根据
    # duplicate evidence 把原本无动作的 checker 结果提升为 requires_user_action。
    # finalizer 必须以 store 提交后的 job/work-item 摘要为准，避免 durable bridge
    # 回写成旧 checker 文案，导致用户看不到 Pending 下一步动作。
    task_summary = get_bank_statement_task_summary(
        company_id=job.company_id,
        job_id=job.job_id,
    )
    if task_summary.required_action_type is not None:
        return task_summary.required_action_type.value
    required_action_type = checker_payload.get("required_action_type")
    if isinstance(required_action_type, str) and required_action_type.strip():
        return required_action_type.strip()
    return None
