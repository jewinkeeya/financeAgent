from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import create_engine, select

from keeya_api.infra.bank_statement_task.recovery import (
    build_bank_statement_recovery_input,
    resolve_bank_statement_recovery_branch,
)
from keeya_api.infra.bank_statement_task.tables import bank_statement_parse_records
from migrations.schema import (
    bank_accounts,
    companies,
    job_items,
    jobs,
    metadata,
    source_files,
    transactions,
    users,
)

NOW = datetime(2026, 4, 25, 12, 0, tzinfo=UTC)


def _engine(tmp_path: Path):
    database_url = f"sqlite:///{tmp_path / 'bank_statement_recovery.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    bank_statement_parse_records.metadata.create_all(engine)
    return engine


def _seed_company_source(connection) -> None:
    connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
    connection.execute(users.insert().values(id="user_finance_1", email="finance@example.com"))
    connection.execute(
        bank_accounts.insert().values(
            id="bank_demo_1",
            company_id="company_demo",
            display_name="BNP Main Account",
        )
    )
    connection.execute(
        source_files.insert().values(
            id="file_statement_1",
            company_id="company_demo",
            storage_key="uploads/file_statement_1.csv",
            mime_type="text/csv",
            file_size=1024,
            checksum="checksum-file-statement-1",
            source_channel="desktop",
            uploader_id="user_finance_1",
            created_at=NOW,
            updated_at=NOW,
        )
    )


def _seed_job(
    connection,
    *,
    task_state: str,
    current_item_key: str = "prepare_input",
    job_version: int = 1,
    current_item_version: int | None = None,
    lease_expires_at: datetime | None = None,
    heartbeat_at: datetime | None = None,
    attempt_count: int = 1,
    max_attempts: int = 3,
) -> dict[str, str]:
    item_ids = {
        "prepare_input": "item_prepare",
        "parse_statement": "item_parse",
        "run_checker": "item_checker",
        "persist_candidate": "item_persist",
        "publish_notification": "item_publish",
    }
    connection.execute(
        jobs.insert().values(
            id="job_statement_1",
            company_id="company_demo",
            job_type="bank_statement_parse",
            source_channel="desktop",
            initiator_id="user_finance_1",
            business_ref_type="source_file",
            business_ref_id="file_statement_1",
            task_state=task_state,
            verification_status="pending",
            dedupe_key="bank_statement:checksum-file-statement-1",
            job_version=job_version,
            current_job_item_id=item_ids[current_item_key],
            attempt_count=attempt_count,
            max_attempts=max_attempts,
            retryable=True,
            latest_message="bank statement parse task accepted",
            created_at=NOW,
            updated_at=NOW,
        )
    )
    item_versions = {key: job_version for key in item_ids}
    if current_item_version is not None:
        item_versions[current_item_key] = current_item_version
    rows = []
    for seq_no, item_key in enumerate(item_ids, start=1):
        rows.append(
            {
                "id": item_ids[item_key],
                "job_id": "job_statement_1",
                "item_key": item_key,
                "seq_no": seq_no,
                "task_state": task_state if item_key == current_item_key else "pending",
                "job_version": item_versions[item_key],
                "attempt_count": attempt_count if item_key == current_item_key else 0,
                "max_attempts": max_attempts,
                "retryable": True,
                "blocked_action_type": (
                    "upload_missing_file" if item_key == "run_checker" else None
                ),
                "lease_expires_at": lease_expires_at if item_key == current_item_key else None,
                "heartbeat_at": heartbeat_at if item_key == current_item_key else None,
                "created_at": NOW,
                "updated_at": NOW,
            }
        )
    connection.execute(job_items.insert(), rows)
    return item_ids


def _seed_parse_record(
    connection,
    *,
    formal_result: dict[str, object],
) -> None:
    connection.execute(
        bank_statement_parse_records.insert().values(
            id="parse_record_1",
            company_id="company_demo",
            source_file_id="file_statement_1",
            job_id="job_statement_1",
            source_file_json={"bank_account_id": "bank_demo_1"},
            checker_json={"formal_result": formal_result},
            created_at=NOW,
            updated_at=NOW,
        )
    )


def _seed_transaction(
    connection,
    *,
    transaction_id: str = "txn_statement_1",
    company_id: str = "company_demo",
    source_file_id: str | None = "file_statement_1",
) -> None:
    connection.execute(
        transactions.insert().values(
            id=transaction_id,
            company_id=company_id,
            bank_account_id="bank_demo_1",
            source_file_id=source_file_id,
            booked_at=NOW,
            amount_minor=1200,
            currency="EUR",
            reconciliation_status="pending",
            created_at=NOW,
            updated_at=NOW,
        )
    )


