from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import cast

from keeya_api.application.ingestion_chat_finalizer import finalize_ingestion_chat
from keeya_api.application.ocr import (
    OCR_PROMPT_ID_BY_TOOL_NAME,
    PARSE_INVOICE_TOOL,
)
from keeya_api.application.ocr_runtime import (
    OCR_PARSE_OPERATION,
    build_ocr_runtime_context,
)
from keeya_api.application.ocr_task_envelope import OcrTaskEnvelope, build_ocr_task_envelope
from keeya_api.application.verifier.conflict_resolver import resolve_verifier_conflict
from keeya_api.application.verifier.evidence_builder import build_ocr_verifier_evidence
from keeya_api.application.verifier.models import (
    VerifierAgentResult,
    VerifierAgentRun,
)
from keeya_api.application.verifier.orchestrator import VerifierAgentOrchestrator
from keeya_api.application.verifier.provider_factory import build_default_verifier_runtime
from keeya_api.application.verifier.providers.base import VerifierAgentProvider
from keeya_api.infra.ingestion_pipeline_telemetry import (
    _attach_chat_session_id_from_recent_chat_link,
)
from keeya_api.infra.ocr_prompt_reference import (
    OcrPromptReference,
    OcrPromptRuntime,
    build_ocr_prompt_runtime,
    resolve_ocr_prompt_reference,
)
from keeya_api.infra.ocr_task_store import (
    OcrJobRecord,
    OcrProcessingDecision,
    apply_processing_decision,
    get_next_queued_job,
    mark_job_failed,
    mark_job_running,
)
from keeya_api.infra.source_file_store import (
    SourceFileStoreError,
    load_source_file_for_company,
    read_validated_source_file,
    resolve_storage_path,
)
from keeya_api.infra.telemetry import (
    build_ocr_prompt_reference_log,
    build_ocr_task_correlation_log,
    build_ocr_telemetry_events,
    build_verifier_telemetry_events,
)
from keeya_api.teams.approval_card_bridge import (
    refresh_team_bot_approval_cards_for_source_file,
)
from keeya_api.tool_runtime.dispatcher import dispatch_tool_call
from keeya_contracts.shared import OcrRuntimeContextContract
from keeya_domain import RequiredActionType, SourceChannel, VerificationStatus
from keeya_skills.context import SkillContext
from keeya_skills.ingestion.image_preprocessor import (
    SCANNED_PDF_DETECTED,
    OcrPreprocessingResult,
    preprocess_ocr_file,
)
from keeya_skills.result import SkillResult
from keeya_worker.pipelines.ocr import (
    OcrFailureType,
    OcrRequiredActionType,
    build_ocr_pipeline_summary,
    build_ocr_verification_event_details,
    build_ocr_worker_events,
)

logger = logging.getLogger(__name__)


