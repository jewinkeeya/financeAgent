from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.engine import Connection

from keeya_api.application.verifier.models import VerifierAgentResult
from keeya_api.application.verifier.sync_gate import evaluate_sync_verifier_gate
from keeya_api.infra.database import get_engine
from keeya_api.infra.job_check_result_store import record_current_version_job_check_result
from keeya_api.infra.ocr_invoice_record_store import (
    upsert_ocr_invoice_record,
)
from keeya_api.infra.prd09_intake_store import (
    project_confirmed_invoice_fields,
    project_invoice_ocr_candidate_fields,
)
from keeya_domain import (
    Channel,
    RequiredActionType,
    TaskState,
    VerificationStatus,
)
from migrations.schema import (  # type: ignore[import-untyped]
    job_items,
    jobs,
)

# 中文注释：本文件由 store facade 行为保持拆分而来，只移动既有实现边界。
# 拆分目标是降低单文件维护成本；不得在这里变更任务状态机、幂等 key、恢复或通知语义。
from .checksum_guard import (
    _is_ocr_checksum_canonical_owner,
)
from .confirmation_promotion import (
    ConfirmedFieldsPromotion,
    promote_confirmed_fields_after_checker_pass,
)
from .models import (
    _TERMINAL_TASK_STATES,
    OCR_BUSINESS_REF_TYPE,
    OCR_CHECKER_NAME,
    OCR_CHECKER_RULE_VERSION,
    OcrJobRecord,
    OcrProcessingDecision,
)
from .recovery import (
    _converge_job_for_mutation,
    _fail_job,
)
from .storage import (
    _insert_audit_log,
    _insert_notification,
    _load_job_item_map,
    _row_to_job_record,
    _upsert_invoice,
)
from .value_helpers import (
    _build_deeplink,
    _format_reason_codes,
    _request_source_for_source_channel,
    _utc_now,
)


