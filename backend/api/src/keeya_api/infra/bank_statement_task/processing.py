from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import (
    func,
    update,
)
from sqlalchemy.engine import Connection

from keeya_api.application.verifier.sync_gate import (
    evaluate_sync_verifier_gate,
)
from keeya_api.infra.database import get_engine
from keeya_api.infra.job_check_result_store import record_current_version_job_check_result
from keeya_api.infra.prd09_intake_store import create_confirmed_bank_statement_prd09_intake
from keeya_api.infra.structured_logging import structured_log_payload
from keeya_domain import (
    Channel,
    RequiredActionType,
    TaskState,
    VerificationStatus,
)
from keeya_skills.ingestion.currency_normalizer import normalize_bank_statement_rows
from migrations.schema import job_items, jobs

# 本文件由 store facade 行为保持拆分而来，只移动既有实现边界。
# 拆分目标是降低单文件维护成本；不得在这里变更任务状态机、幂等 key、恢复或通知语义。
from .checksum_guard import (
    _fail_bank_statement_job_in_transaction,
    _is_bank_statement_checksum_canonical_owner,
)
from .models import (
    _TERMINAL_TASK_STATES,
    BANK_STATEMENT_ACTION_TTL_HOURS,
    BANK_STATEMENT_BUSINESS_REF_TYPE,
    BANK_STATEMENT_CHECKER_NAME,
    BANK_STATEMENT_CHECKER_RULE_VERSION,
    BANK_STATEMENT_REQUIRED_ROLE,
    BANK_STATEMENT_RESULT_REF_TYPE,
    BankStatementJobRecord,
    BankStatementProcessingDecision,
    BankStatementTaskStoreError,
)
from .persistence import (
    _candidate_snapshot_hash,
    _persist_transactions,
    _prepare_candidate_rows,
    _update_record_payloads,
    _write_formal_result,
)
from .processing_utils import (
    _duplicate_candidates_from_checker_payload,
    _find_cross_file_duplicate_evidence,
    _merge_checker_payload,
    _merge_prompt_runtime_payload,
    _parse_failure_reason,
    _required_action_type_from_checker_payload,
)
from .storage import (
    _insert_audit_log,
    _insert_notification,
    _load_job_item_map,
    _load_job_row,
    _load_record_row,
    _row_to_job_record,
    _upsert_work_item,
)
from .summary_utils import (
    _build_formal_result,
    _formal_result_from_checker,
    _require_bound_bank_account_id,
)
from .value_helpers import (
    _build_deeplink,
    _format_reason_codes,
    _mapping_value,
    _request_source_for_source_channel,
    _utc_now,
)
from .verifier_blocker import (
    VERIFIER_NEXT_ACTION,
    VerifierBlockedJobContext,
    build_blocked_verifier_formal_result,
    build_verifier_block_details,
    upsert_tokenless_verifier_work_item,
    verifier_block_failure_reason,
    verifier_block_reason_code,
    verifier_block_reason_message,
)
from .verifier_evidence import (
    build_bank_statement_verifier_runtime_context,
)

logger = logging.getLogger(__name__)


