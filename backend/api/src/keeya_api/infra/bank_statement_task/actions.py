from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import (
    func,
    select,
    update,
)
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.application.task_action_token_validator import (
    ActionTokenContext,
    ValidationError,
    build_action_token_lifecycle_audit_reason,
    safe_action_token_id,
    validate_action_token,
)
from keeya_api.application.task_state_guard import assert_transition
from keeya_api.application.verifier.sync_gate import (
    evaluate_sync_verifier_gate,
)
from keeya_api.infra.database import get_engine
from keeya_api.infra.job_check_result_store import record_current_version_job_check_result
from keeya_api.infra.prd09_intake_store import create_confirmed_bank_statement_prd09_intake
from keeya_domain import (
    Channel,
    RequiredActionType,
    TaskState,
    VerificationStatus,
)
from keeya_domain.shared import SourceChannel
from migrations.schema import job_items, jobs, work_items  # type: ignore[import-untyped]

# 本文件由 store facade 行为保持拆分而来，只移动既有实现边界。
# 拆分目标是降低单文件维护成本；不得在这里变更任务状态机、幂等 key、恢复或通知语义。
from .checksum_guard import (
    _is_bank_statement_checksum_canonical_owner,
)
from .models import (
    _CONSUMED_ACTION_TOKENS_INPUT_KEY,
    _DUPLICATE_CONTINUE_IMPORT_OUTCOME,
    _DUPLICATE_SKIP_IMPORT_OUTCOME,
    _MARK_INVALID_OUTCOME,
    _TERMINAL_TASK_STATES,
    BANK_STATEMENT_REQUIRED_ROLE,
    BANK_STATEMENT_RESULT_REF_TYPE,
    BankStatementConflictError,
    BankStatementTaskNotFoundError,
    BankStatementTaskSummary,
    ResolvedBankStatementAction,
)
from .persistence import (
    _persist_transactions,
    _write_formal_result,
)
from .processing_utils import (
    _reason_code_for_validation_error,
    _required_action_type_from_checker_payload,
)
from .storage import (
    _close_open_work_items,
    _insert_audit_log,
    _insert_notification,
    _load_company_job_row,
    _load_job_item_map,
    _load_record_row,
)
from .summary import (
    _build_bank_statement_task_summary,
)
from .summary_utils import (
    _build_formal_result,
    _candidate_rows_from_record,
    _candidate_snapshot_hash_from_record,
    _formal_result_from_checker,
    _normalize_resolution_payload,
    _require_bound_bank_account_id,
)
from .value_helpers import (
    _as_utc_datetime,
    _build_deeplink,
    _latest_message_version,
    _mapping_value,
    _optional_string,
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


def resolve_bank_statement_user_decision(
    *,
    company_id: str,
    source_file_id: str,
    job_id: str,
    actor_id: str,
    actor_role: str,
    requested_action_type: RequiredActionType | None,
    legacy_decision: Literal["confirm", "reject"] | None,
    job_version: int,
    message_version: int,
    object_version: str,
    action_token: str,
    action_expires_at: datetime,
    resolution_payload: Mapping[str, object] | None,
) -> BankStatementTaskSummary:
    engine = get_engine()
    now = _utc_now()
    with engine.begin() as connection:
        current_job = _load_company_job_row(
            connection,
            company_id=company_id,
            job_id=job_id,
        )
        if str(current_job["business_ref_id"]) != source_file_id:
            raise BankStatementTaskNotFoundError(
                f"bank statement task not found for company_id={company_id} job_id={job_id}"
            )
        record_row = _load_record_row(
            connection,
            company_id=company_id,
            source_file_id=source_file_id,
        )
        if record_row is None:
            raise BankStatementTaskNotFoundError(
                "bank statement parse record not found for "
                f"company_id={company_id} source_file_id={source_file_id}"
            )

        existing_formal_result = _formal_result_from_checker(
            _mapping_value(record_row["checker_json"])
        )
        item_map = _load_job_item_map(connection, job_id)
        checker_item = item_map["run_checker"]
        current_required_action_type = _required_action_type_from_job_state(
            connection,
            job_id=job_id,
            checker_item=checker_item,
        )
        current_task_state = TaskState(current_job["task_state"])
        if current_task_state in _TERMINAL_TASK_STATES:
            return _resolve_terminal_idempotency_or_raise(
                connection,
                current_job=current_job,
                record_row=record_row,
                submitted_action_type=requested_action_type,
                submitted_legacy_decision=legacy_decision,
                submitted_action_token=action_token,
                submitted_resolution_payload=dict(resolution_payload or {}),
                formal_result=existing_formal_result,
            )

        if current_task_state is not TaskState.REQUIRES_USER_ACTION:
            raise BankStatementConflictError(
                reason_code="action_token_consumed",
                job_id=job_id,
                job_version=int(current_job["job_version"]),
                message_version=_latest_message_version(connection, job_id),
            )

        current_action_token = (
            str(checker_item["action_token"])
            if checker_item["action_token"]
            else None
        )
        current_action_expires_at = _as_utc_datetime(checker_item["action_expires_at"])
        current_object_version = _candidate_snapshot_hash_from_record(record_row)
        if (
            current_action_token is None
            or current_action_expires_at is None
            or current_object_version is None
        ):
            raise BankStatementConflictError(
                reason_code="action_token_consumed",
                job_id=job_id,
                job_version=int(current_job["job_version"]),
                message_version=_latest_message_version(connection, job_id),
            )

        resolved_action = _resolve_requested_user_action(
            requested_action_type=requested_action_type,
            legacy_decision=legacy_decision,
            current_required_action_type=current_required_action_type,
            resolution_payload=resolution_payload,
            checker_payload=_mapping_value(record_row["checker_json"]),
        )
        validation_outcome = validate_action_token(
            submitted=ActionTokenContext(
                action_token=action_token,
                job_version=job_version,
                object_version=object_version,
                actor_role=actor_role,
                expires_at=action_expires_at,
                required_fields=("action_type", "resolution_payload", "resolution_outcome"),
            ),
            current=ActionTokenContext(
                action_token=current_action_token,
                job_version=int(current_job["job_version"]),
                object_version=current_object_version,
                actor_role=BANK_STATEMENT_REQUIRED_ROLE,
                expires_at=current_action_expires_at,
                required_fields=("action_type", "resolution_payload", "resolution_outcome"),
            ),
            now=now,
            actual_input={
                "action_type": resolved_action["action_type"],
                "resolution_payload": resolved_action["resolution_payload"],
                "resolution_outcome": resolved_action["resolution_outcome"],
                _CONSUMED_ACTION_TOKENS_INPUT_KEY: [
                    existing_formal_result["action_token"]
                ]
                if (
                    existing_formal_result.get("action_token")
                    and existing_formal_result.get("action_type") is not None
                    and existing_formal_result.get("status") != "pending"
                )
                else [],
            },
        )
        if not validation_outcome.is_valid:
            error = validation_outcome.error
            assert error is not None
            if error is ValidationError.ACTION_EXPIRED:
                _expire_required_action(
                    connection,
                    current_job=current_job,
                    item_map=item_map,
                    actor_id=actor_id,
                    now=now,
                )
                raise BankStatementConflictError(
                    reason_code="expired",
                    job_id=job_id,
                    job_version=int(current_job["job_version"]),
                    message_version=_latest_message_version(connection, job_id),
                )
            raise BankStatementConflictError(
                reason_code=_reason_code_for_validation_error(error),
                job_id=job_id,
                job_version=int(current_job["job_version"]),
                message_version=_latest_message_version(connection, job_id),
            )

        if not _is_bank_statement_checksum_canonical_owner(
            connection,
            company_id=company_id,
            source_file_id=source_file_id,
            job_id=job_id,
        ):
            # 人工动作可能来自旧 action card 或并发创建出的 later job。
            # 在消费 token、关闭 work_item 或写 transactions/PRD09 前先校验 checksum
            # canonical owner，确保 false-positive continue/skip/mark_invalid 都不能让
            # 非 canonical 同文件任务产生正式副作用。
            raise BankStatementConflictError(
                reason_code="checksum_canonical_conflict",
                job_id=job_id,
                job_version=int(current_job["job_version"]),
                message_version=_latest_message_version(connection, job_id),
            )

        updated_checker_item = connection.execute(
            update(job_items)
            .where(
                job_items.c.id == checker_item["id"],
                job_items.c.task_state == TaskState.REQUIRES_USER_ACTION.value,
                job_items.c.action_token == action_token,
                job_items.c.job_version == job_version,
            )
            .values(
                task_state=TaskState.QUEUED.value,
                blocked_action_type=None,
                action_token=None,
                action_expires_at=None,
                resume_target=None,
                lease_owner=None,
                lease_expires_at=None,
                heartbeat_at=None,
                updated_at=now,
            )
        )
        if updated_checker_item.rowcount != 1:
            refreshed_job = _load_company_job_row(connection, company_id=company_id, job_id=job_id)
            refreshed_record = _load_record_row(
                connection,
                company_id=company_id,
                source_file_id=source_file_id,
            )
            if refreshed_record is None:
                raise BankStatementTaskNotFoundError(
                    "bank statement parse record not found for "
                    f"company_id={company_id} source_file_id={source_file_id}"
                )
            return _resolve_terminal_idempotency_or_raise(
                connection,
                current_job=refreshed_job,
                record_row=refreshed_record,
                submitted_action_type=requested_action_type,
                submitted_legacy_decision=legacy_decision,
                submitted_action_token=action_token,
                submitted_resolution_payload=dict(resolution_payload or {}),
                formal_result=_formal_result_from_checker(
                    _mapping_value(refreshed_record["checker_json"])
                ),
            )

        connection.execute(
            update(jobs)
            .where(jobs.c.id == job_id)
            .values(
                task_state=TaskState.QUEUED.value,
                latest_message="bank statement user decision accepted",
                required_actor_role=None,
                required_actor_ref=None,
                current_job_item_id=checker_item["id"],
                updated_at=now,
            )
        )
        connection.execute(
            update(job_items)
            .where(job_items.c.id == checker_item["id"])
            .values(
                task_state=TaskState.RUNNING.value,
                started_at=func.coalesce(job_items.c.started_at, now),
                attempt_count=job_items.c.attempt_count + 1,
                updated_at=now,
            )
        )
        connection.execute(
            update(jobs)
            .where(jobs.c.id == job_id)
            .values(
                task_state=TaskState.RUNNING.value,
                latest_message="bank statement user decision running",
                current_job_item_id=checker_item["id"],
                updated_at=now,
            )
        )

        publish_item = item_map["publish_notification"]
        bank_account_id = _require_bound_bank_account_id(record_row)
        candidate_rows = _candidate_rows_from_record(record_row)
        _close_open_work_items(connection, job_id=job_id, now=now)

        if (
            resolved_action["action_type"] == RequiredActionType.RESOLVE_DUPLICATE.value
            and resolved_action["resolution_outcome"] == _DUPLICATE_CONTINUE_IMPORT_OUTCOME
        ):
            assert_transition("requires_user_action", "succeeded", has_user_input=True)
            # 中文注释：人工确认继续导入会产生正式 transactions 和 PRD09
            # intake；必须在这些副作用前同步消费 verifier gate。
            verifier_gate = evaluate_sync_verifier_gate(
                module_hint="bank_statement",
                operation="continue_import",
                prompt_id="ocr.parse_bank_statement",
                verdict=VerificationStatus.PASS,
                reason_codes=("duplicate_continue_import_verifier_gate",),
                runtime_context=build_bank_statement_verifier_runtime_context(
                    company_id=company_id,
                    job_id=job_id,
                    source_file_id=source_file_id,
                    source_channel=str(current_job["source_channel"]),
                    candidate_rows=candidate_rows,
                    formal_result_target="transactions",
                    downstream_intent=("classification", "reconciliation"),
                    actor_id=actor_id,
                ),
            )
            if not verifier_gate.allow_write:
                reason_code = verifier_block_reason_code(verifier_gate)
                reason_message = verifier_block_reason_message(verifier_gate)
                blocker_context = VerifierBlockedJobContext(
                    company_id=company_id,
                    job_id=job_id,
                    source_file_id=source_file_id,
                    initiator_id=str(current_job["initiator_id"]),
                )
                blocker_details = build_verifier_block_details(
                    context=blocker_context,
                    decision=verifier_gate,
                    reason_code=reason_code,
                    reason_message=reason_message,
                )
                # AI 编辑注释：人工确认继续导入已经通过 action token 校验，但
                # Verifier/provider 不可用时仍不得写 transactions 或 PRD09 intake。
                # 这里把原 duplicate action 转成 tokenless readonly Pending，由任务详情
                # 承接管理员配置/财务复核，不再把失败误报成普通导入终态。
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
                    job_id=job_id,
                    checker_name="verifier_agent:bank_statement_gate",
                    status=verifier_gate.verification_status.value,
                    reason_codes=(reason_code,),
                    summary=reason_message,
                    details=blocker_details,
                    rule_version="verifier_gate.v1",
                    checked_at=now,
                )
                connection.execute(
                    update(job_items)
                    .where(job_items.c.id == checker_item["id"])
                    .values(
                        task_state=TaskState.REQUIRES_USER_ACTION.value,
                        started_at=func.coalesce(job_items.c.started_at, now),
                        finished_at=None,
                        blocked_action_type=None,
                        action_token=None,
                        action_expires_at=None,
                        last_error=None,
                        lease_owner=None,
                        lease_expires_at=None,
                        updated_at=now,
                    )
                )
                connection.execute(
                    update(job_items)
                    .where(job_items.c.id == publish_item["id"])
                    .values(
                        task_state=TaskState.SUCCEEDED.value,
                        started_at=func.coalesce(job_items.c.started_at, now),
                        finished_at=now,
                        last_error=None,
                        lease_owner=None,
                        lease_expires_at=None,
                        updated_at=now,
                    )
                )
                _insert_notification(
                    connection,
                    job_id=job_id,
                    company_id=company_id,
                    recipient_id=str(current_job["initiator_id"]),
                    channel=Channel(current_job["source_channel"]),
                    event_type="requires_user_action",
                    task_state=TaskState.REQUIRES_USER_ACTION,
                    object_type="source_file",
                    object_id=source_file_id,
                    summary=reason_message,
                    deeplink_url=work_item_result.pending_link,
                    deadline_at=None,
                    next_action=VERIFIER_NEXT_ACTION,
                )
                _insert_audit_log(
                    connection,
                    company_id=company_id,
                    actor_id=actor_id,
                    actor_role=actor_role,
                    action="job.requires_user_action",
                    object_type="job",
                    object_id=job_id,
                    request_source=_request_source_for_source_channel(
                        SourceChannel(current_job["source_channel"])
                    ),
                    job_id=job_id,
                    reason=reason_code,
                    created_at=now,
                )
                connection.execute(
                    update(jobs)
                    .where(jobs.c.id == job_id)
                    .values(
                        task_state=TaskState.REQUIRES_USER_ACTION.value,
                        verification_status=verifier_gate.verification_status.value,
                        latest_message=reason_message,
                        failure_reason=verifier_block_failure_reason(blocker_details),
                        current_job_item_id=checker_item["id"],
                        required_actor_role=BANK_STATEMENT_REQUIRED_ROLE,
                        required_actor_ref=str(current_job["initiator_id"]),
                        deadline_at=None,
                        finished_at=None,
                        updated_at=now,
                    )
                )
                return _build_bank_statement_task_summary(
                    connection,
                    _load_company_job_row(connection, company_id=company_id, job_id=job_id),
                )
            transaction_ids = _persist_transactions(
                connection,
                company_id=company_id,
                source_file_id=source_file_id,
                bank_account_id=bank_account_id,
                candidate_rows=candidate_rows,
                now=now,
            )
            _write_formal_result(
                connection,
                record_row=record_row,
                formal_result=_build_formal_result(
                    status="persisted",
                    action_type=RequiredActionType.RESOLVE_DUPLICATE.value,
                    resolution_outcome=_DUPLICATE_CONTINUE_IMPORT_OUTCOME,
                    transaction_ids=transaction_ids,
                    persisted_at=now,
                    persisted_by=actor_id,
                    resolution_payload=resolved_action["resolution_payload"],
                    reason_code="duplicate_false_positive",
                    action_token=safe_action_token_id(action_token),
                ),
                now=now,
            )
            # duplicate continue 只有在人工确认“不是重复”并完成
            # transactions 持久化后才允许进入 PRD09。重复提交同一 action token
            # 会在前置幂等分支返回既有 summary，不会再次创建 source-intake job。
            create_confirmed_bank_statement_prd09_intake(
                connection,
                company_id=company_id,
                source_file_id=source_file_id,
                job_id=job_id,
            )
            _insert_action_token_consumed_audit_log(
                connection,
                company_id=company_id,
                actor_id=actor_id,
                actor_role=actor_role,
                current_job=current_job,
                checker_item=checker_item,
                message_version=_latest_message_version(connection, job_id),
                object_version=current_object_version,
                action_type=str(resolved_action["action_type"]),
                resolution_payload=resolved_action["resolution_payload"],
                now=now,
            )
            connection.execute(
                update(job_items)
                .where(job_items.c.id == checker_item["id"])
                .values(
                    task_state=TaskState.SUCCEEDED.value,
                    finished_at=now,
                    updated_at=now,
                )
            )
            connection.execute(
                update(job_items)
                .where(job_items.c.id == publish_item["id"])
                .values(
                    task_state=TaskState.SUCCEEDED.value,
                    started_at=func.coalesce(job_items.c.started_at, now),
                    finished_at=now,
                    updated_at=now,
                )
            )
            _insert_notification(
                connection,
                job_id=job_id,
                company_id=company_id,
                recipient_id=str(current_job["initiator_id"]),
                channel=Channel(current_job["source_channel"]),
                event_type="completed",
                task_state=TaskState.SUCCEEDED,
                object_type=BANK_STATEMENT_RESULT_REF_TYPE,
                object_id=source_file_id,
                summary="bank statement duplicate warning cleared and import continued",
                deeplink_url=_build_deeplink(job_id),
                deadline_at=None,
                next_action=None,
            )
            _insert_audit_log(
                connection,
                company_id=company_id,
                actor_id=actor_id,
                actor_role=actor_role,
                action="bank_statement.resolve_duplicate",
                object_type="job",
                object_id=job_id,
                request_source=_request_source_for_source_channel(
                    SourceChannel(current_job["source_channel"])
                ),
                job_id=job_id,
                reason=json.dumps(
                    resolved_action["resolution_payload"],
                    ensure_ascii=True,
                    sort_keys=True,
                ),
                created_at=now,
            )
            connection.execute(
                update(jobs)
                .where(jobs.c.id == job_id)
                .values(
                    task_state=TaskState.SUCCEEDED.value,
                    verification_status=VerificationStatus.PASS.value,
                    latest_message="bank statement duplicate warning cleared and import continued",
                    current_job_item_id=publish_item["id"],
                    failure_reason=None,
                    expired_reason=None,
                    required_actor_role=None,
                    required_actor_ref=None,
                    deadline_at=None,
                    finished_at=now,
                    updated_at=now,
                )
            )
            return _build_bank_statement_task_summary(
                connection,
                _load_company_job_row(connection, company_id=company_id, job_id=job_id),
            )

        if (
            resolved_action["action_type"] == RequiredActionType.RESOLVE_DUPLICATE.value
            and resolved_action["resolution_outcome"] == _DUPLICATE_SKIP_IMPORT_OUTCOME
        ):
            _write_formal_result(
                connection,
                record_row=record_row,
                formal_result=_build_formal_result(
                    status="duplicate_skipped",
                    action_type=RequiredActionType.RESOLVE_DUPLICATE.value,
                    resolution_outcome=_DUPLICATE_SKIP_IMPORT_OUTCOME,
                    transaction_ids=[],
                    persisted_at=now,
                    persisted_by=actor_id,
                    resolution_payload=resolved_action["resolution_payload"],
                    reason_code="duplicate_confirmed_skip_import",
                    action_token=safe_action_token_id(action_token),
                ),
                now=now,
            )
            _insert_action_token_consumed_audit_log(
                connection,
                company_id=company_id,
                actor_id=actor_id,
                actor_role=actor_role,
                current_job=current_job,
                checker_item=checker_item,
                message_version=_latest_message_version(connection, job_id),
                object_version=current_object_version,
                action_type=str(resolved_action["action_type"]),
                resolution_payload=resolved_action["resolution_payload"],
                now=now,
            )
            connection.execute(
                update(job_items)
                .where(job_items.c.id == checker_item["id"])
                .values(
                    task_state=TaskState.SUCCEEDED.value,
                    finished_at=now,
                    updated_at=now,
                )
            )
            connection.execute(
                update(job_items)
                .where(job_items.c.id == publish_item["id"])
                .values(
                    task_state=TaskState.SUCCEEDED.value,
                    started_at=func.coalesce(job_items.c.started_at, now),
                    finished_at=now,
                    updated_at=now,
                )
            )
            _insert_notification(
                connection,
                job_id=job_id,
                company_id=company_id,
                recipient_id=str(current_job["initiator_id"]),
                channel=Channel(current_job["source_channel"]),
                event_type="completed",
                task_state=TaskState.SUCCEEDED,
                object_type="bank_statement_candidate",
                object_id=source_file_id,
                summary="bank statement duplicate confirmed and import skipped",
                deeplink_url=_build_deeplink(job_id),
                deadline_at=None,
                next_action=None,
            )
            _insert_audit_log(
                connection,
                company_id=company_id,
                actor_id=actor_id,
                actor_role=actor_role,
                action="bank_statement.resolve_duplicate",
                object_type="job",
                object_id=job_id,
                request_source=_request_source_for_source_channel(
                    SourceChannel(current_job["source_channel"])
                ),
                job_id=job_id,
                reason=json.dumps(
                    resolved_action["resolution_payload"],
                    ensure_ascii=True,
                    sort_keys=True,
                ),
                created_at=now,
            )
            connection.execute(
                update(jobs)
                .where(jobs.c.id == job_id)
                .values(
                    task_state=TaskState.SUCCEEDED.value,
                    verification_status=VerificationStatus.WARN.value,
                    latest_message="bank statement duplicate confirmed and import skipped",
                    current_job_item_id=publish_item["id"],
                    failure_reason=None,
                    expired_reason=None,
                    required_actor_role=None,
                    required_actor_ref=None,
                    deadline_at=None,
                    finished_at=now,
                    updated_at=now,
                )
            )
            return _build_bank_statement_task_summary(
                connection,
                _load_company_job_row(connection, company_id=company_id, job_id=job_id),
            )

        _write_formal_result(
            connection,
            record_row=record_row,
            formal_result=_build_formal_result(
                status="invalidated",
                action_type=RequiredActionType.MARK_INVALID.value,
                resolution_outcome=_MARK_INVALID_OUTCOME,
                transaction_ids=[],
                persisted_at=now,
                persisted_by=actor_id,
                resolution_payload=resolved_action["resolution_payload"],
                reason_code=str(
                    resolved_action["resolution_payload"].get("invalid_reason_code")
                    or "mark_invalid"
                ),
                action_token=safe_action_token_id(action_token),
            ),
            now=now,
        )
        _insert_action_token_consumed_audit_log(
            connection,
            company_id=company_id,
            actor_id=actor_id,
            actor_role=actor_role,
            current_job=current_job,
            checker_item=checker_item,
            message_version=_latest_message_version(connection, job_id),
            object_version=current_object_version,
            action_type=str(resolved_action["action_type"]),
            resolution_payload=resolved_action["resolution_payload"],
            now=now,
        )
        connection.execute(
            update(job_items)
            .where(job_items.c.id == checker_item["id"])
            .values(
                task_state=TaskState.SUCCEEDED.value,
                finished_at=now,
                updated_at=now,
            )
        )
        connection.execute(
            update(job_items)
            .where(job_items.c.id == publish_item["id"])
            .values(
                task_state=TaskState.SUCCEEDED.value,
                started_at=func.coalesce(job_items.c.started_at, now),
                finished_at=now,
                updated_at=now,
            )
        )
        _insert_notification(
            connection,
            job_id=job_id,
            company_id=company_id,
            recipient_id=str(current_job["initiator_id"]),
            channel=Channel(current_job["source_channel"]),
            event_type="completed",
            task_state=TaskState.SUCCEEDED,
            object_type="bank_statement_candidate",
            object_id=source_file_id,
            summary="bank statement marked invalid",
            deeplink_url=_build_deeplink(job_id),
            deadline_at=None,
            next_action=None,
        )
        _insert_audit_log(
            connection,
            company_id=company_id,
            actor_id=actor_id,
            actor_role=actor_role,
            action="bank_statement.mark_invalid",
            object_type="job",
            object_id=job_id,
            request_source=_request_source_for_source_channel(
                SourceChannel(current_job["source_channel"])
            ),
            job_id=job_id,
            reason=json.dumps(
                resolved_action["resolution_payload"],
                ensure_ascii=True,
                sort_keys=True,
            ),
            created_at=now,
        )
        connection.execute(
            update(jobs)
            .where(jobs.c.id == job_id)
            .values(
                task_state=TaskState.SUCCEEDED.value,
                verification_status=VerificationStatus.FAIL.value,
                latest_message="bank statement marked invalid",
                current_job_item_id=publish_item["id"],
                failure_reason=None,
                expired_reason=None,
                required_actor_role=None,
                required_actor_ref=None,
                deadline_at=None,
                finished_at=now,
                updated_at=now,
            )
        )
        return _build_bank_statement_task_summary(
            connection,
            _load_company_job_row(connection, company_id=company_id, job_id=job_id),
        )