def test_recovery_input_requires_persisted_formal_result_and_matching_transactions(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_recovery_input_requires_persisted_formal_result_and_matching_transactions
    守护银行流水恢复的正式业务结果边界：只有 formal_result=persisted、非空
    transaction_ids，且同 company/source_file 的 transactions 实表均存在时，
    才能把业务结果视为已写入，不能只相信 parse record 或 checker_json。
    """
    engine = _engine(tmp_path)
    with engine.begin() as connection:
        _seed_company_source(connection)
        _seed_job(connection, task_state="running", current_item_key="parse_statement")
        _seed_parse_record(
            connection,
            formal_result={"status": "persisted", "transaction_ids": ["txn_statement_1"]},
        )
        job_row = (
            connection.execute(select(jobs).where(jobs.c.id == "job_statement_1"))
            .mappings()
            .one()
        )
        parse_item = (
            connection.execute(select(job_items).where(job_items.c.id == "item_parse"))
            .mappings()
            .one()
        )

        recovery_input = build_bank_statement_recovery_input(
            connection,
            job_row=job_row,
            current_item=parse_item,
        )

        assert recovery_input.business_result_written is False

        _seed_transaction(connection)
        recovery_input = build_bank_statement_recovery_input(
            connection,
            job_row=job_row,
            current_item=parse_item,
        )

    assert recovery_input.business_result_written is True


def test_recovery_input_rejects_cross_scope_formal_result_transactions(tmp_path: Path) -> None:
    """
    测试说明：
    测试场景标识：
    test_recovery_input_rejects_cross_scope_formal_result_transactions
    确认恢复收敛不会把同 ID 但不同 source_file/company 的 transaction
    误当成本任务正式结果，避免跨租户或跨文件恢复误判。
    """
    engine = _engine(tmp_path)
    with engine.begin() as connection:
        _seed_company_source(connection)
        _seed_job(connection, task_state="queued")
        _seed_parse_record(
            connection,
            formal_result={"status": "persisted", "transaction_ids": ["txn_statement_1"]},
        )
        _seed_transaction(connection, source_file_id="other_file")
        job_row = (
            connection.execute(select(jobs).where(jobs.c.id == "job_statement_1"))
            .mappings()
            .one()
        )

        recovery_input = build_bank_statement_recovery_input(
            connection,
            job_row=job_row,
            current_item=None,
        )

    assert recovery_input.business_result_written is False


def test_recovery_branch_surfaces_only_current_run_checker_blocker(tmp_path: Path) -> None:
    """
    测试说明：
    测试场景标识：
    test_recovery_branch_surfaces_only_current_run_checker_blocker
    requires_user_action 恢复只允许当前 job.current_job_item_id 指向当前版本
    run_checker 时暴露用户动作。旧版本 blocker 或其它 item 只能跳过，不能刷新、
    补发或复活旧 token/work_item。
    """
    engine = _engine(tmp_path)
    with engine.begin() as connection:
        _seed_company_source(connection)
        _seed_job(
            connection,
            task_state="requires_user_action",
            current_item_key="run_checker",
            job_version=2,
            current_item_version=2,
        )

        decision = resolve_bank_statement_recovery_branch(
            connection,
            job_row=connection.execute(select(jobs)).mappings().one(),
            now=NOW,
        )

        assert decision.branch == "surface_user_action"

        connection.execute(
            job_items.update()
            .where(job_items.c.id == "item_checker")
            .values(job_version=1, updated_at=NOW + timedelta(seconds=1))
        )
        stale_decision = resolve_bank_statement_recovery_branch(
            connection,
            job_row=connection.execute(select(jobs)).mappings().one(),
            now=NOW,
        )

    assert stale_decision.branch == "skip"


def test_recovery_branch_maps_expired_running_retry_budget_to_fail(tmp_path: Path) -> None:
    """
    测试说明：
    测试场景标识：
    test_recovery_branch_maps_expired_running_retry_budget_to_fail
    shared recover_job 只产出 requeue_keep_identity；银行流水 runtime 仍必须保留
    既有 retry budget 语义，在预算耗尽时映射为 fail，而不是继续 pickup/requeue。
    """
    engine = _engine(tmp_path)
    with engine.begin() as connection:
        _seed_company_source(connection)
        _seed_job(
            connection,
            task_state="running",
            current_item_key="parse_statement",
            lease_expires_at=NOW - timedelta(seconds=1),
            heartbeat_at=NOW - timedelta(minutes=10),
            attempt_count=3,
            max_attempts=3,
        )

        decision = resolve_bank_statement_recovery_branch(
            connection,
            job_row=connection.execute(select(jobs)).mappings().one(),
            now=NOW,
        )

    assert decision.branch == "fail"
    assert decision.reason == "lease_expired"