def apply_bank_statement_processing_decision(
    job: BankStatementJobRecord,
    decision: BankStatementProcessingDecision,
    *,
    source_file_snapshot: Mapping[str, object] | None,
    raw_rows: Sequence[Mapping[str, object]],
    normalized_rows: Sequence[Mapping[str, object]],
    checker_payload: Mapping[str, object],
    prompt_runtime_metadata: Mapping[str, object] | None,
) -> BankStatementJobRecord:
    engine = get_engine()
    now = _utc_now()
    with engine.begin() as connection:
        current_job = _load_job_row(connection, job.job_id)
        if TaskState(current_job["task_state"]) in _TERMINAL_TASK_STATES:
            return _row_to_job_record(current_job)

        record_row = _load_record_row(
            connection,
            company_id=job.company_id,
            source_file_id=job.source_file_id,
        )
        if record_row is None:
            raise BankStatementTaskStoreError(
                f"bank statement parse record missing for job_id={job.job_id}"
            )
        if not _is_bank_statement_checksum_canonical_owner(
            connection,
            company_id=job.company_id,
            source_file_id=job.source_file_id,
            job_id=job.job_id,
        ):
            return _row_to_job_record(
                _fail_bank_statement_job_in_transaction(
                    connection,
                    job=job,
                    reason="checksum_canonical_conflict",
                    now=now,
                )
            )

        item_map = _load_job_item_map(connection, job.job_id)
        bank_account_id = _require_bound_bank_account_id(record_row)
        # 多币种归一化必须发生在 candidate row 准备之前，后续 snapshot、
        # duplicate 检测和正式落 transactions 才会统一消费 EUR 金额。normalizer 只接收
        # skill 已产出的 raw/normalized payload；这里不重跑 parser/checker，也不改变 jobs
        # 状态机或恢复语义。`_prepare_candidate_rows()` 会丢弃未知字段，所以 fallback/error
        # notes 需要在 prepared rows 之后显式合并回最终 candidate JSON，确保
        # bank_statement_parse_records.normalized_rows_json 仍可审计降级汇率来源。
        normalized_candidate_rows = normalize_bank_statement_rows(
            raw_rows=raw_rows,
            normalized_rows=normalized_rows,
        )
        candidate_rows = _preserve_normalization_notes(
            candidate_rows=_prepare_candidate_rows(normalized_candidate_rows),
            normalized_rows=normalized_candidate_rows,
        )
        candidate_snapshot_hash = _candidate_snapshot_hash(candidate_rows)
        logger.debug(
            "bank_statement_processing_decision_received %s",
            structured_log_payload(
                _safe_processing_log_payload(
                    event="decision_received",
                    job=job,
                    verification_status=decision.verification_status.value,
                    required_action_type=(
                        decision.required_action_type.value
                        if decision.required_action_type is not None
                        else None
                    ),
                    raw_row_count=len(raw_rows),
                    normalized_row_count=len(normalized_rows),
                    candidate_row_count=len(candidate_rows),
                    candidate_snapshot_hash=candidate_snapshot_hash,
                    reason_codes=list(decision.reason_codes),
                    failure_type=decision.failure_type,
                )
            ),
        )
        existing_checker_payload = _mapping_value(record_row.get("checker_json"))
        duplicate_candidates = _duplicate_candidates_from_checker_payload(checker_payload)
        duplicate_evidence = _find_cross_file_duplicate_evidence(
            connection,
            company_id=job.company_id,
            source_file_id=job.source_file_id,
            bank_account_id=bank_account_id,
            candidate_rows=candidate_rows,
        )
        authoritative_action_type = _required_action_type_from_checker_payload(checker_payload)
        authoritative_verification_status = decision.verification_status
        if authoritative_action_type is None and duplicate_evidence is not None:
            authoritative_action_type = RequiredActionType.RESOLVE_DUPLICATE
            authoritative_verification_status = VerificationStatus.WARN
        elif authoritative_action_type is RequiredActionType.RESOLVE_DUPLICATE:
            authoritative_verification_status = VerificationStatus.WARN
        elif authoritative_action_type is RequiredActionType.MARK_INVALID:
            authoritative_verification_status = VerificationStatus.FAIL
        authoritative_decision = BankStatementProcessingDecision(
            verification_status=authoritative_verification_status,
            required_action_type=authoritative_action_type,
            checker_message=decision.checker_message,
            reason_codes=decision.reason_codes,
            failure_type=decision.failure_type,
            details=decision.details,
        )
        logger.debug(
            "bank_statement_processing_authoritative_decision %s",
            structured_log_payload(
                _safe_processing_log_payload(
                    event="authoritative_decision",
                    job=job,
                    verification_status=authoritative_decision.verification_status.value,
                    required_action_type=(
                        authoritative_decision.required_action_type.value
                        if authoritative_decision.required_action_type is not None
                        else None
                    ),
                    duplicate_candidate_count=len(duplicate_candidates),
                    has_cross_file_duplicate=duplicate_evidence is not None,
                    reason_codes=list(authoritative_decision.reason_codes),
                )
            ),
        )

        _update_record_payloads(
            connection,
            record_row=record_row,
            source_file_snapshot=source_file_snapshot,
            raw_rows=raw_rows,
            candidate_rows=candidate_rows,
            checker_payload=_merge_checker_payload(
                checker_payload=checker_payload,
                decision=authoritative_decision,
                candidate_snapshot_hash=candidate_snapshot_hash,
                duplicate_candidates=duplicate_candidates,
                duplicate_evidence=duplicate_evidence,
                formal_result=_formal_result_from_checker(existing_checker_payload),
            ),
            prompt_runtime_payload=_merge_prompt_runtime_payload(
                prompt_runtime_payload=prompt_runtime_metadata,
                bank_account_id=bank_account_id,
            ),
            bank_account_id=bank_account_id,
            source_channel=job.source_channel,
            initiator_id=job.initiator_id,
            now=now,
        )
        _record_bank_statement_job_check_result(
            connection,
            job=job,
            decision=authoritative_decision,
            checked_at=now,
        )

        connection.execute(
            update(job_items)
            .where(job_items.c.id == item_map["parse_statement"]["id"])
            .values(
                task_state=TaskState.SUCCEEDED.value,
                finished_at=now,
                lease_owner=None,
                lease_expires_at=None,
                heartbeat_at=now,
                updated_at=now,
            )
        )
        connection.execute(
            update(job_items)
            .where(job_items.c.id == item_map["persist_candidate"]["id"])
            .values(
                task_state=TaskState.SUCCEEDED.value,
                started_at=func.coalesce(job_items.c.started_at, now),
                finished_at=now,
                updated_at=now,
            )
        )

        if authoritative_action_type is not None:
            logger.debug(
                "bank_statement_processing_requires_user_action %s",
                structured_log_payload(
                    _safe_processing_log_payload(
                        event="requires_user_action",
                        job=job,
                        verification_status=authoritative_verification_status.value,
                        required_action_type=authoritative_action_type.value,
                        reason_codes=list(authoritative_decision.reason_codes),
                    )
                ),
            )
            action_token = str(uuid4())
            action_expires_at = now + timedelta(hours=BANK_STATEMENT_ACTION_TTL_HOURS)
            pending_formal_result = _build_formal_result(
                status="pending",
                action_type=authoritative_action_type.value,
                resolution_outcome=None,
                transaction_ids=[],
                persisted_at=None,
                persisted_by=None,
                resolution_payload=None,
                reason_code=(
                    authoritative_decision.reason_codes[0]
                    if authoritative_decision.reason_codes
                    else None
                ),
                action_token=action_token,
            )
            _write_formal_result(
                connection,
                record_row=record_row,
                formal_result=pending_formal_result,
                now=now,
            )
            connection.execute(
                update(job_items)
                .where(job_items.c.id == item_map["run_checker"]["id"])
                .values(
                    task_state=TaskState.REQUIRES_USER_ACTION.value,
                    started_at=func.coalesce(job_items.c.started_at, now),
                    blocked_action_type=authoritative_action_type.value,
                    action_token=action_token,
                    action_expires_at=action_expires_at,
                    updated_at=now,
                )
            )
            connection.execute(
                update(job_items)
                .where(job_items.c.id == item_map["publish_notification"]["id"])
                .values(
                    task_state=TaskState.SUCCEEDED.value,
                    started_at=func.coalesce(job_items.c.started_at, now),
                    finished_at=now,
                    updated_at=now,
                )
            )
            _upsert_work_item(
                connection,
                company_id=job.company_id,
                job_id=job.job_id,
                source_file_id=job.source_file_id,
                summary=authoritative_decision.checker_message,
                required_action_type=authoritative_action_type,
                required_actor_role=BANK_STATEMENT_REQUIRED_ROLE,
                required_actor_ref=job.initiator_id,
                deadline_at=action_expires_at,
                now=now,
            )
            _insert_notification(
                connection,
                job_id=job.job_id,
                company_id=job.company_id,
                recipient_id=job.initiator_id,
                channel=Channel(job.source_channel.value),
                event_type="requires_user_action",
                task_state=TaskState.REQUIRES_USER_ACTION,
                object_type="bank_statement_candidate",
                object_id=job.source_file_id,
                summary=authoritative_decision.checker_message,
                deeplink_url=_build_deeplink(job.job_id),
                deadline_at=action_expires_at,
                next_action=authoritative_action_type.value,
            )
            _insert_audit_log(
                connection,
                company_id=job.company_id,
                actor_id=job.initiator_id,
                actor_role=BANK_STATEMENT_REQUIRED_ROLE,
                action="job.requires_user_action",
                object_type="job",
                object_id=job.job_id,
                request_source=_request_source_for_source_channel(job.source_channel),
                job_id=job.job_id,
                reason=_format_reason_codes(authoritative_decision.reason_codes),
                created_at=now,
            )
            connection.execute(
                update(jobs)
                .where(jobs.c.id == job.job_id)
                .values(
                    task_state=TaskState.REQUIRES_USER_ACTION.value,
                    verification_status=authoritative_verification_status.value,
                    current_job_item_id=item_map["run_checker"]["id"],
                    latest_message=authoritative_decision.checker_message,
                    required_actor_role=BANK_STATEMENT_REQUIRED_ROLE,
                    required_actor_ref=job.initiator_id,
                    deadline_at=action_expires_at,
                    failure_reason=None,
                    finished_at=None,
                    updated_at=now,
                )
            )
            return _row_to_job_record(_load_job_row(connection, job.job_id))

        if authoritative_verification_status in {
            VerificationStatus.PASS,
            VerificationStatus.WARN,
        }:
            # 中文注释：正式 transactions / formal_result=persisted / PRD09 intake
            # 之前必须同步消费 verifier evidence。gate 默认复用当前 checker 结论，
            # 测试和真实 provider 降级均可把 allow_write 收口成 False。
            verifier_gate = evaluate_sync_verifier_gate(
                module_hint="bank_statement",
                operation="bank_statement_intake",
                prompt_id="ocr.parse_bank_statement",
                verdict=authoritative_verification_status,
                reason_codes=authoritative_decision.reason_codes
                or ("bank_statement_verifier_gate",),
                runtime_context=build_bank_statement_verifier_runtime_context(
                    company_id=job.company_id,
                    job_id=job.job_id,
                    source_file_id=job.source_file_id,
                    source_channel=job.source_channel.value,
                    candidate_rows=candidate_rows,
                    formal_result_target="transactions",
                    downstream_intent=("classification", "reconciliation"),
                ),
            )
            logger.debug(
                "bank_statement_processing_verifier_gate %s",
                structured_log_payload(
                    _safe_processing_log_payload(
                        event="verifier_gate",
                        job=job,
                        allow_write=verifier_gate.allow_write,
                        verification_status=verifier_gate.verification_status.value,
                        reason_codes=list(verifier_gate.reason_codes),
                        degraded=verifier_gate.degraded,
                        provider_error_code=verifier_gate.provider_error_code,
                        human_review_required=verifier_gate.human_review_required,
                    )
                ),
            )
            if not verifier_gate.allow_write:
                reason_code = verifier_block_reason_code(verifier_gate)
                reason_message = verifier_block_reason_message(verifier_gate)
                blocker_context = VerifierBlockedJobContext(
                    company_id=job.company_id,
                    job_id=job.job_id,
                    source_file_id=job.source_file_id,
                    initiator_id=job.initiator_id,
                )
                blocker_details = build_verifier_block_details(
                    context=blocker_context,
                    decision=verifier_gate,
                    reason_code=reason_code,
                    reason_message=reason_message,
                )
                # AI 编辑注释：checker 已经 PASS/WARN 但 verifier gate 阻断时，
                # 不能继续伪装成 upload_missing_file。这里创建无 action token 的
                # durable work_item，再让 Pending/Task Detail 承接管理员配置或财务复核；
                # 如果 insert/update 抛错，事务整体回滚，外层 worker 不会误报已进入 Pending。
                work_item_result = upsert_tokenless_verifier_work_item(
                    connection,
                    context=blocker_context,
                    reason_message=reason_message,
                    assignee_role=BANK_STATEMENT_REQUIRED_ROLE,
                    now=now,
                )
                _write_formal_result(
                    connection,
                    record_row=record_row,
                    formal_result=build_blocked_verifier_formal_result(reason_code),
                    now=now,
                )
                record_current_version_job_check_result(
                    connection,
                    job_id=job.job_id,
                    checker_name="verifier_agent:bank_statement_gate",
                    status=verifier_gate.verification_status.value,
                    reason_codes=(reason_code,),
                    summary=reason_message,
                    details=blocker_details,
                    rule_version="verifier_gate.v1",
                    checked_at=now + timedelta(microseconds=1),
                )
                connection.execute(
                    update(job_items)
                    .where(job_items.c.id == item_map["run_checker"]["id"])
                    .values(
                        task_state=TaskState.REQUIRES_USER_ACTION.value,
                        started_at=func.coalesce(job_items.c.started_at, now),
                        blocked_action_type=None,
                        action_token=None,
                        action_expires_at=None,
                        lease_owner=None,
                        lease_expires_at=None,
                        updated_at=now,
                    )
                )
                connection.execute(
                    update(job_items)
                    .where(job_items.c.id == item_map["publish_notification"]["id"])
                    .values(
                        task_state=TaskState.SUCCEEDED.value,
                        started_at=func.coalesce(job_items.c.started_at, now),
                        finished_at=now,
                        lease_owner=None,
                        lease_expires_at=None,
                        updated_at=now,
                    )
                )
                _insert_notification(
                    connection,
                    job_id=job.job_id,
                    company_id=job.company_id,
                    recipient_id=job.initiator_id,
                    channel=Channel(job.source_channel.value),
                    event_type="requires_user_action",
                    task_state=TaskState.REQUIRES_USER_ACTION,
                    object_type="source_file",
                    object_id=job.source_file_id,
                    summary=reason_message,
                    deeplink_url=work_item_result.pending_link,
                    deadline_at=None,
                    next_action=VERIFIER_NEXT_ACTION,
                )
                _insert_audit_log(
                    connection,
                    company_id=job.company_id,
                    actor_id=job.initiator_id,
                    actor_role=BANK_STATEMENT_REQUIRED_ROLE,
                    action="job.requires_user_action",
                    object_type="job",
                    object_id=job.job_id,
                    request_source=_request_source_for_source_channel(job.source_channel),
                    job_id=job.job_id,
                    reason=reason_code,
                    created_at=now,
                )
                connection.execute(
                    update(jobs)
                    .where(jobs.c.id == job.job_id)
                    .values(
                        task_state=TaskState.REQUIRES_USER_ACTION.value,
                        verification_status=verifier_gate.verification_status.value,
                        current_job_item_id=item_map["run_checker"]["id"],
                        latest_message=reason_message,
                        failure_reason=verifier_block_failure_reason(blocker_details),
                        required_actor_role=BANK_STATEMENT_REQUIRED_ROLE,
                        required_actor_ref=job.initiator_id,
                        deadline_at=None,
                        finished_at=None,
                        updated_at=now,
                    )
                )
                return _row_to_job_record(_load_job_row(connection, job.job_id))
            transaction_ids = _persist_transactions(
                connection,
                company_id=job.company_id,
                source_file_id=job.source_file_id,
                bank_account_id=bank_account_id,
                candidate_rows=candidate_rows,
                now=now,
            )
            _write_formal_result(
                connection,
                record_row=record_row,
                formal_result=_build_formal_result(
                    status="persisted",
                    action_type=None,
                    resolution_outcome="auto_persist",
                    transaction_ids=transaction_ids,
                    persisted_at=now,
                    persisted_by=job.initiator_id,
                    resolution_payload=None,
                    reason_code=(
                        authoritative_decision.reason_codes[0]
                        if authoritative_decision.reason_codes
                        else None
                    ),
                    action_token=None,
                ),
                now=now,
            )
            # PASS/普通 WARN 的流水候选行已经正式落 transactions，
            # PRD09 intake 只能以这些持久化 transaction 和 formal_result=persisted
            # 作为下游真相。helper 内部负责 duplicate pending/skip/FAIL 阻断与
            # source 级 classification/reconciliation job 幂等复用。
            prd09_intake_result = create_confirmed_bank_statement_prd09_intake(
                connection,
                company_id=job.company_id,
                source_file_id=job.source_file_id,
                job_id=job.job_id,
            )
            logger.debug(
                "bank_statement_processing_persisted %s",
                structured_log_payload(
                    _safe_processing_log_payload(
                        event="persisted",
                        job=job,
                        verification_status=authoritative_verification_status.value,
                        transaction_count=len(transaction_ids),
                        prd09_accepted=prd09_intake_result.accepted,
                        prd09_reason_code=prd09_intake_result.reason_code,
                        downstream_job_ids=list(prd09_intake_result.downstream_job_ids),
                    )
                ),
            )
            connection.execute(
                update(job_items)
                .where(job_items.c.id == item_map["run_checker"]["id"])
                .values(
                    task_state=TaskState.SUCCEEDED.value,
                    started_at=func.coalesce(job_items.c.started_at, now),
                    finished_at=now,
                    updated_at=now,
                )
            )
            connection.execute(
                update(job_items)
                .where(job_items.c.id == item_map["publish_notification"]["id"])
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
                object_type=BANK_STATEMENT_RESULT_REF_TYPE,
                object_id=job.source_file_id,
                summary=decision.checker_message,
                deeplink_url=_build_deeplink(job.job_id),
                deadline_at=None,
                next_action=None,
            )
            _insert_audit_log(
                connection,
                company_id=job.company_id,
                actor_id=job.initiator_id,
                actor_role=BANK_STATEMENT_REQUIRED_ROLE,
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
                    verification_status=authoritative_verification_status.value,
                    current_job_item_id=item_map["publish_notification"]["id"],
                    latest_message=authoritative_decision.checker_message,
                    required_actor_role=None,
                    required_actor_ref=None,
                    deadline_at=None,
                    failure_reason=None,
                    expired_reason=None,
                    finished_at=now,
                    updated_at=now,
                )
            )
            return _row_to_job_record(_load_job_row(connection, job.job_id))

        failure_reason = _parse_failure_reason(authoritative_decision)
        logger.debug(
            "bank_statement_processing_failed %s",
            structured_log_payload(
                _safe_processing_log_payload(
                    event="failed",
                    job=job,
                    verification_status=authoritative_decision.verification_status.value,
                    reason_codes=list(authoritative_decision.reason_codes),
                    failure_reason=failure_reason,
                )
            ),
        )
        connection.execute(
            update(job_items)
            .where(job_items.c.id == item_map["run_checker"]["id"])
            .values(
                task_state=TaskState.SUCCEEDED.value,
                started_at=func.coalesce(job_items.c.started_at, now),
                finished_at=now,
                updated_at=now,
            )
        )
        connection.execute(
            update(job_items)
            .where(job_items.c.id == item_map["publish_notification"]["id"])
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
            object_type=BANK_STATEMENT_BUSINESS_REF_TYPE,
            object_id=job.source_file_id,
            summary=authoritative_decision.checker_message,
            deeplink_url=_build_deeplink(job.job_id),
            deadline_at=None,
            next_action=None,
        )
        _insert_audit_log(
            connection,
            company_id=job.company_id,
            actor_id=job.initiator_id,
            actor_role=BANK_STATEMENT_REQUIRED_ROLE,
            action="job.failed",
            object_type="job",
            object_id=job.job_id,
            request_source=_request_source_for_source_channel(job.source_channel),
            job_id=job.job_id,
            reason=failure_reason,
            created_at=now,
        )
        connection.execute(
                update(jobs)
                .where(jobs.c.id == job.job_id)
                .values(
                    task_state=TaskState.FAILED.value,
                    verification_status=VerificationStatus.FAIL.value,
                    current_job_item_id=item_map["publish_notification"]["id"],
                    latest_message=authoritative_decision.checker_message,
                    failure_reason=failure_reason,
                    required_actor_role=None,
                    required_actor_ref=None,
                    deadline_at=None,
                finished_at=now,
                updated_at=now,
            )
        )
        return _row_to_job_record(_load_job_row(connection, job.job_id))


