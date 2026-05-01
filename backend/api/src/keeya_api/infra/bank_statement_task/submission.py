from __future__ import annotations

import logging
from collections.abc import Mapping
from uuid import NAMESPACE_URL, uuid4, uuid5

from sqlalchemy import (
    select,
    update,
)
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from keeya_api.infra.database import get_engine
from keeya_api.infra.structured_logging import structured_log_payload
from keeya_domain import (
    Channel,
    TaskState,
    VerificationStatus,
)
from keeya_domain.shared import SourceChannel
from migrations.schema import (
    bank_accounts,
    job_items,
    jobs,
)

# 本文件由 store facade 行为保持拆分而来，只移动既有实现边界。
# 拆分目标是降低单文件维护成本；不得在这里变更任务状态机、幂等 key、恢复或通知语义。
from . import checksum_guard
from .models import (
    BANK_STATEMENT_BUSINESS_REF_TYPE,
    BANK_STATEMENT_JOB_ITEM_KEYS,
    BANK_STATEMENT_JOB_TYPE,
    BANK_STATEMENT_REQUIRED_ROLE,
    BankStatementBankAccountNotFoundError,
    BankStatementConflictError,
    BankStatementSubmission,
)
from .persistence import (
    _upsert_submission_record,
)
from .storage import (
    _ensure_candidate_table,
    _insert_audit_log,
    _insert_notification,
    _load_record_row,
)
from .summary_utils import (
    _bound_bank_account_id,
    _record_job_id,
)
from .tables import bank_statement_parse_records
from .value_helpers import (
    _build_checksum_job_dedupe_key,
    _build_deeplink,
    _request_source_for_source_channel,
    _utc_now,
)

logger = logging.getLogger(__name__)