def _insert_action_token_consumed_audit_log(
    connection: Connection,
    *,
    company_id: str,
    actor_id: str,
    actor_role: str,
    current_job: RowMapping | dict[str, Any],
    checker_item: RowMapping | dict[str, Any],
    message_version: int | None,
    object_version: str | None,
    action_type: str,
    resolution_payload: Mapping[str, object] | None,
    now: datetime,
) -> None:
    """记录银行流水正式动作成功消费 action token 的安全审计行。

    中文说明：
    银行流水 resolution_payload 可能包含重复文件、备注或作废原因，不能把原文写入
    生命周期审计。这里仅保存 payload hash、token 安全摘要和版本字段，确保 replay
    排查可定位到同一动作，但不会泄露 raw token 或用户输入明细。
    """

    action_token = str(checker_item["action_token"]) if checker_item["action_token"] else None
    expires_at = _as_utc_datetime(checker_item["action_expires_at"])
    _insert_audit_log(
        connection,
        company_id=company_id,
        actor_id=actor_id,
        actor_role=actor_role,
        action="task.action_token.consumed",
        object_type="job_item",
        object_id=str(checker_item["id"]),
        request_source=_request_source_for_source_channel(
            SourceChannel(current_job["source_channel"])
        ),
        job_id=str(current_job["id"]),
        reason=build_action_token_lifecycle_audit_reason(
            company_id=company_id,
            job_id=str(current_job["id"]),
            job_item_id=str(checker_item["id"]),
            job_version=int(current_job["job_version"]),
            message_version=message_version,
            object_version=object_version,
            action_type=action_type,
            action_token=action_token,
            actor_id=actor_id,
            actor_role=actor_role,
            resume_target=(
                str(checker_item["resume_target"]) if checker_item["resume_target"] else None
            ),
            reason_code="action_token_consumed",
            job_type=str(current_job["job_type"]),
            occurred_at=now,
            expires_at=expires_at,
            resolution_payload=resolution_payload,
        ),
        created_at=now,
    )