def process_queued_ocr_job(
    job_id: str | None = None,
    *,
    verifier_provider: VerifierAgentProvider | None = None,
) -> bool:
    queued_job = get_next_queued_job(job_id)
    if queued_job is None:
        return False

    running_job = mark_job_running(queued_job.job_id)
    try:
        runtime_context = build_ocr_runtime_context(
            actor_id=running_job.initiator_id,
            role=_role_for_source_channel(running_job.source_channel),
            channel=running_job.source_channel.value,
            source_channel=running_job.source_channel,
            company_id=running_job.company_id,
            operation=OCR_PARSE_OPERATION,
        )
        prompt_reference = resolve_ocr_prompt_reference(
            OCR_PROMPT_ID_BY_TOOL_NAME[PARSE_INVOICE_TOOL],
            role=runtime_context.role,
            channel=runtime_context.channel.value,
        )
        prompt_runtime = build_ocr_prompt_runtime(
            prompt_reference=prompt_reference,
            runtime_context=runtime_context,
        )
        task_envelope = build_ocr_task_envelope(
            business_ref_id=running_job.source_file_id,
            source_channel=running_job.source_channel,
            operation=OCR_PARSE_OPERATION,
            job_id=running_job.job_id,
            created_at=running_job.created_at,
        )
        preprocessing_result = _preprocess_source_file_for_dispatch(running_job)
        if (
            preprocessing_result is not None
            and preprocessing_result.status == "terminal_error"
        ):
            decision = _decision_from_preprocessing_result(preprocessing_result)
            verifier_run = VerifierAgentRun(
                required=False,
                trigger_reason_code=None,
                result=None,
                evidence_hash=None,
            )
            updated_job = apply_processing_decision(
                running_job,
                decision,
                checker_decision=decision,
            )
            _log_worker_side_effects(
                job=updated_job,
                runtime_context=runtime_context,
                prompt_reference=prompt_reference,
                task_envelope=task_envelope,
                decision=decision,
                verifier_run=verifier_run,
                verifier_result=None,
            )
            _finalize_ocr_ingestion_chat(
                job=updated_job,
                decision=decision,
                skill_payload=None,
            )
            return True

        try:
            skill_result = _dispatch_parse_tool(
                job=running_job,
                runtime_context=runtime_context,
                prompt_runtime=prompt_runtime,
                task_envelope=task_envelope,
                preprocessing_result=preprocessing_result,
            )
        finally:
            _cleanup_preprocessed_output(preprocessing_result)
        checker_decision = _decision_from_skill_result(skill_result)
        verifier_run = _run_ocr_verifier_if_required(
            job=running_job,
            prompt_runtime=prompt_runtime,
            skill_result=skill_result,
            checker_decision=checker_decision,
            provider=verifier_provider,
        )
        decision, verifier_result = _resolve_decision_with_verifier(
            checker_decision,
            verifier_run,
        )
        updated_job = apply_processing_decision(
            running_job,
            decision,
            checker_decision=checker_decision,
            verifier_agent_result=verifier_result,
            verifier_trigger_reason_code=verifier_run.trigger_reason_code,
            verifier_evidence_hash=verifier_run.evidence_hash,
            verifier_primary_model_family_unknown=(
                verifier_run.primary_model_family_unknown
            ),
            raw_values=_payload_mapping(skill_result.payload, "raw_values"),
            normalized_values=_payload_mapping(skill_result.payload, "normalized_values"),
            # 中文注释：parse_invoice_document 的 confirmed_values 是 prompt/provider
            # 兼容字段，不是信任边界。正式确认值只能由 API runtime 在 checker PASS
            # 后从 normalized_values 自动提升，或由 finance desktop 人工确认动作写入。
            confirmed_fields=None,
        )
        _log_worker_side_effects(
            job=updated_job,
            runtime_context=runtime_context,
            prompt_reference=prompt_reference,
            task_envelope=task_envelope,
            decision=decision,
            verifier_run=verifier_run,
            verifier_result=verifier_result,
        )
        _finalize_ocr_ingestion_chat(
            job=updated_job,
            decision=decision,
            skill_payload=skill_result.payload,
        )
        return True
    except Exception as exc:
        failed_job = mark_job_failed(running_job, str(exc))
        _finalize_ocr_ingestion_chat(
            job=failed_job,
            decision=OcrProcessingDecision(
                verification_status=VerificationStatus.FAIL,
                required_action_type=None,
                checker_message=str(exc),
                reason_codes=(exc.__class__.__name__,),
                failure_type="worker_runtime_error",
            ),
            skill_payload=None,
        )
        logger.exception(
            "ocr worker failed %s",
            build_ocr_pipeline_summary(
                failed_job.job_id,
                task_state=failed_job.task_state,
                verification_status=failed_job.verification_status,
            ),
        )
        raise