def apply_processing_decision(
    job: OcrJobRecord,
    decision: OcrProcessingDecision,
    *,
    checker_decision: OcrProcessingDecision | None = None,
    verifier_agent_result: VerifierAgentResult | None = None,
    verifier_trigger_reason_code: str | None = None,
    verifier_evidence_hash: str | None = None,
    verifier_primary_model_family_unknown: bool = False,
    raw_values: dict[str, Any] | None = None,
    normalized_values: dict[str, Any] | None = None,
    confirmed_fields: dict[str, Any] | None = None,
) -> OcrJobRecord:
    engine = get_engine()
    now = _utc_now()
    with engine.begin() as connection:
        current_job = _converge_job_for_mutation(connection, job_id=job.job_id, now=now)
        current_task_state = TaskState(current_job["task_state"])
        if current_task_state in _TERMINAL_TASK_STATES:
            return _row_to_job_record(current_job)
        if not _is_ocr_checksum_canonical_owner(
            connection,
            company_id=job.company_id,
            source_file_id=job.source_file_id,
            job_id=job.job_id,
        ):
            # 中文注释：并发或历史 source-id dedupe 可能让 later job 已经进入 worker。
            # 在写 invoices / ocr_invoice_records / PRD09 intake / completed notification
            # 前做 canonical owner 守卫；later job 只收口为 failed 冲突表示，不能产出
            # 任何正式 OCR 结果或成功终态消息。
            return _row_to_job_record(
                _fail_job(
                    connection,
                    job_row=current_job,
                    now=now,
                    reason="ocr_checksum_canonical_conflict",
                )
            )

        item_map = _load_job_item_map(connection, job.job_id)
        publish_item_id = item_map["publish_notification"]["id"]
        checker_item_id = item_map["run_checker"]["id"]
        promotion = promote_confirmed_fields_after_checker_pass(
            decision=decision,
            normalized_values=normalized_values,
            now=now,
        )
        verifier_gate_evidence: Mapping[str, object] | None = None
        if promotion.promoted:
            verifier_gate = evaluate_sync_verifier_gate(
                module_hint="ocr",
                operation="invoice_confirmed_value_promotion",
                prompt_id="ocr.confirm_parsed_fields",
                verdict=decision.verification_status,
                reason_codes=decision.reason_codes or ("invoice_auto_confirm_verifier_gate",),
                runtime_context={
                    "company_id": job.company_id,
                    "job_id": job.job_id,
                    "source_file_id": job.source_file_id,
                },
            )
            if not verifier_gate.allow_write:
                promotion = ConfirmedFieldsPromotion(None, None, None, None)
                verifier_gate_evidence = verifier_gate.evidence
                decision = OcrProcessingDecision(
                    verification_status=verifier_gate.verification_status,
                    required_action_type=RequiredActionType.CONFIRM_FIELDS,
                    checker_message=(
                        "invoice verifier blocked automatic confirmed value promotion"
                    ),
                    reason_codes=verifier_gate.reason_codes,
                    failure_type="invoice_auto_confirm_verifier_blocked",
                )

        connection.execute(
            update(job_items)
            .where(job_items.c.id == item_map["parse_document"]["id"])
            .values(
                task_state=TaskState.SUCCEEDED.value,
                finished_at=now,
                lease_owner=None,
                lease_expires_at=None,
                updated_at=now,
            )
        )

        if decision.verification_status is VerificationStatus.FAIL:
            deterministic_checker_decision = checker_decision or decision
            _record_ocr_job_check_result(
                connection,
                job=job,
                checker_decision=deterministic_checker_decision,
                final_decision=decision,
                verifier_agent_result=verifier_agent_result,
                verifier_trigger_reason_code=verifier_trigger_reason_code,
                verifier_evidence_hash=verifier_evidence_hash,
                verifier_primary_model_family_unknown=(
                    verifier_primary_model_family_unknown
                ),
                verifier_gate_evidence=verifier_gate_evidence,
                checked_at=now,
            )
            # 中文注释：OCR 是审批单的证据解析服务，不是独立人工任务入口。
            # checker 判定失败时只留下失败证据和终态通知，审批单确认页负责提示
            # 申请人替换或移除该材料；这里不得创建 invoice、work_item 或 Pending 动作。
            connection.execute(
                update(job_items)
                .where(job_items.c.id == checker_item_id)
                .values(
                    task_state=TaskState.FAILED.value,
                    started_at=func.coalesce(job_items.c.started_at, now),
                    finished_at=now,
                    blocked_action_type=None,
                    action_token=None,
                    action_expires_at=None,
                    lease_owner=None,
                    lease_expires_at=None,
                    last_error=decision.checker_message,
                    updated_at=now,
                )
            )
            connection.execute(
                update(job_items)
                .where(job_items.c.id == item_map["persist_result"]["id"])
                .values(
                    task_state=TaskState.FAILED.value,
                    started_at=func.coalesce(job_items.c.started_at, now),
                    finished_at=now,
                    last_error=decision.checker_message,
                    updated_at=now,
                )
            )
            connection.execute(
                update(job_items)
                .where(job_items.c.id == publish_item_id)
                .values(
                    task_state=TaskState.SUCCEEDED.value,
                    started_at=func.coalesce(job_items.c.started_at, now),
                    finished_at=now,
                    updated_at=now,
                )
            )
            _insert_notification(
                connection,
                job_id=job.job_id,
                company_id=job.company_id,
                recipient_id=job.initiator_id,
                channel=Channel(job.source_channel.value),
                event_type="failed",
                task_state=TaskState.FAILED,
                object_type=OCR_BUSINESS_REF_TYPE,
                object_id=job.source_file_id,
                summary=decision.checker_message,
                required_actor_role=None,
                next_action=None,
                deadline_at=None,
                deeplink_url=_build_deeplink(job.job_id),
            )
            _insert_audit_log(
                connection,
                company_id=job.company_id,
                actor_id=job.initiator_id,
                actor_role=None,
                action="job.failed",
                object_type="job",
                object_id=job.job_id,
                request_source=_request_source_for_source_channel(job.source_channel),
                job_id=job.job_id,
                reason=_format_reason_codes(decision.reason_codes),
                created_at=now,
            )
            connection.execute(
                update(jobs)
                .where(jobs.c.id == job.job_id)
                .values(
                    task_state=TaskState.FAILED.value,
                    verification_status=decision.verification_status.value,
                    current_job_item_id=checker_item_id,
                    latest_message=decision.checker_message,
                    failure_reason=decision.checker_message,
                    required_actor_role=None,
                    required_actor_ref=None,
                    deadline_at=None,
                    finished_at=now,
                    updated_at=now,
                )
            )
            row = connection.execute(
                select(jobs).where(jobs.c.id == job.job_id)
            ).mappings().one()
            return _row_to_job_record(row)

        invoice_id = _upsert_invoice(
            connection,
            company_id=job.company_id,
            source_file_id=job.source_file_id,
            verification_status=decision.verification_status,
            confirmation_status=_confirmation_status_for_decision(decision),
            now=now,
        )
        upsert_ocr_invoice_record(
            connection,
            company_id=job.company_id,
            invoice_id=invoice_id,
            source_file_id=job.source_file_id,
            job_id=job.job_id,
            raw_values=raw_values,
            normalized_values=normalized_values,
            # 中文注释：parse/provider payload 的 confirmed_fields 参数保留兼容签名，
            # 但不再参与自动确认。只有 checker PASS 后由 runtime 从 normalized_values
            # 计算出的 promotion 可以写 confirmed_fields_json。
            confirmed_fields=promotion.confirmed_fields,
            override_by=promotion.override_by,
            override_reason=promotion.override_reason,
            override_at=promotion.override_at,
            now=now,
        )
        project_invoice_ocr_candidate_fields(
            connection,
            company_id=job.company_id,
            source_file_id=job.source_file_id,
            normalized_values=normalized_values,
            now=now,
        )
        if promotion.confirmed_fields is not None:
            project_confirmed_invoice_fields(
                connection,
                company_id=job.company_id,
                source_file_id=job.source_file_id,
                confirmed_fields=promotion.confirmed_fields,
                now=now,
            )
        deterministic_checker_decision = checker_decision or decision
        _record_ocr_job_check_result(
            connection,
            job=job,
            checker_decision=deterministic_checker_decision,
            final_decision=decision,
            verifier_agent_result=verifier_agent_result,
            verifier_trigger_reason_code=verifier_trigger_reason_code,
            verifier_evidence_hash=verifier_evidence_hash,
            verifier_primary_model_family_unknown=verifier_primary_model_family_unknown,
            verifier_gate_evidence=verifier_gate_evidence,
            checked_at=now,
        )

        if _can_complete_without_user_action(decision):
            # 中文注释：OCR PASS 只把凭证推进到 confirmed evidence。
            # PRD09 入流必须等用户基于该 evidence 提交审批且审批到 approved 后，
            # 由 approval_ticket_id 范围触发，避免 source_file 级凭证确认旁路审批。
            connection.execute(
                update(job_items)
                .where(job_items.c.id == checker_item_id)
                .values(
                    task_state=TaskState.SUCCEEDED.value,
                    started_at=func.coalesce(job_items.c.started_at, now),
                    finished_at=now,
                    blocked_action_type=None,
                    updated_at=now,
                )
            )
            connection.execute(
                update(job_items)
                .where(job_items.c.id == item_map["persist_result"]["id"])
                .values(
                    task_state=TaskState.SUCCEEDED.value,
                    started_at=func.coalesce(job_items.c.started_at, now),
                    finished_at=now,
                    updated_at=now,
                )
            )
            connection.execute(
                update(job_items)
                .where(job_items.c.id == publish_item_id)
                .values(
                    task_state=TaskState.SUCCEEDED.value,
                    started_at=func.coalesce(job_items.c.started_at, now),
                    finished_at=now,
                    updated_at=now,
                )
            )
            _insert_notification(
                connection,
                job_id=job.job_id,
                company_id=job.company_id,
                recipient_id=job.initiator_id,
                channel=Channel(job.source_channel.value),
                event_type="completed",
                task_state=TaskState.SUCCEEDED,
                object_type="invoice",
                object_id=invoice_id,
                summary=decision.checker_message,
                required_actor_role=None,
                next_action=None,
                deadline_at=None,
                deeplink_url=_build_deeplink(job.job_id),
            )
            _insert_audit_log(
                connection,
                company_id=job.company_id,
                actor_id=job.initiator_id,
                actor_role=None,
                action="job.completed",
                object_type="job",
                object_id=job.job_id,
                request_source=_request_source_for_source_channel(job.source_channel),
                job_id=job.job_id,
                reason=_format_reason_codes(decision.reason_codes),
                created_at=now,
            )
            connection.execute(
                update(jobs)
                .where(jobs.c.id == job.job_id)
                .values(
                    task_state=TaskState.SUCCEEDED.value,
                    verification_status=decision.verification_status.value,
                    current_job_item_id=publish_item_id,
                    latest_message=decision.checker_message,
                    required_actor_role=None,
                    required_actor_ref=None,
                    finished_at=now,
                    updated_at=now,
                )
            )
        else:
            # 中文注释：WARN 表示“这是一份可进入审批确认页的凭证识别结果，
            # 但其中字段或规则需要申请人在提交审批前确认”。它不是 Pending 任务，
            # 因此 job 以 succeeded + WARN 收口，invoice 保持 pending_review，
            # 由审批单确认页读取 evidence_source_file_ids 后继续确认。
            connection.execute(
                update(job_items)
                .where(job_items.c.id == checker_item_id)
                .values(
                    task_state=TaskState.SUCCEEDED.value,
                    started_at=func.coalesce(job_items.c.started_at, now),
                    finished_at=now,
                    blocked_action_type=None,
                    action_token=None,
                    action_expires_at=None,
                    updated_at=now,
                )
            )
            connection.execute(
                update(job_items)
                .where(job_items.c.id == item_map["persist_result"]["id"])
                .values(
                    task_state=TaskState.SUCCEEDED.value,
                    started_at=func.coalesce(job_items.c.started_at, now),
                    finished_at=now,
                    updated_at=now,
                )
            )
            connection.execute(
                update(job_items)
                .where(job_items.c.id == publish_item_id)
                .values(
                    task_state=TaskState.SUCCEEDED.value,
                    started_at=func.coalesce(job_items.c.started_at, now),
                    finished_at=now,
                    updated_at=now,
                )
            )
            _insert_notification(
                connection,
                job_id=job.job_id,
                company_id=job.company_id,
                recipient_id=job.initiator_id,
                channel=Channel(job.source_channel.value),
                event_type="completed_with_warning",
                task_state=TaskState.SUCCEEDED,
                object_type="invoice",
                object_id=invoice_id,
                summary=decision.checker_message,
                required_actor_role=None,
                next_action=None,
                deadline_at=None,
                deeplink_url=_build_deeplink(job.job_id),
            )
            _insert_audit_log(
                connection,
                company_id=job.company_id,
                actor_id=job.initiator_id,
                actor_role=None,
                action="job.completed",
                object_type="job",
                object_id=job.job_id,
                request_source=_request_source_for_source_channel(job.source_channel),
                job_id=job.job_id,
                reason=_format_reason_codes(decision.reason_codes),
                created_at=now,
            )
            connection.execute(
                update(jobs)
                .where(jobs.c.id == job.job_id)
                .values(
                    task_state=TaskState.SUCCEEDED.value,
                    verification_status=decision.verification_status.value,
                    current_job_item_id=publish_item_id,
                    latest_message=decision.checker_message,
                    required_actor_role=None,
                    required_actor_ref=None,
                    finished_at=now,
                    updated_at=now,
                )
            )

        row = connection.execute(select(jobs).where(jobs.c.id == job.job_id)).mappings().one()
        return _row_to_job_record(row)