def _resolve_terminal_idempotency_or_raise(
    connection: Connection,
    *,
    current_job: RowMapping | dict[str, Any],
    record_row: RowMapping | dict[str, Any],
    submitted_action_type: RequiredActionType | None,
    submitted_legacy_decision: Literal["confirm", "reject"] | None,
    submitted_action_token: str,
    submitted_resolution_payload: Mapping[str, object],
    formal_result: Mapping[str, object],
) -> BankStatementTaskSummary:
    current_state = TaskState(current_job["task_state"])
    message_version = _latest_message_version(connection, str(current_job["id"]))
    stored_checker_payload = _mapping_value(record_row.get("checker_json"))
    resolved_action = _resolve_requested_user_action(
        requested_action_type=submitted_action_type,
        legacy_decision=submitted_legacy_decision,
        current_required_action_type=None,
        resolution_payload=submitted_resolution_payload,
        checker_payload=stored_checker_payload,
        allow_missing_required_action=True,
    )

    if current_state is TaskState.SUCCEEDED and _formal_result_matches_submission(
        formal_result=formal_result,
        submitted_action_token=submitted_action_token,
        submitted_action_type=resolved_action["action_type"],
        submitted_resolution_outcome=resolved_action["resolution_outcome"],
        submitted_resolution_payload=resolved_action["resolution_payload"],
    ):
        # 中文说明：同 token 的成功重放不再返回 202 latest-state。
        # 正式交易/PRD09 intake 已经持久化，重复提交必须在业务写入前 fail-closed，
        # 防止调用方把一次性 action token 当作可重试 API 凭证。
        raise BankStatementConflictError(
            reason_code="action_token_consumed",
            job_id=str(current_job["id"]),
            job_version=int(current_job["job_version"]),
            message_version=message_version,
        )

    if current_state in {TaskState.EXPIRED, TaskState.CANCELLED, TaskState.FAILED}:
        raise BankStatementConflictError(
            reason_code="late_action_rejected",
            job_id=str(current_job["id"]),
            job_version=int(current_job["job_version"]),
            message_version=message_version,
        )

    raise BankStatementConflictError(
        reason_code="action_token_consumed",
        job_id=str(current_job["id"]),
        job_version=int(current_job["job_version"]),
        message_version=message_version,
    )