def create_bank_statement_submission(
    *,
    company_id: str,
    source_file_id: str,
    bank_account_id: str | None,
    source_channel: SourceChannel,
    initiator_id: str,
    source_file_snapshot: Mapping[str, object] | None = None,
) -> BankStatementSubmission:
    engine = get_engine()
    with engine.begin() as connection:
        _ensure_candidate_table(connection)
        source_file_row = checksum_guard._load_source_file_row(
            connection,
            company_id=company_id,
            source_file_id=source_file_id,
        )
        checksum = str(source_file_row["checksum"])
        dedupe_key = _build_checksum_job_dedupe_key(checksum)
        resolved_bank_account_id = _resolve_bank_account_id(
            connection,
            company_id=company_id,
            bank_account_id=bank_account_id,
        )
        logger.debug(
            "bank_statement_submission_source_loaded %s",
            structured_log_payload(
                _safe_submission_log_payload(
                    event="source_loaded",
                    company_id=company_id,
                    source_file_id=source_file_id,
                    checksum=checksum,
                    dedupe_key=dedupe_key,
                    resolved_bank_account_id=resolved_bank_account_id,
                    source_channel=source_channel.value,
                    has_source_file_snapshot=source_file_snapshot is not None,
                )
            ),
        )

        existing_record = _load_record_row(
            connection,
            company_id=company_id,
            source_file_id=source_file_id,
        )
        bound_bank_account_id = _bound_bank_account_id(existing_record)
        if (
            bound_bank_account_id is not None
            and bound_bank_account_id != resolved_bank_account_id
        ):
            raise BankStatementConflictError(
                reason_code="bank_account_conflict",
                job_id=_record_job_id(existing_record),
                bound_bank_account_id=bound_bank_account_id,
            )

        # checksum 重复判定先保护“仍在执行、等待用户动作或已成功落库”
        # 的正式占用者。只有 failed/cancelled/expired 终态失败/失效历史会在无
        # blocker 时释放 canonical key；这不是 PRD04 自动重试，也不恢复旧 job。
        succeeded_job = checksum_guard._load_succeeded_bank_statement_job_by_checksum(
            connection,
            company_id=company_id,
            checksum=checksum,
        )
        if succeeded_job is not None:
            # 中文注释：同公司同 checksum 已有 succeeded job 时，新的提交只复用
            # canonical 成功任务摘要，不新建 job、不重新触发 worker，也不复制
            # transactions/PRD09 intake/通知。复用仍走 checksum_guard 公共 helper，
            # 由它读取 canonical job 的绑定记录并保持 bank_account_conflict fail closed。
            logger.debug(
                "bank_statement_submission_reused %s",
                structured_log_payload(
                    _safe_submission_log_payload(
                        event="reuse_succeeded_checksum_job",
                        company_id=company_id,
                        source_file_id=source_file_id,
                        checksum=checksum,
                        job_id=str(succeeded_job["id"]),
                        task_state=str(succeeded_job["task_state"]),
                        verification_status=str(succeeded_job["verification_status"]),
                    )
                ),
            )
            return checksum_guard._reuse_existing_bank_statement_checksum_job(
                connection,
                existing_job=succeeded_job,
                source_file_id=source_file_id,
                resolved_bank_account_id=resolved_bank_account_id,
                source_channel=source_channel,
                initiator_id=initiator_id,
                source_file_snapshot=source_file_snapshot,
            )
        existing_job = checksum_guard._load_reusable_bank_statement_job_by_checksum(
            connection,
            company_id=company_id,
            checksum=checksum,
        )
        if existing_job is not None:
            logger.debug(
                "bank_statement_submission_reused %s",
                structured_log_payload(
                    _safe_submission_log_payload(
                        event="reuse_active_checksum_job",
                        company_id=company_id,
                        source_file_id=source_file_id,
                        checksum=checksum,
                        job_id=str(existing_job["id"]),
                        task_state=str(existing_job["task_state"]),
                        verification_status=str(existing_job["verification_status"]),
                    )
                ),
            )
            return checksum_guard._reuse_existing_bank_statement_checksum_job(
                connection,
                existing_job=existing_job,
                source_file_id=source_file_id,
                resolved_bank_account_id=resolved_bank_account_id,
                source_channel=source_channel,
                initiator_id=initiator_id,
                source_file_snapshot=source_file_snapshot,
            )

        now = _utc_now()
        job_id = str(uuid4())
        item_ids = {item_key: str(uuid4()) for item_key in BANK_STATEMENT_JOB_ITEM_KEYS}
        retired_history_job = checksum_guard._retire_redispatchable_bank_statement_checksum_job(
            connection,
            company_id=company_id,
            checksum=checksum,
            now=now,
        )
        if retired_history_job is not None:
            logger.warning("同 checksum 上次失败，本次重新派单")

        try:
            with connection.begin_nested():
                connection.execute(
                    jobs.insert().values(
                        id=job_id,
                        company_id=company_id,
                        job_type=BANK_STATEMENT_JOB_TYPE,
                        source_channel=source_channel.value,
                        initiator_id=initiator_id,
                        business_ref_type=BANK_STATEMENT_BUSINESS_REF_TYPE,
                        business_ref_id=source_file_id,
                        task_state=TaskState.QUEUED.value,
                        verification_status=VerificationStatus.PENDING.value,
                        dedupe_key=dedupe_key,
                        latest_message="bank statement parse task accepted",
                        job_version=1,
                        current_job_item_id=item_ids["prepare_input"],
                        created_at=now,
                        updated_at=now,
                    )
                )
        except IntegrityError:
            # 同公司同 checksum 并发提交时，两个请求可能同时通过前置
            # checksum lookup 并竞争 `(company_id, dedupe_key)` 唯一约束。这里只回滚
            # job 占位 insert 的 savepoint，然后只重新读取 active/succeeded winner；
            # failed/cancelled/expired retired 历史不得被复用成新请求结果。
            succeeded_winner = checksum_guard._load_succeeded_bank_statement_job_by_checksum(
                connection,
                company_id=company_id,
                checksum=checksum,
            )
            if succeeded_winner is not None:
                # 中文注释：并发 insert 输给已经成功的 canonical winner 时，也只能
                # 返回 winner 摘要。这里不得回退到 terminal conflict，否则固定测试
                # 文件并发/重复上传仍会偶发失败；helper 继续守住账户绑定冲突。
                logger.debug(
                    "bank_statement_submission_reused %s",
                    structured_log_payload(
                        _safe_submission_log_payload(
                            event="reuse_concurrent_succeeded_winner",
                            company_id=company_id,
                            source_file_id=source_file_id,
                            checksum=checksum,
                            job_id=str(succeeded_winner["id"]),
                            task_state=str(succeeded_winner["task_state"]),
                            verification_status=str(succeeded_winner["verification_status"]),
                        )
                    ),
                )
                return checksum_guard._reuse_existing_bank_statement_checksum_job(
                    connection,
                    existing_job=succeeded_winner,
                    source_file_id=source_file_id,
                    resolved_bank_account_id=resolved_bank_account_id,
                    source_channel=source_channel,
                    initiator_id=initiator_id,
                    source_file_snapshot=source_file_snapshot,
                )
            reloaded_job = checksum_guard._load_reusable_bank_statement_job_by_checksum(
                connection,
                company_id=company_id,
                checksum=checksum,
            )
            if reloaded_job is None:
                raise
            logger.debug(
                "bank_statement_submission_reused %s",
                structured_log_payload(
                    _safe_submission_log_payload(
                        event="reuse_concurrent_active_winner",
                        company_id=company_id,
                        source_file_id=source_file_id,
                        checksum=checksum,
                        job_id=str(reloaded_job["id"]),
                        task_state=str(reloaded_job["task_state"]),
                        verification_status=str(reloaded_job["verification_status"]),
                    )
                ),
            )
            return checksum_guard._reuse_existing_bank_statement_checksum_job(
                connection,
                existing_job=reloaded_job,
                source_file_id=source_file_id,
                resolved_bank_account_id=resolved_bank_account_id,
                source_channel=source_channel,
                initiator_id=initiator_id,
                source_file_snapshot=source_file_snapshot,
            )
        connection.execute(
            job_items.insert(),
            [
                {
                    "id": item_ids["prepare_input"],
                    "job_id": job_id,
                    "item_key": "prepare_input",
                    "seq_no": 1,
                    "task_state": TaskState.QUEUED.value,
                    "job_version": 1,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": item_ids["parse_statement"],
                    "job_id": job_id,
                    "item_key": "parse_statement",
                    "seq_no": 2,
                    "task_state": TaskState.PENDING.value,
                    "job_version": 1,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": item_ids["run_checker"],
                    "job_id": job_id,
                    "item_key": "run_checker",
                    "seq_no": 3,
                    "task_state": TaskState.PENDING.value,
                    "job_version": 1,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": item_ids["persist_candidate"],
                    "job_id": job_id,
                    "item_key": "persist_candidate",
                    "seq_no": 4,
                    "task_state": TaskState.PENDING.value,
                    "job_version": 1,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": item_ids["publish_notification"],
                    "job_id": job_id,
                    "item_key": "publish_notification",
                    "seq_no": 5,
                    "task_state": TaskState.PENDING.value,
                    "job_version": 1,
                    "created_at": now,
                    "updated_at": now,
                },
            ],
        )
        _upsert_submission_record(
            connection,
            company_id=company_id,
            source_file_id=source_file_id,
            bank_account_id=resolved_bank_account_id,
            source_channel=source_channel,
            initiator_id=initiator_id,
            job_id=job_id,
            source_file_snapshot=source_file_snapshot,
            now=now,
        )
        if retired_history_job is not None:
            _clear_redispatch_stale_parse_payload(
                connection,
                company_id=company_id,
                source_file_id=source_file_id,
                job_id=job_id,
            )
        _insert_notification(
            connection,
            job_id=job_id,
            company_id=company_id,
            recipient_id=initiator_id,
            channel=Channel(source_channel.value),
            event_type="accepted",
            task_state=TaskState.QUEUED,
            object_type=BANK_STATEMENT_BUSINESS_REF_TYPE,
            object_id=source_file_id,
            summary="bank statement parse task accepted",
            deeplink_url=_build_deeplink(job_id),
            deadline_at=None,
            next_action=None,
        )
        _insert_audit_log(
            connection,
            company_id=company_id,
            actor_id=initiator_id,
            actor_role=BANK_STATEMENT_REQUIRED_ROLE,
            action="job.created",
            object_type="job",
            object_id=job_id,
            request_source=_request_source_for_source_channel(source_channel),
            job_id=job_id,
            reason=None,
            created_at=now,
        )
        logger.debug(
            "bank_statement_submission_created %s",
            structured_log_payload(
                _safe_submission_log_payload(
                    event="job_created",
                    company_id=company_id,
                    source_file_id=source_file_id,
                    checksum=checksum,
                    job_id=job_id,
                    source_channel=source_channel.value,
                    resolved_bank_account_id=resolved_bank_account_id,
                    task_state=TaskState.QUEUED.value,
                    verification_status=VerificationStatus.PENDING.value,
                )
            ),
        )
        return BankStatementSubmission(
            job_id=job_id,
            task_state=TaskState.QUEUED,
            is_new=True,
        )