def _dispatch_parse_tool(
    *,
    job: OcrJobRecord,
    runtime_context: OcrRuntimeContextContract,
    prompt_runtime: OcrPromptRuntime,
    task_envelope: OcrTaskEnvelope,
    preprocessing_result: OcrPreprocessingResult | None,
) -> SkillResult:
    dispatch_arguments: dict[str, object] = {"source_file_id": job.source_file_id}
    preprocessing_metadata: dict[str, object] | None = None
    if (
        preprocessing_result is not None
        and preprocessing_result.status == "ready"
        and preprocessing_result.output_path is not None
    ):
        preprocessing_metadata = preprocessing_result.to_metadata()
        dispatch_arguments["preprocessed_file_path"] = str(preprocessing_result.output_path)
        dispatch_arguments["preprocessing_metadata"] = preprocessing_metadata
        if preprocessing_result.text_content is not None:
            # 中文注释：电子 PDF 文本层只作为本次 parse skill 的内存参数。
            # 不写入 preprocessing_metadata，避免 OCR 原文随 job_check_results 或日志持久化。
            dispatch_arguments["ocr_text"] = preprocessing_result.text_content
        if preprocessing_result.table_content:
            # 中文注释：PDF 表格内容与文本层一样只用于本次同步解析。
            # 不能放入 preprocessing_metadata，否则行项目明细会进入持久化检查结果或日志。
            dispatch_arguments["ocr_tables"] = preprocessing_result.table_content

    # 预处理产物只作为同步 dispatch 内部输入传递。这里保留原始 `source_file_id`
    # 作为审计和业务引用，同时把 PDF 文本层或视觉 OCR 文件路径交给 parse skill。
    metadata: dict[str, object] = {
        "runtime_context": runtime_context.model_dump(mode="json"),
        "source_file_id": job.source_file_id,
        "module_hint": runtime_context.module_hint,
        "prompt_id": prompt_runtime.prompt_id,
        "prompt_version": prompt_runtime.prompt_version,
        "prompt_path": prompt_runtime.prompt_path,
        "prompt_template": prompt_runtime.prompt_text,
        "prompt_layers": prompt_runtime.layers,
        "system_prompt": prompt_runtime.assembled_prompt,
        "task_envelope": task_envelope.to_metadata(),
    }
    if preprocessing_metadata is not None:
        metadata["ocr_preprocessing"] = preprocessing_metadata
    skill_context = SkillContext(
        company_id=job.company_id,
        role=runtime_context.role,
        channel=runtime_context.channel.value,
        locale=runtime_context.locale,
        metadata=metadata,
    )
    return dispatch_tool_call(
        PARSE_INVOICE_TOOL,
        skill_context,
        dispatch_arguments,
    )


def _preprocess_source_file_for_dispatch(
    job: OcrJobRecord,
) -> OcrPreprocessingResult | None:
    # worker 只做 source_file 只读解析和预处理调度。若原始存储对象缺失、
    # checksum 不一致或对象存储暂不可读，不能因为新增预处理破坏历史 OCR 流程，
    # 因此这些运行时读取问题降级为旧 dispatch；确定性文件质量错误由 preprocessor
    # 返回 terminal_error 后在主流程直接收口。
    try:
        source_record = load_source_file_for_company(
            company_id=job.company_id,
            source_file_id=job.source_file_id,
        )
        if source_record is None:
            logger.warning(
                "ocr preprocessing skipped: source file record missing for %s",
                job.source_file_id,
            )
            return None
        read_validated_source_file(source_record)
        source_path = resolve_storage_path(source_record.storage_key)
        return preprocess_ocr_file(
            source_path,
            source_channel=job.source_channel.value,
            mime_type=source_record.mime_type,
            file_size_bytes=source_record.file_size,
        )
    except SourceFileStoreError as exc:
        logger.warning(
            "ocr preprocessing skipped: source file unavailable for %s: %s",
            job.source_file_id,
            exc,
        )
        return None
    except Exception:
        logger.exception(
            "ocr preprocessing skipped after unexpected failure for %s",
            job.source_file_id,
        )
        return None


def _decision_from_preprocessing_result(
    preprocessing_result: OcrPreprocessingResult,
) -> OcrProcessingDecision:
    reason_code = preprocessing_result.error_code or "OCR_PREPROCESSING_FAILED"
    required_action_type = (
        RequiredActionType.MARK_INVALID
        if reason_code == SCANNED_PDF_DETECTED
        else RequiredActionType.UPLOAD_MISSING_FILE
    )
    return OcrProcessingDecision(
        verification_status=VerificationStatus.FAIL,
        required_action_type=required_action_type,
        checker_message=preprocessing_result.message or reason_code,
        reason_codes=(reason_code,),
        failure_type="file_quality",
    )


def _cleanup_preprocessed_output(
    preprocessing_result: OcrPreprocessingResult | None,
) -> None:
    if (
        preprocessing_result is None
        or preprocessing_result.status != "ready"
        or preprocessing_result.output_path is None
        or preprocessing_result.output_path == preprocessing_result.source_path
    ):
        return
    # 预处理临时文件只保证同步 dispatch 调用期间存在。dispatch 返回或抛错后
    # 都要尽力清理，避免 worker 长时间运行时积累财务文件副本；清理失败不覆盖 OCR 原因。
    try:
        preprocessing_result.output_path.unlink(missing_ok=True)
    except OSError:
        logger.warning(
            "failed to cleanup OCR preprocessed temp file %s",
            preprocessing_result.output_path,
        )