def _expire_required_action(
    connection: Connection,
    *,
    current_job: RowMapping | dict[str, Any],
    item_map: Mapping[str, dict[str, Any]],
    actor_id: str,
    now: datetime,
) -> None:
    checker_item = item_map["run_checker"]
    publish_item = item_map["publish_notification"]
    job_id = str(current_job["id"])
    company_id = str(current_job["company_id"])
    source_file_id = str(current_job["business_ref_id"])
    source_channel = SourceChannel(current_job["source_channel"])

    connection.execute(
        update(job_items)
        .where(job_items.c.id == checker_item["id"])
        .values(
            task_state=TaskState.EXPIRED.value,
            blocked_action_type=None,
            finished_at=now,
            updated_at=now,
        )
    )
    connection.execute(
        update(job_items)
        .where(job_items.c.id == publish_item["id"])
        .values(
            task_state=TaskState.SUCCEEDED.value,
            started_at=func.coalesce(job_items.c.started_at, now),
            finished_at=now,
            updated_at=now,
        )
    )
    _close_open_work_items(connection, job_id=job_id, now=now)
    _insert_notification(
        connection,
        job_id=job_id,
        company_id=company_id,
        recipient_id=str(current_job["initiator_id"]),
        channel=Channel(source_channel.value),
        event_type="expired",
        task_state=TaskState.EXPIRED,
        object_type="bank_statement_candidate",
        object_id=source_file_id,
        summary="bank statement user action expired",
        deeplink_url=_build_deeplink(job_id),
        deadline_at=None,
        next_action=None,
    )
    _insert_audit_log(
        connection,
        company_id=company_id,
        actor_id=actor_id,
        actor_role=BANK_STATEMENT_REQUIRED_ROLE,
        action="job.expired",
        object_type="job",
        object_id=job_id,
        request_source=_request_source_for_source_channel(source_channel),
        job_id=job_id,
        reason="user_action_deadline_exceeded",
        created_at=now,
    )
    connection.execute(
        update(jobs)
        .where(jobs.c.id == job_id)
        .values(
            task_state=TaskState.EXPIRED.value,
            latest_message="bank statement user action expired",
            current_job_item_id=publish_item["id"],
            expired_reason="user_action_deadline_exceeded",
            required_actor_role=None,
            required_actor_ref=None,
            deadline_at=None,
            finished_at=now,
            updated_at=now,
        )
    )

