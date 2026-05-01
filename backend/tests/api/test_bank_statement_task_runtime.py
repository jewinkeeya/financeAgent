from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import create_engine, select

from keeya_api.infra.bank_statement_task.runtime import get_next_queued_bank_statement_job
from keeya_api.infra.bank_statement_task.tables import bank_statement_parse_records
from keeya_api.infra.database import reset_engine_cache
from migrations.schema import (
    audit_logs,
    bank_accounts,
    companies,
    job_items,
    jobs,
    metadata,
    notifications,
    source_files,
    transactions,
    users,
    work_items,
)

NOW = datetime(2020, 1, 1, 12, 0, tzinfo=UTC)


def _bootstrap_db(tmp_path: Path, monkeypatch) -> str:
    database_url = f"sqlite:///{tmp_path / 'bank_statement_task_runtime.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    bank_statement_parse_records.metadata.create_all(engine)
    with engine.begin() as connection:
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
    engine.dispose()
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    return database_url


def _seed_job(
    database_url: str,
    *,
    task_state: str,
    current_item_key: str,
    lease_expires_at: datetime | None = None,
    heartbeat_at: datetime | None = None,
    attempt_count: int = 1,
    max_attempts: int = 3,
    job_version: int = 1,
    current_item_version: int | None = None,
    formal_result: dict[str, object] | None = None,
    transaction_ids: list[str] | None = None,
) -> dict[str, str]:
    engine = create_engine(database_url)
    item_ids = {
        "prepare_input": "item_prepare",
        "parse_statement": "item_parse",
        "run_checker": "item_checker",
        "persist_candidate": "item_persist",
        "publish_notification": "item_publish",
    }
    with engine.begin() as connection:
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
        rows = []
        for seq_no, item_key in enumerate(item_ids, start=1):
            rows.append(
                {
                    "id": item_ids[item_key],
                    "job_id": "job_statement_1",
                    "item_key": item_key,
                    "seq_no": seq_no,
                    "task_state": task_state if item_key == current_item_key else "pending",
                    "job_version": (
                        current_item_version
                        if item_key == current_item_key and current_item_version is not None
                        else job_version
                    ),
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
        if formal_result is not None:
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
        for transaction_id in transaction_ids or []:
            connection.execute(
                transactions.insert().values(
                    id=transaction_id,
                    company_id="company_demo",
                    bank_account_id="bank_demo_1",
                    source_file_id="file_statement_1",
                    booked_at=NOW,
                    amount_minor=1200,
                    currency="EUR",
                    reconciliation_status="pending",
                    created_at=NOW,
                    updated_at=NOW,
                )
            )
    engine.dispose()
    return item_ids


def _job_row(database_url: str) -> dict[str, object]:
    engine = create_engine(database_url)
    with engine.begin() as connection:
        row = (
            connection.execute(select(jobs).where(jobs.c.id == "job_statement_1"))
            .mappings()
            .one()
        )
    engine.dispose()
    return dict(row)


def _item_rows(database_url: str) -> dict[str, dict[str, object]]:
    engine = create_engine(database_url)
    with engine.begin() as connection:
        rows = connection.execute(select(job_items)).mappings().all()
    engine.dispose()
    return {str(row["item_key"]): dict(row) for row in rows}


def test_get_next_picks_up_queued_job_without_identity_changes(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_get_next_picks_up_queued_job_without_identity_changes
    QUEUED happy path 仍必须直接返回原 job 给 worker pickup。该路径也会先经过
    recover_job 的 requeue_keep_identity decision，但不能修改 job_id、dedupe_key
    或提前推进任何 job_item。
    """
    database_url = _bootstrap_db(tmp_path, monkeypatch)
    _seed_job(
        database_url,
        task_state="queued",
        current_item_key="prepare_input",
    )

    queued = get_next_queued_bank_statement_job("job_statement_1")

    assert queued is not None
    assert queued.job_id == "job_statement_1"
    assert queued.task_state.value == "queued"
    job_row = _job_row(database_url)
    assert job_row["task_state"] == "queued"
    assert job_row["dedupe_key"] == "bank_statement:checksum-file-statement-1"
    assert job_row["current_job_item_id"] == "item_prepare"


def test_get_next_skips_running_job_with_active_lease(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_get_next_skips_running_job_with_active_lease
    未过期 RUNNING lease 仍是 worker 兼容 skip：恢复入口必须调用共享
    recover_job 后返回 None，不能把仍有效的运行中任务抢回 queued。
    """
    database_url = _bootstrap_db(tmp_path, monkeypatch)
    _seed_job(
        database_url,
        task_state="running",
        current_item_key="parse_statement",
        lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
        heartbeat_at=datetime.now(UTC),
    )

    recovered = get_next_queued_bank_statement_job("job_statement_1")

    assert recovered is None
    job_row = _job_row(database_url)
    item_rows = _item_rows(database_url)
    assert job_row["task_state"] == "running"
    assert item_rows["parse_statement"]["task_state"] == "running"
    assert item_rows["parse_statement"]["lease_expires_at"] is not None


def test_get_next_recovers_expired_running_job_through_requeue_keep_identity(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_get_next_recovers_expired_running_job_through_requeue_keep_identity
    外部 worker API 仍传 job_id 调用 get_next_queued_bank_statement_job；
    过期 running lease 必须经共享 recover_job 决策后复用原 job_id/version/dedupe_key
    回到 queued，并返回同一任务供 worker pickup。
    """
    database_url = _bootstrap_db(tmp_path, monkeypatch)
    _seed_job(
        database_url,
        task_state="running",
        current_item_key="parse_statement",
        lease_expires_at=NOW - timedelta(seconds=1),
        heartbeat_at=NOW - timedelta(minutes=10),
    )

    recovered = get_next_queued_bank_statement_job("job_statement_1")

    assert recovered is not None
    assert recovered.job_id == "job_statement_1"
    assert recovered.task_state.value == "queued"
    job_row = _job_row(database_url)
    item_rows = _item_rows(database_url)
    assert job_row["task_state"] == "queued"
    assert job_row["current_job_item_id"] == "item_parse"
    assert item_rows["parse_statement"]["task_state"] == "queued"
    assert item_rows["parse_statement"]["lease_owner"] is None


def test_get_next_fails_expired_running_job_when_retry_budget_exhausted(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_get_next_fails_expired_running_job_when_retry_budget_exhausted
    shared recover_job 会把过期 running lease 判断为 requeue_keep_identity；
    银行流水 runtime 必须继续保留既有 retry budget 口径，预算耗尽时写入
    failure_reason/timeout_reason 并返回 None。
    """
    database_url = _bootstrap_db(tmp_path, monkeypatch)
    _seed_job(
        database_url,
        task_state="running",
        current_item_key="parse_statement",
        lease_expires_at=NOW - timedelta(seconds=1),
        heartbeat_at=NOW - timedelta(minutes=10),
        attempt_count=3,
        max_attempts=3,
    )

    recovered = get_next_queued_bank_statement_job("job_statement_1")

    assert recovered is None
    job_row = _job_row(database_url)
    item_rows = _item_rows(database_url)
    assert job_row["task_state"] == "failed"
    assert job_row["failure_reason"] == "lease_expired"
    assert job_row["timeout_reason"] == "lease_expired"
    assert item_rows["parse_statement"]["task_state"] == "failed"
    assert item_rows["parse_statement"]["last_error"] == "lease_expired"


def test_get_next_finalizes_already_persisted_business_result_without_duplicate_side_effects(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_get_next_finalizes_already_persisted_business_result_without_duplicate_side_effects
    部分成功恢复只能围绕已存在 transactions/formal_result 收敛 job 终态，
    不得再次调用正式落库、PRD09 intake 或补发用户动作。
    """
    database_url = _bootstrap_db(tmp_path, monkeypatch)
    _seed_job(
        database_url,
        task_state="running",
        current_item_key="parse_statement",
        lease_expires_at=NOW - timedelta(seconds=1),
        heartbeat_at=NOW - timedelta(minutes=10),
        formal_result={"status": "persisted", "transaction_ids": ["txn_statement_1"]},
        transaction_ids=["txn_statement_1"],
    )

    recovered = get_next_queued_bank_statement_job("job_statement_1")

    assert recovered is None
    job_row = _job_row(database_url)
    assert job_row["task_state"] == "succeeded"
    assert job_row["verification_status"] == "PASS"
    engine = create_engine(database_url)
    with engine.begin() as connection:
        assert connection.execute(select(transactions.c.id)).all() == [("txn_statement_1",)]
        assert connection.execute(select(work_items.c.id)).all() == []
        assert connection.execute(select(notifications.c.id)).all() == []
        assert connection.execute(select(audit_logs.c.id)).all() == []
    engine.dispose()


def test_get_next_skips_requires_user_action_with_stale_run_checker_blocker(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_get_next_skips_requires_user_action_with_stale_run_checker_blocker
    stale blocker 必须 fail closed/skip：不返回给 worker、不清 token、不重开旧
    work_item，避免过期 job_version 的用户动作被恢复成可执行入口。
    """
    database_url = _bootstrap_db(tmp_path, monkeypatch)
    _seed_job(
        database_url,
        task_state="requires_user_action",
        current_item_key="run_checker",
        job_version=2,
        current_item_version=1,
    )

    recovered = get_next_queued_bank_statement_job("job_statement_1")

    assert recovered is None
    job_row = _job_row(database_url)
    item_rows = _item_rows(database_url)
    assert job_row["task_state"] == "requires_user_action"
    assert item_rows["run_checker"]["task_state"] == "requires_user_action"
    assert item_rows["run_checker"]["blocked_action_type"] == "upload_missing_file"


def test_get_next_does_not_finalize_parse_record_without_matching_transactions(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_get_next_does_not_finalize_parse_record_without_matching_transactions
    即使 checker_json 声称 formal_result=persisted，只要 transactions 实表缺失，
    restart recovery 就不能把任务收敛为 succeeded；仍按过期 running 重试路径处理。
    """
    database_url = _bootstrap_db(tmp_path, monkeypatch)
    _seed_job(
        database_url,
        task_state="running",
        current_item_key="parse_statement",
        lease_expires_at=NOW - timedelta(seconds=1),
        heartbeat_at=NOW - timedelta(minutes=10),
        formal_result={"status": "persisted", "transaction_ids": ["txn_statement_1"]},
        transaction_ids=[],
    )

    recovered = get_next_queued_bank_statement_job("job_statement_1")

    assert recovered is not None
    assert recovered.task_state.value == "queued"
    assert _job_row(database_url)["task_state"] == "queued"