def _confirmation_status_for_decision(decision: OcrProcessingDecision) -> str:
    # 中文注释：OCR 结果只服务审批确认。PASS 可直接作为 confirmed 证据；
    # WARN 保留为审批单确认页待确认；FAIL 不创建 invoice，返回 rejected 仅供
    # 防御性调用，避免异常分支把失败误标为可消费凭证。
    if _can_complete_without_user_action(decision):
        return "confirmed"
    if decision.verification_status is VerificationStatus.FAIL:
        return "rejected"
    return "pending_review"


def _can_complete_without_user_action(decision: OcrProcessingDecision) -> bool:
    return (
        decision.verification_status is VerificationStatus.PASS
        and decision.required_action_type is None
    )


def _required_action_for_non_pass(decision: OcrProcessingDecision) -> RequiredActionType:
    if decision.required_action_type is not None:
        return decision.required_action_type
    if decision.verification_status is VerificationStatus.FAIL:
        # 中文注释：异常 checker/verifier payload 可能给出 FAIL 却漏掉 action。
        # runtime 必须 fail closed 到人工动作；非凭证明确走 mark_invalid，其余 FAIL
        # 走补件，避免在 None action 上崩溃或误当成功。
        if any(
            code in {"NON_VOUCHER_DOCUMENT", "non_formal_document"}
            for code in decision.reason_codes
        ):
            return RequiredActionType.MARK_INVALID
        return RequiredActionType.UPLOAD_MISSING_FILE
    # 中文注释：WARN 缺少 action 时保守进入财务确认，保持“不能自动确认”的边界。
    return RequiredActionType.CONFIRM_FIELDS