def _required_action_type_from_job_state(
    connection: Connection,
    *,
    job_id: str,
    checker_item: Mapping[str, object],
) -> RequiredActionType | None:
    open_work_item = connection.execute(
        select(work_items).where(
            work_items.c.job_id == job_id,
            work_items.c.closed_at.is_(None),
        )
    ).mappings().one_or_none()
    if open_work_item is not None:
        return _required_action_type_from_checker_payload(
            {"required_action_type": open_work_item["required_action_type"]}
        )
    return _required_action_type_from_checker_payload(
        {"required_action_type": checker_item.get("blocked_action_type")}
    )


def _resolve_requested_user_action(
    *,
    requested_action_type: RequiredActionType | None,
    legacy_decision: Literal["confirm", "reject"] | None,
    current_required_action_type: RequiredActionType | None,
    resolution_payload: Mapping[str, object] | None,
    checker_payload: Mapping[str, object],
    allow_missing_required_action: bool = False,
) -> ResolvedBankStatementAction:
    normalized_payload = _normalize_resolution_payload(resolution_payload)
    matched_source_file_id = _matched_source_file_id_from_checker_payload(checker_payload)
    inferred_required_action_type = (
        current_required_action_type or _action_type_from_formal_result(checker_payload)
    )

    if requested_action_type is not None:
        if (
            not allow_missing_required_action
            and inferred_required_action_type is not None
            and requested_action_type is not inferred_required_action_type
        ):
            raise BankStatementConflictError(reason_code="required_action_mismatch")
        if requested_action_type is RequiredActionType.RESOLVE_DUPLICATE:
            resolution_outcome = str(normalized_payload.get("resolution_outcome") or "")
            if (
                normalized_payload.get("selected_duplicate_source_file_id") is None
                and matched_source_file_id
            ):
                normalized_payload["selected_duplicate_source_file_id"] = matched_source_file_id
            if resolution_outcome not in {
                _DUPLICATE_CONTINUE_IMPORT_OUTCOME,
                _DUPLICATE_SKIP_IMPORT_OUTCOME,
            }:
                raise BankStatementConflictError(reason_code="required_action_mismatch")
            if _optional_string(
                normalized_payload.get("selected_duplicate_source_file_id")
            ) is None:
                raise BankStatementConflictError(reason_code="missing_required_field")
            return {
                "action_type": requested_action_type.value,
                "resolution_outcome": resolution_outcome,
                "resolution_payload": normalized_payload,
            }
        normalized_payload.pop("resolution_outcome", None)
        if _optional_string(normalized_payload.get("invalid_reason_code")) is None:
            raise BankStatementConflictError(reason_code="missing_required_field")
        return {
            "action_type": requested_action_type.value,
            "resolution_outcome": _MARK_INVALID_OUTCOME,
            "resolution_payload": normalized_payload,
        }

    if legacy_decision == "confirm":
        if inferred_required_action_type is not RequiredActionType.RESOLVE_DUPLICATE:
            raise BankStatementConflictError(reason_code="required_action_mismatch")
        if (
            normalized_payload.get("selected_duplicate_source_file_id") is None
            and matched_source_file_id
        ):
            normalized_payload["selected_duplicate_source_file_id"] = matched_source_file_id
        return {
            "action_type": RequiredActionType.RESOLVE_DUPLICATE.value,
            "resolution_outcome": _DUPLICATE_CONTINUE_IMPORT_OUTCOME,
            "resolution_payload": normalized_payload,
        }

    if legacy_decision == "reject":
        if inferred_required_action_type is RequiredActionType.RESOLVE_DUPLICATE:
            if (
                normalized_payload.get("selected_duplicate_source_file_id") is None
                and matched_source_file_id
            ):
                normalized_payload["selected_duplicate_source_file_id"] = matched_source_file_id
            return {
                "action_type": RequiredActionType.RESOLVE_DUPLICATE.value,
                "resolution_outcome": _DUPLICATE_SKIP_IMPORT_OUTCOME,
                "resolution_payload": normalized_payload,
            }
        if inferred_required_action_type is RequiredActionType.MARK_INVALID:
            return {
                "action_type": RequiredActionType.MARK_INVALID.value,
                "resolution_outcome": _MARK_INVALID_OUTCOME,
                "resolution_payload": normalized_payload,
            }
        raise BankStatementConflictError(reason_code="required_action_mismatch")

    raise BankStatementConflictError(reason_code="required_action_mismatch")