def _safe_submission_log_payload(
    *,
    event: str,
    company_id: str,
    source_file_id: str,
    checksum: str,
    **extra_fields: object,
) -> dict[str, object]:
    # AI 编辑注释：submission 层需要排查 checksum 复用与并发派单问题，
    # 因此记录 source_file_id / checksum / job_id 等幂等元数据；但不记录原始文件
    # 内容或 prompt 输入。这里把日志字段集中在一个 helper，保证不同复用分支输出
    # 同一形状，便于终端 grep 和后续集中检索。
    payload: dict[str, object] = {
        "event": event,
        "company_id": company_id,
        "source_file_id": source_file_id,
        "checksum": checksum,
    }
    payload.update(extra_fields)
    return payload


def _clear_redispatch_stale_parse_payload(
    connection: Connection,
    *,
    company_id: str,
    source_file_id: str,
    job_id: str,
) -> None:
    # 同一 source_file 在失败历史后重新派单时，record 行会被复用。
    # 新 job 尚未执行 checker/worker，不能继承旧候选行、旧 checker 或旧 formal_result，
    # 否则 Task Inbox/下游可能把上一次失败结果误读成本次业务事实。
    connection.execute(
        update(bank_statement_parse_records)
        .where(
            bank_statement_parse_records.c.company_id == company_id,
            bank_statement_parse_records.c.source_file_id == source_file_id,
            bank_statement_parse_records.c.job_id == job_id,
        )
        .values(
            raw_rows_json=None,
            normalized_rows_json=None,
            checker_json=None,
        )
    )