def _safe_processing_log_payload(
    *,
    event: str,
    job: BankStatementJobRecord,
    **extra_fields: object,
) -> dict[str, object]:
    # AI 编辑注释：processing 层的 debug 日志只记录“状态、条数、reason code、
    # verifier 结果、下游 intake 结果”等收口信息，不展开候选交易行明细。
    # 这样既能快速判断问题卡在哪个阶段，也不会把整份银行流水内容刷到终端。
    return {
        "event": event,
        "company_id": job.company_id,
        "job_id": job.job_id,
        "source_file_id": job.source_file_id,
        "initiator_id": job.initiator_id,
        "source_channel": job.source_channel.value,
        **extra_fields,
    }


def _preserve_normalization_notes(
    *,
    candidate_rows: Sequence[Mapping[str, object]],
    normalized_rows: Sequence[Mapping[str, object]],
) -> list[dict[str, object]]:
    merged_rows: list[dict[str, object]] = []
    for candidate_row, normalized_row in zip(candidate_rows, normalized_rows, strict=False):
        merged = dict(candidate_row)
        notes = _normalization_notes(normalized_row)
        if notes:
            merged["parsing_notes"] = notes
        error = _normalization_error(normalized_row)
        if error is not None:
            merged["normalization_error"] = error
        merged_rows.append(merged)
    return merged_rows