def _action_type_from_formal_result(
    checker_payload: Mapping[str, object],
) -> RequiredActionType | None:
    formal_result = _formal_result_from_checker(checker_payload)
    raw_value = formal_result.get("action_type")
    if not isinstance(raw_value, str) or raw_value == "":
        return None
    try:
        return RequiredActionType(raw_value)
    except ValueError:
        return None


def _matched_source_file_id_from_checker_payload(
    checker_payload: Mapping[str, object],
) -> str | None:
    duplicate_evidence = checker_payload.get("duplicate_evidence")
    if isinstance(duplicate_evidence, Mapping):
        raw_value = duplicate_evidence.get("matched_source_file_id")
        if isinstance(raw_value, str) and raw_value != "":
            return raw_value
    return None


def _formal_result_matches_submission(
    *,
    formal_result: Mapping[str, object],
    submitted_action_token: str,
    submitted_action_type: str,
    submitted_resolution_outcome: str,
    submitted_resolution_payload: Mapping[str, object],
) -> bool:
    return (
        formal_result.get("action_token") == safe_action_token_id(submitted_action_token)
        and formal_result.get("action_type") == submitted_action_type
        and formal_result.get("resolution_outcome") == submitted_resolution_outcome
        and _normalize_resolution_payload(
            _mapping_value(formal_result.get("resolution_payload"))
        )
        == _normalize_resolution_payload(submitted_resolution_payload)
    )