def _ensure_bank_account_exists(
    connection: Connection,
    *,
    company_id: str,
    bank_account_id: str,
) -> None:
    row = connection.execute(
        select(bank_accounts.c.id).where(
            bank_accounts.c.company_id == company_id,
            bank_accounts.c.id == bank_account_id,
        )
    ).scalar_one_or_none()
    if row is None:
        raise BankStatementBankAccountNotFoundError(
            f"bank account not found for company_id={company_id} bank_account_id={bank_account_id}"
        )


def _resolve_bank_account_id(
    connection: Connection,
    *,
    company_id: str,
    bank_account_id: str | None,
) -> str:
    if bank_account_id is not None:
        _ensure_bank_account_exists(
            connection,
            company_id=company_id,
            bank_account_id=bank_account_id,
        )
        return bank_account_id

    default_account_id = connection.execute(
        select(bank_accounts.c.id)
        .where(bank_accounts.c.company_id == company_id)
        .order_by(bank_accounts.c.id.asc())
        .limit(1)
    ).scalar_one_or_none()
    if default_account_id is None:
        return _create_default_bank_account(connection, company_id=company_id)
    return str(default_account_id)


def _create_default_bank_account(connection: Connection, *, company_id: str) -> str:
    """为无账户的 Demo 企业创建稳定默认账户，供流水导入绑定。"""

    default_account_id = _default_bank_account_id(company_id)
    now = _utc_now()
    # 银行流水任务必须绑定 bank_account_id，但主聊天/上传入口目前没有账户
    # 选择器。若企业尚无账户，创建一个稳定默认账户，让流水解析主链可继续进入任务
    # 和人工确认；这不代表解析结果已可信，也不跳过后续分类/对账确认边界。
    try:
        with connection.begin_nested():
            connection.execute(
                bank_accounts.insert().values(
                    id=default_account_id,
                    company_id=company_id,
                    display_name="Default bank account",
                    enterprise_type=None,
                    country_code="FR",
                    created_at=now,
                    updated_at=now,
                )
            )
    except IntegrityError:
        existing_account_id = connection.execute(
            select(bank_accounts.c.id).where(bank_accounts.c.id == default_account_id)
        ).scalar_one_or_none()
        if existing_account_id is None:
            raise
        return str(existing_account_id)
    return default_account_id


def _default_bank_account_id(company_id: str) -> str:
    return f"bank_account_{uuid5(NAMESPACE_URL, f'keeya:default-bank-account:{company_id}')}"