def _normalization_notes(row: Mapping[str, object]) -> list[str]:
    normalized_value = row.get("normalized_value")
    raw_notes: object = row.get("parsing_notes")
    if raw_notes is None and isinstance(normalized_value, Mapping):
        raw_notes = normalized_value.get("parsing_notes")
    if isinstance(raw_notes, str) and raw_notes != "":
        return [raw_notes]
    if isinstance(raw_notes, Sequence) and not isinstance(raw_notes, str):
        return [str(note) for note in raw_notes if str(note) != ""]
    return []


def _normalization_error(row: Mapping[str, object]) -> str | None:
    normalized_value = row.get("normalized_value")
    raw_error: object = None
    if isinstance(normalized_value, Mapping):
        raw_error = normalized_value.get("normalization_error")
    if raw_error is None:
        raw_error = row.get("normalization_error")
    if isinstance(raw_error, str) and raw_error != "":
        return raw_error
    return None


def _record_bank_statement_job_check_result(
    connection: Connection,
    *,
    job: BankStatementJobRecord,
    decision: BankStatementProcessingDecision,
    checked_at: datetime,
) -> None:
    # 银行流水 store 会在 worker 原始 checker payload 之外叠加重复导入、
    # mark_invalid 等确定性后端判定。`job_check_results` 必须记录最终 authoritative
    # decision，而不是只记录 tool 初始 payload，恢复时才不会把用户待办或正式落库状态
    # 回滚到旧的非权威结论。
    record_current_version_job_check_result(
        connection,
        job_id=job.job_id,
        checker_name=BANK_STATEMENT_CHECKER_NAME,
        status=decision.verification_status.value,
        reason_codes=decision.reason_codes,
        summary=decision.checker_message,
        details={
            "failure_type": decision.failure_type,
            "reason_codes": list(decision.reason_codes),
            "required_action_type": (
                decision.required_action_type.value
                if decision.required_action_type is not None
                else None
            ),
            "source_file_id": job.source_file_id,
            "blocker_surface": (
                "checker"
                if decision.verification_status is not VerificationStatus.PASS
                else None
            ),
            "recommended_action": _recommended_action_for_bank_decision(decision),
            "reason_code": decision.reason_codes[0] if decision.reason_codes else None,
            "reason_message": decision.checker_message,
            **(decision.details or {}),
        },
        rule_version=BANK_STATEMENT_CHECKER_RULE_VERSION,
        checked_at=checked_at,
    )


def _recommended_action_for_bank_decision(
    decision: BankStatementProcessingDecision,
) -> str | None:
    if decision.verification_status is VerificationStatus.PASS:
        return None
    if decision.required_action_type is RequiredActionType.MARK_INVALID:
        return "mark_invalid"
    return "retry_after_fix"