def _record_ocr_job_check_result(
    connection: Connection,
    *,
    job: OcrJobRecord,
    checker_decision: OcrProcessingDecision,
    final_decision: OcrProcessingDecision,
    verifier_agent_result: VerifierAgentResult | None,
    verifier_trigger_reason_code: str | None,
    verifier_evidence_hash: str | None,
    verifier_primary_model_family_unknown: bool,
    verifier_gate_evidence: Mapping[str, object] | None,
    checked_at: datetime,
) -> None:
    # 中文注释：OCR worker 的 checker 结论此前只回写到 `jobs` 与 `invoices`。
    # PRD 04 的恢复链路需要独立 `job_check_results` 事实源；这里在同一个事务里
    # 追加 checker 行，但不改变 invoice 正式结果和任务状态，避免把验证事实误当作
    # 业务结果重写入口。
    record_current_version_job_check_result(
        connection,
        job_id=job.job_id,
        checker_name=OCR_CHECKER_NAME,
        status=checker_decision.verification_status.value,
        reason_codes=checker_decision.reason_codes,
        summary=checker_decision.checker_message,
        details={
            "failure_type": checker_decision.failure_type,
            "reason_codes": list(checker_decision.reason_codes),
            "required_action_type": (
                checker_decision.required_action_type.value
                if checker_decision.required_action_type is not None
                else None
            ),
            "source_file_id": job.source_file_id,
            "verifier_gate": (
                dict(verifier_gate_evidence) if verifier_gate_evidence is not None else None
            ),
            "blocker_surface": _blocker_surface_for_ocr_decision(
                checker_decision=checker_decision,
                verifier_gate_evidence=verifier_gate_evidence,
            ),
            "recommended_action": _recommended_action_for_ocr_decision(final_decision),
            "reason_code": (
                checker_decision.reason_codes[0] if checker_decision.reason_codes else None
            ),
            "reason_message": checker_decision.checker_message,
        },
        rule_version=OCR_CHECKER_RULE_VERSION,
        checked_at=checked_at,
    )
    if verifier_agent_result is None:
        return

    # 中文注释：恢复逻辑会选择当前 job_version 下最新的 check_result。
    # Verifier 行必须在 deterministic checker 行之后写入，且状态已经由冲突解析器
    # 收口为“不比 checker 更宽松”的值；这里用微秒级 checked_at 顺序只表达同事务内
    # 的验证层次，不参与业务时间计算。
    record_current_version_job_check_result(
        connection,
        job_id=job.job_id,
        checker_name=f"verifier_agent:{verifier_agent_result.profile_name}",
        status=verifier_agent_result.status.value,
        reason_codes=(verifier_agent_result.reason_code,),
        summary=verifier_agent_result.summary,
        details={
            "provider": verifier_agent_result.provider_name,
            "model": verifier_agent_result.model,
            "model_family": verifier_agent_result.model_family,
            "prompt_id": verifier_agent_result.prompt_id,
            "prompt_version": verifier_agent_result.prompt_version,
            "schema_version": verifier_agent_result.output_schema_version,
            "latency_ms": verifier_agent_result.latency_ms,
            "token_in": verifier_agent_result.token_in,
            "token_out": verifier_agent_result.token_out,
            "provider_error_code": verifier_agent_result.provider_error_code,
            "suggested_action": verifier_agent_result.suggested_action,
            "conflict_detected": verifier_agent_result.conflict_detected,
            "evidence_refs": list(verifier_agent_result.evidence_refs),
            "evidence_hash": verifier_evidence_hash,
            "trigger_reason_code": verifier_trigger_reason_code,
            "primary_model_family_unknown": verifier_primary_model_family_unknown,
            "raw_verifier_output": dict(verifier_agent_result.raw_output),
            "resolved_from_checker_status": checker_decision.verification_status.value,
            "final_verification_status": final_decision.verification_status.value,
        },
        rule_version=verifier_agent_result.output_schema_version,
        checked_at=checked_at + timedelta(microseconds=1),
    )


def _blocker_surface_for_ocr_decision(
    *,
    checker_decision: OcrProcessingDecision,
    verifier_gate_evidence: Mapping[str, object] | None,
) -> str | None:
    if verifier_gate_evidence is not None:
        return "verifier"
    if checker_decision.verification_status is VerificationStatus.PASS:
        return None
    return "checker"


def _recommended_action_for_ocr_decision(decision: OcrProcessingDecision) -> str | None:
    if decision.verification_status is VerificationStatus.PASS:
        return None
    action_type = _required_action_for_non_pass(decision)
    if action_type is RequiredActionType.MARK_INVALID:
        return "mark_invalid"
    return "retry_after_fix"


def mark_job_failed(job: OcrJobRecord, reason: str) -> OcrJobRecord:
    engine = get_engine()
    now = _utc_now()
    with engine.begin() as connection:
        current_job = _converge_job_for_mutation(connection, job_id=job.job_id, now=now)
        if TaskState(current_job["task_state"]) in _TERMINAL_TASK_STATES:
            return _row_to_job_record(current_job)

        row = _fail_job(
            connection,
            job_row=current_job,
            now=now,
            reason=reason,
        )
        return _row_to_job_record(row)