def _run_ocr_verifier_if_required(
    *,
    job: OcrJobRecord,
    prompt_runtime: OcrPromptRuntime,
    skill_result: SkillResult,
    checker_decision: OcrProcessingDecision,
    provider: VerifierAgentProvider | None,
) -> VerifierAgentRun:
    evidence = build_ocr_verifier_evidence(
        job_id=job.job_id,
        job_version=job.job_version,
        company_id=job.company_id,
        source_file_id=job.source_file_id,
        source_channel=job.source_channel.value,
        prompt_version=prompt_runtime.prompt_version,
        checker_name="invoice_parse_checker",
        checker_status=checker_decision.verification_status,
        checker_reason_codes=checker_decision.reason_codes,
        checker_summary=checker_decision.checker_message,
        checker_failure_type=checker_decision.failure_type,
        checker_required_action_type=(
            checker_decision.required_action_type.value
            if checker_decision.required_action_type is not None
            else None
        ),
        skill_payload=skill_result.payload,
    )
    # worker 只负责把本次 OCR 运行证据交给 Verifier orchestrator。
    # 显式注入 provider 时用于测试或本地替换；生产路径从 env 解析 profile/provider。
    # 若配置关闭或缺 API key，factory 返回 provider=None，orchestrator 会生成
    # conservative unavailable 结果，不会发起外部网络调用。
    if provider is not None:
        return VerifierAgentOrchestrator(provider=provider).run(evidence)
    profile, runtime_provider = build_default_verifier_runtime()
    return VerifierAgentOrchestrator(profile=profile, provider=runtime_provider).run(evidence)


def _resolve_decision_with_verifier(
    checker_decision: OcrProcessingDecision,
    verifier_run: VerifierAgentRun,
) -> tuple[OcrProcessingDecision, VerifierAgentResult | None]:
    if verifier_run.result is None:
        return checker_decision, None

    resolution = resolve_verifier_conflict(
        checker_status=checker_decision.verification_status,
        checker_reason_codes=checker_decision.reason_codes,
        checker_summary=checker_decision.checker_message,
        checker_required_action_type=(
            checker_decision.required_action_type.value
            if checker_decision.required_action_type is not None
            else None
        ),
        checker_failure_type=checker_decision.failure_type,
        verifier_result=verifier_run.result,
    )
    return (
        OcrProcessingDecision(
            verification_status=resolution.final_status,
            required_action_type=_required_action_from_value(
                resolution.final_required_action_type,
            ),
            checker_message=resolution.final_summary,
            reason_codes=resolution.final_reason_codes,
            failure_type=resolution.final_failure_type,
        ),
        resolution.persisted_verifier_result,
    )


def _required_action_from_value(value: str | None) -> RequiredActionType | None:
    if value is None:
        return None
    try:
        return RequiredActionType(value)
    except ValueError:
        # provider suggested_action 不是任务系统动作枚举。若冲突解析器
        # 要求人工处理但没有可直接映射的动作，统一落到财务确认字段，避免把未知
        # 字符串写进 job_item.blocked_action_type。
        return RequiredActionType.CONFIRM_FIELDS


def _decision_from_skill_result(skill_result: SkillResult) -> OcrProcessingDecision:
    checker = _checker_payload(skill_result.payload)
    verification_status = VerificationStatus(checker.get("verification_status", "FAIL"))
    action_value = checker.get("required_action_type")
    action_type = RequiredActionType(action_value) if isinstance(action_value, str) else None
    failure_type_value = checker.get("failure_type")
    failure_type = str(failure_type_value) if isinstance(failure_type_value, str) else None
    checker_message = str(
        checker.get(
            "checker_message",
            skill_result.payload.get("message", "OCR processing completed"),
        )
    )
    reason_codes_payload = checker.get("reason_codes", ())
    reason_codes: tuple[str, ...]
    if isinstance(reason_codes_payload, Sequence) and not isinstance(
        reason_codes_payload,
        str,
    ):
        reason_codes = tuple(str(code) for code in reason_codes_payload)
    else:
        reason_codes = ()
    return OcrProcessingDecision(
        verification_status=verification_status,
        required_action_type=action_type,
        checker_message=checker_message,
        reason_codes=reason_codes,
        failure_type=failure_type,
    )


def _checker_payload(payload: Mapping[str, object]) -> Mapping[str, object]:
    checker = payload.get("checker")
    if isinstance(checker, Mapping):
        return checker
    return {}


def _payload_mapping(
    payload: Mapping[str, object],
    key: str,
) -> dict[str, object] | None:
    value = payload.get(key)
    if isinstance(value, Mapping):
        return {str(field): field_value for field, field_value in value.items()}
    return None


def _finalize_ocr_ingestion_chat(
    *,
    job: OcrJobRecord,
    decision: OcrProcessingDecision,
    skill_payload: Mapping[str, object] | None,
) -> None:
    # worker 的主事务已经在 store 中完成，这里只同步补 durable chat bridge
    # 消息。finalizer 失败不能让 OCR 任务回滚、重试或覆盖原始 checker/provider 结论。
    checker_payload = _finalizer_payload_from_ocr_decision(
        decision=decision,
        skill_payload=skill_payload,
    )
    try:
        finalize_ingestion_chat(
            job_id=job.job_id,
            job_type="invoice_ocr",
            source_file_id=job.source_file_id,
            terminal_state=job.task_state.value,
            checker_payload=checker_payload,
            latest_message=decision.checker_message,
        )
    except Exception:
        logger.warning(
            "ocr chat finalizer hook failed",
            extra={"job_id": job.job_id, "source_file_id": job.source_file_id},
            exc_info=True,
        )
    if job.source_channel is SourceChannel.TEAM_BOT:
        # 中文注释：
        # Teams 报销草稿的可见状态依赖这次 OCR/checker 的最新结论。chat finalizer
        # 只负责 durable chat bridge，不会自动更新对话里的 Adaptive Card；因此
        # worker 在 OCR 事务完成后，还要额外触发一次“按 source_file_id 回刷原卡”。
        try:
            refresh_team_bot_approval_cards_for_source_file(
                company_id=job.company_id,
                source_file_id=job.source_file_id,
            )
        except Exception:
            logger.warning(
                "ocr teams approval card refresh failed",
                extra={"job_id": job.job_id, "source_file_id": job.source_file_id},
                exc_info=True,
            )


def _finalizer_payload_from_ocr_decision(
    *,
    decision: OcrProcessingDecision,
    skill_payload: Mapping[str, object] | None,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "verification_status": decision.verification_status.value,
        "reason_codes": list(decision.reason_codes),
        "checker_message": decision.checker_message,
    }
    if decision.required_action_type is not None:
        payload["required_action_type"] = decision.required_action_type.value
        payload["follow_up_action"] = "请手动补充或确认后继续"
    if decision.failure_type is not None:
        payload["failure_type"] = decision.failure_type
    if skill_payload is not None:
        raw_values = _payload_mapping(skill_payload, "raw_values")
        normalized_values = _payload_mapping(skill_payload, "normalized_values")
        if raw_values is not None:
            payload["raw_values"] = raw_values
        if normalized_values is not None:
            payload["normalized_values"] = normalized_values
    if (
        decision.required_action_type is None
        and decision.verification_status in {VerificationStatus.PASS, VerificationStatus.WARN}
    ):
        payload["record_count"] = 1
    return payload


def _role_for_source_channel(source_channel: SourceChannel) -> str:
    if source_channel is SourceChannel.DESKTOP:
        return "finance"
    if source_channel is SourceChannel.TEAM_BOT:
        return "employee"
    return "finance"


def _log_worker_side_effects(
    *,
    job: OcrJobRecord,
    runtime_context: OcrRuntimeContextContract,
    prompt_reference: OcrPromptReference,
    task_envelope: OcrTaskEnvelope,
    decision: OcrProcessingDecision,
    verifier_run: VerifierAgentRun,
    verifier_result: VerifierAgentResult | None,
) -> None:
    verification_details = build_ocr_verification_event_details(
        verification_status=decision.verification_status,
        reason_codes=decision.reason_codes,
        required_action_type=(
            cast(OcrRequiredActionType | None, decision.required_action_type.value)
            if decision.required_action_type is not None
            else None
        ),
        failure_type=cast(OcrFailureType | None, decision.failure_type),
    )
    worker_events = build_ocr_worker_events(
        company_ref=job.company_id,
        role=runtime_context.role,
        channel=runtime_context.channel,
        job_id=job.job_id,
        business_ref_type=task_envelope.business_ref_type,
        business_ref_id=task_envelope.business_ref_id,
        started_task_state=job.task_state,
        started_verification_status=VerificationStatus.PENDING,
        verification_task_state=job.task_state,
        verification_details=verification_details,
        completed_task_state=job.task_state,
        completed_verification_status=job.verification_status,
        tool_name=PARSE_INVOICE_TOOL,
        occurred_at=task_envelope.occurred_at,
    )
    for worker_event in worker_events:
        logger.info("ocr_worker_event %s", worker_event)

    telemetry_events = build_ocr_telemetry_events(
        company_id=job.company_id,
        role=runtime_context.role,
        channel=runtime_context.channel.value,
        task_state=job.task_state.value,
        verification_status=job.verification_status.value,
        tool_name=PARSE_INVOICE_TOOL,
        job_id=job.job_id,
        business_ref_type=task_envelope.business_ref_type,
        business_ref_id=task_envelope.business_ref_id,
        occurred_at=task_envelope.occurred_at,
        prompt_id=prompt_reference.prompt_id,
        prompt_version=prompt_reference.prompt_version,
        prompt_path=prompt_reference.path,
        module_hint=runtime_context.module_hint,
        prompt_status="completed",
        reason_codes=decision.reason_codes,
        reason_code=decision.reason_codes[0] if decision.reason_codes else None,
        required_action_type=(
            decision.required_action_type.value
            if decision.required_action_type is not None
            else None
        ),
        failure_type=decision.failure_type,
    )
    telemetry_events = _attach_chat_session_id_from_recent_chat_link(
        telemetry_events,
        company_id=job.company_id,
        source_file_id=job.source_file_id,
        job_id=job.job_id,
    )
    for telemetry_event in telemetry_events:
        logger.info("ocr_telemetry %s", telemetry_event)

    # Verifier telemetry 只记录独立验证运行事实，和 OCR 主链路
    # telemetry 分开输出，避免后续离线 Benchmark 把 primary OCR 模型指标与
    # 第二意见模型指标混在一起统计。
    if verifier_run.required and verifier_result is not None:
        verifier_events = build_verifier_telemetry_events(
            company_id=job.company_id,
            role=runtime_context.role,
            channel=runtime_context.channel.value,
            tool_name=PARSE_INVOICE_TOOL,
            job_id=job.job_id,
            business_ref_type=task_envelope.business_ref_type,
            business_ref_id=task_envelope.business_ref_id,
            occurred_at=task_envelope.occurred_at,
            task_state=job.task_state.value,
            verification_status=verifier_result.status.value,
            provider=verifier_result.provider_name,
            model_version=verifier_result.model,
            model_family=verifier_result.model_family,
            prompt_id=verifier_result.prompt_id,
            prompt_version=verifier_result.prompt_version,
            schema_version=verifier_result.output_schema_version,
            reason_code=verifier_result.reason_code,
            trigger_reason_code=verifier_run.trigger_reason_code,
            latency_ms=verifier_result.latency_ms,
            token_in=verifier_result.token_in,
            token_out=verifier_result.token_out,
            evidence_hash=verifier_run.evidence_hash,
            provider_error_code=verifier_result.provider_error_code,
        )
        for verifier_event in verifier_events:
            logger.info("verifier_telemetry %s", verifier_event)

    logger.info(
        "ocr_task_correlation %s",
        build_ocr_task_correlation_log(
            job_id=job.job_id,
            role=runtime_context.role,
            channel=runtime_context.channel.value,
            tool_name=PARSE_INVOICE_TOOL,
            task_state=job.task_state.value,
            verification_status=job.verification_status.value,
            business_ref_type=task_envelope.business_ref_type,
            business_ref_id=task_envelope.business_ref_id,
            request_source=task_envelope.request_source.value,
            operation=task_envelope.operation,
            created_at=task_envelope.created_at,
            occurred_at=task_envelope.occurred_at,
        ),
    )
    logger.info(
        "ocr_prompt_reference %s",
        build_ocr_prompt_reference_log(
            job_id=job.job_id,
            business_ref_type=task_envelope.business_ref_type,
            business_ref_id=task_envelope.business_ref_id,
            prompt_id=prompt_reference.prompt_id,
            prompt_version=prompt_reference.prompt_version,
            prompt_path=prompt_reference.path,
            tool_name=PARSE_INVOICE_TOOL,
            role=runtime_context.role,
            channel=runtime_context.channel.value,
        ),
    )
