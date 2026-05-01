from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select

from keeya_api.application.verifier.sync_gate import SyncVerifierGateDecision
from keeya_api.infra.bank_statement_task import checksum_guard
from keeya_api.infra.bank_statement_task.checksum_guard import (
    _is_bank_statement_checksum_canonical_owner,
)
from keeya_api.infra.bank_statement_task.models import (
    BANK_STATEMENT_BUSINESS_REF_TYPE,
    BANK_STATEMENT_JOB_TYPE,
    BankStatementConflictError,
)
from keeya_api.infra.bank_statement_task.submission import create_bank_statement_submission
from keeya_api.infra.bank_statement_task.tables import (
    bank_statement_parse_records,
    record_metadata,
)
from keeya_api.infra.bank_statement_task.value_helpers import _build_checksum_job_dedupe_key
from keeya_api.infra.database import get_engine, reset_engine_cache
from keeya_domain import RequiredActionType, TaskState, VerificationStatus
from keeya_domain.shared import SourceChannel
from migrations.schema import (
    bank_accounts,
    companies,
    job_items,
    jobs,
    metadata,
    source_files,
    users,
)

FIXTURE_ROOT = Path(__file__).resolve().parents[1] / "skills" / "fixtures" / "bank_statement"
COMPANY_ID = "company_demo"
USER_ID = "user_finance_1"
BANK_ACCOUNT_ID = "bank_demo_1"
CHECKSUM = "checksum-bank-statement-redisp"
ACTION_TOKEN = "token-old-resolve-duplicate"
OBJECT_VERSION = "candidate-snapshot-old"


@pytest.fixture(autouse=True)
def _bank_statement_verifier_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    # 该套件关注 checksum 失败历史重派；verifier FAIL 阻断另由 intake 回归覆盖。
    monkeypatch.setattr(
        "keeya_api.infra.bank_statement_task.processing.evaluate_sync_verifier_gate",
        lambda **_kwargs: _verifier_pass_decision(),
    )


def _verifier_pass_decision() -> SyncVerifierGateDecision:
    return SyncVerifierGateDecision(
        allow_write=True,
        verification_status=VerificationStatus.PASS,
        reason_codes=("verifier_passed",),
        degraded=False,
        provider_error_code=None,
        human_review_required=False,
        evidence={
            "verdict": "PASS",
            "reason_codes": ["verifier_passed"],
            "provider_error_code": None,
            "degraded": False,
        },
    )


def _read_bank_statement_fixture(name: str) -> str:
    return (FIXTURE_ROOT / name).read_text(encoding="utf-8")


def _bootstrap_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    database_url = f"sqlite:///{tmp_path / 'bank_statement_dedup.db'}"
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    engine = create_engine(database_url)
    metadata.create_all(engine)
    record_metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id=COMPANY_ID, name="Demo Company"))
        connection.execute(users.insert().values(id=USER_ID, email="finance@example.com"))
        connection.execute(
            bank_accounts.insert().values(
                id=BANK_ACCOUNT_ID,
                company_id=COMPANY_ID,
                display_name="Main account",
            )
        )
        connection.execute(
            source_files.insert(),
            [
                _source_file("file_old", "uploads/file_old.csv"),
                _source_file("file_new", "uploads/file_new.csv"),
                _source_file("file_same", "uploads/file_same.csv"),
            ],
        )
    engine.dispose()
    reset_engine_cache()


def _source_file(source_file_id: str, storage_key: str) -> dict[str, object]:
    return {
        "id": source_file_id,
        "company_id": COMPANY_ID,
        "storage_key": storage_key,
        "mime_type": "text/csv",
        "file_size": 32,
        "checksum": CHECKSUM,
        "source_channel": SourceChannel.DESKTOP.value,
        "uploader_id": USER_ID,
    }


def _seed_job(
    *,
    source_file_id: str,
    job_id: str,
    task_state: TaskState,
    dedupe_key: str | None = None,
    job_version: int = 1,
    created_at: datetime | None = None,
) -> None:
    now = created_at or datetime.now(UTC)
    current_item_id = f"{job_id}_run_checker"
    publish_item_id = f"{job_id}_publish_notification"
    with get_engine().begin() as connection:
        connection.execute(
            jobs.insert().values(
                id=job_id,
                company_id=COMPANY_ID,
                job_type=BANK_STATEMENT_JOB_TYPE,
                source_channel=SourceChannel.DESKTOP.value,
                initiator_id=USER_ID,
                business_ref_type=BANK_STATEMENT_BUSINESS_REF_TYPE,
                business_ref_id=source_file_id,
                task_state=task_state.value,
                verification_status=_verification_for_state(task_state).value,
                dedupe_key=dedupe_key or _build_checksum_job_dedupe_key(CHECKSUM),
                job_version=job_version,
                latest_message=f"seeded {task_state.value}",
                current_job_item_id=current_item_id,
                required_actor_role=(
                    "finance" if task_state is TaskState.REQUIRES_USER_ACTION else None
                ),
                required_actor_ref=(
                    USER_ID if task_state is TaskState.REQUIRES_USER_ACTION else None
                ),
                deadline_at=(
                    now + timedelta(hours=1)
                    if task_state is TaskState.REQUIRES_USER_ACTION
                    else None
                ),
                created_at=now,
                updated_at=now,
            )
        )
        connection.execute(
            job_items.insert(),
            [
                {
                    "id": current_item_id,
                    "job_id": job_id,
                    "item_key": "run_checker",
                    "seq_no": 3,
                    "task_state": task_state.value,
                    "job_version": job_version,
                    "blocked_action_type": (
                        RequiredActionType.RESOLVE_DUPLICATE.value
                        if task_state is TaskState.REQUIRES_USER_ACTION
                        else None
                    ),
                    "action_token": (
                        ACTION_TOKEN if task_state is TaskState.REQUIRES_USER_ACTION else None
                    ),
                    "action_expires_at": (
                        now + timedelta(hours=1)
                        if task_state is TaskState.REQUIRES_USER_ACTION
                        else None
                    ),
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": publish_item_id,
                    "job_id": job_id,
                    "item_key": "publish_notification",
                    "seq_no": 5,
                    "task_state": TaskState.PENDING.value,
                    "job_version": job_version,
                    "blocked_action_type": None,
                    "action_token": None,
                    "action_expires_at": None,
                    "created_at": now,
                    "updated_at": now,
                },
            ],
        )


def _verification_for_state(task_state: TaskState) -> VerificationStatus:
    if task_state is TaskState.SUCCEEDED:
        return VerificationStatus.PASS
    if task_state is TaskState.REQUIRES_USER_ACTION:
        return VerificationStatus.WARN
    if task_state in {TaskState.FAILED, TaskState.CANCELLED, TaskState.EXPIRED}:
        return VerificationStatus.FAIL
    return VerificationStatus.PENDING


def _seed_record(*, source_file_id: str, job_id: str) -> None:
    now = datetime.now(UTC)
    # 该记录模拟失败历史任务留下的候选快照。终态失败重派只允许清空
    # 同 source_file 的旧 parser/checker payload，不能改 confirmed/formal 结果语义。
    with get_engine().begin() as connection:
        connection.execute(
            bank_statement_parse_records.insert().values(
                id=f"record_{source_file_id}",
                company_id=COMPANY_ID,
                source_file_id=source_file_id,
                job_id=job_id,
                source_file_json={
                    "source_file_id": source_file_id,
                    "bank_account_id": BANK_ACCOUNT_ID,
                    "source_channel": SourceChannel.DESKTOP.value,
                    "initiator_id": USER_ID,
                },
                raw_rows_json=[{"description": "old raw row"}],
                normalized_rows_json=[
                    {
                        "transaction_date": "2026-01-01",
                        "description": "old candidate",
                        "amount": -12.5,
                        "currency": "EUR",
                    }
                ],
                checker_json={
                    "candidate_snapshot_hash": OBJECT_VERSION,
                    "required_action_type": RequiredActionType.RESOLVE_DUPLICATE.value,
                    "duplicate_evidence": {"matched_source_file_id": "file_duplicate"},
                    "formal_result": {
                        "status": "pending",
                        "action_type": RequiredActionType.RESOLVE_DUPLICATE.value,
                        "resolution_outcome": None,
                        "transaction_ids": [],
                        "persisted_at": None,
                        "persisted_by": None,
                        "resolution_payload": {},
                        "reason_code": "DUPLICATE_DETECTED",
                        "action_token": ACTION_TOKEN,
                    },
                },
                prompt_runtime_json={"bound_bank_account_id": BANK_ACCOUNT_ID},
                created_at=now,
                updated_at=now,
            )
        )


def _submit(
    source_file_id: str,
    *,
    file_name: str | None = None,
    file_text: str | None = None,
    mime_type: str | None = None,
    bank_account_id: str = BANK_ACCOUNT_ID,
):
    snapshot = {
        "source_file_id": source_file_id,
        "file_name": file_name or f"{source_file_id}.csv",
    }
    if file_text is not None:
        snapshot["file_text"] = file_text
    if mime_type is not None:
        snapshot["mime_type"] = mime_type
    return create_bank_statement_submission(
        company_id=COMPANY_ID,
        source_file_id=source_file_id,
        bank_account_id=bank_account_id,
        source_channel=SourceChannel.DESKTOP,
        initiator_id=USER_ID,
        source_file_snapshot=snapshot,
    )


def _job_and_item_counts() -> tuple[int, int]:
    # 中文注释：成功 checksum 复用只能返回 canonical job 摘要，不允许补建新
    # job 或 job_item；这些计数直接守护 submit 阶段没有产生新的持久副作用。
    with get_engine().begin() as connection:
        job_count = len(connection.execute(select(jobs.c.id)).all())
        item_count = len(connection.execute(select(job_items.c.id)).all())
    return job_count, item_count


@pytest.mark.parametrize(
    "redispatchable_state",
    [
        TaskState.FAILED,
        TaskState.CANCELLED,
        TaskState.EXPIRED,
    ],
)
def test_same_checksum_redispatchable_history_retires_key_and_creates_new_job(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    redispatchable_state: TaskState,
) -> None:
    _bootstrap_db(tmp_path, monkeypatch)
    _seed_job(
        source_file_id="file_old",
        job_id="job_old",
        task_state=redispatchable_state,
    )

    submission = _submit("file_new")

    assert submission.is_new is True
    assert submission.job_id != "job_old"
    with get_engine().begin() as connection:
        old_job = connection.execute(select(jobs).where(jobs.c.id == "job_old")).mappings().one()
        new_job = (
            connection.execute(select(jobs).where(jobs.c.id == submission.job_id))
            .mappings()
            .one()
        )
    assert old_job["dedupe_key"] == (
        f"{_build_checksum_job_dedupe_key(CHECKSUM)}:terminal_failure:job_old"
    )
    assert new_job["dedupe_key"] == _build_checksum_job_dedupe_key(CHECKSUM)
    assert new_job["task_state"] == TaskState.QUEUED.value


def test_same_checksum_requires_user_action_history_is_not_retired_or_versioned(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _bootstrap_db(tmp_path, monkeypatch)
    _seed_job(
        source_file_id="file_old",
        job_id="job_requires_action",
        task_state=TaskState.REQUIRES_USER_ACTION,
        job_version=7,
    )

    submission = _submit("file_new")

    assert submission.is_new is False
    assert submission.job_id == "job_requires_action"
    with get_engine().begin() as connection:
        old_job = (
            connection.execute(select(jobs).where(jobs.c.id == "job_requires_action"))
            .mappings()
            .one()
        )
        job_count = connection.execute(select(jobs.c.id)).all()
    assert old_job["dedupe_key"] == _build_checksum_job_dedupe_key(CHECKSUM)
    assert old_job["job_version"] == 7
    assert old_job["task_state"] == TaskState.REQUIRES_USER_ACTION.value
    assert len(job_count) == 1


@pytest.mark.parametrize("active_state", [TaskState.PENDING, TaskState.QUEUED, TaskState.RUNNING])
def test_same_checksum_active_job_is_reused_and_not_retired(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    active_state: TaskState,
) -> None:
    _bootstrap_db(tmp_path, monkeypatch)
    _seed_job(source_file_id="file_old", job_id="job_active", task_state=active_state)

    submission = _submit("file_new")

    assert submission.is_new is False
    assert submission.job_id == "job_active"
    with get_engine().begin() as connection:
        active_job = (
            connection.execute(select(jobs).where(jobs.c.id == "job_active")).mappings().one()
        )
    assert active_job["dedupe_key"] == _build_checksum_job_dedupe_key(CHECKSUM)


def test_same_checksum_succeeded_job_reuses_existing_success_without_new_rows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _bootstrap_db(tmp_path, monkeypatch)
    _seed_job(source_file_id="file_old", job_id="job_success", task_state=TaskState.SUCCEEDED)
    before_counts = _job_and_item_counts()

    submission = _submit("file_new")

    assert submission.is_new is False
    assert submission.job_id == "job_success"
    assert submission.task_state is TaskState.SUCCEEDED
    with get_engine().begin() as connection:
        success_job = (
            connection.execute(select(jobs).where(jobs.c.id == "job_success")).mappings().one()
        )
    assert success_job["dedupe_key"] == _build_checksum_job_dedupe_key(CHECKSUM)
    assert success_job["business_ref_id"] == "file_old"
    assert _job_and_item_counts() == before_counts


def test_same_source_file_succeeded_job_reuses_existing_success_without_new_rows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _bootstrap_db(tmp_path, monkeypatch)
    _seed_job(source_file_id="file_same", job_id="job_success", task_state=TaskState.SUCCEEDED)
    before_counts = _job_and_item_counts()

    submission = _submit("file_same")

    assert submission.is_new is False
    assert submission.job_id == "job_success"
    assert submission.task_state is TaskState.SUCCEEDED
    assert _job_and_item_counts() == before_counts


def test_succeeded_history_is_reused_even_when_later_failed_history_exists(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _bootstrap_db(tmp_path, monkeypatch)
    _seed_job(
        source_file_id="file_old",
        job_id="job_success",
        task_state=TaskState.SUCCEEDED,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    _seed_job(
        source_file_id="file_new",
        job_id="job_failed_later",
        task_state=TaskState.FAILED,
        dedupe_key=f"{_build_checksum_job_dedupe_key(CHECKSUM)}:terminal_failure:job_failed_later",
        created_at=datetime(2026, 1, 2, tzinfo=UTC),
    )
    before_counts = _job_and_item_counts()

    submission = _submit("file_same")

    assert submission.is_new is False
    assert submission.job_id == "job_success"
    assert submission.task_state is TaskState.SUCCEEDED
    assert _job_and_item_counts() == before_counts


def test_succeeded_checksum_reuse_keeps_bank_account_conflict_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _bootstrap_db(tmp_path, monkeypatch)
    _seed_job(source_file_id="file_old", job_id="job_success", task_state=TaskState.SUCCEEDED)
    _seed_record(source_file_id="file_old", job_id="job_success")
    with get_engine().begin() as connection:
        connection.execute(
            bank_accounts.insert().values(
                id="bank_demo_2",
                company_id=COMPANY_ID,
                display_name="Secondary account",
            )
        )

    with pytest.raises(BankStatementConflictError) as exc_info:
        _submit("file_new", bank_account_id="bank_demo_2")

    assert exc_info.value.detail["reason_code"] == "bank_account_conflict"
    assert exc_info.value.detail["job_id"] == "job_success"
    assert exc_info.value.detail["bound_bank_account_id"] == BANK_ACCOUNT_ID


def test_succeeded_checksum_integrity_winner_reuses_existing_success(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _bootstrap_db(tmp_path, monkeypatch)
    _seed_job(source_file_id="file_old", job_id="job_success", task_state=TaskState.SUCCEEDED)
    before_counts = _job_and_item_counts()
    original_loader = checksum_guard._load_succeeded_bank_statement_job_by_checksum
    calls = {"count": 0}

    def hide_succeeded_job_until_insert_conflict(*args: object, **kwargs: object) -> object:
        # 中文注释：第一次 lookup 模拟并发窗口中尚未看到 winner；insert 触发
        # `(company_id, dedupe_key)` 冲突后，第二次 lookup 必须复用 succeeded winner。
        calls["count"] += 1
        if calls["count"] == 1:
            return None
        return original_loader(*args, **kwargs)

    monkeypatch.setattr(
        checksum_guard,
        "_load_succeeded_bank_statement_job_by_checksum",
        hide_succeeded_job_until_insert_conflict,
    )

    submission = _submit("file_new")

    assert submission.is_new is False
    assert submission.job_id == "job_success"
    assert submission.task_state is TaskState.SUCCEEDED
    assert _job_and_item_counts() == before_counts


def test_retired_failed_history_does_not_break_new_job_canonical_owner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _bootstrap_db(tmp_path, monkeypatch)
    _seed_job(
        source_file_id="file_old",
        job_id="job_failed_retired",
        task_state=TaskState.FAILED,
        dedupe_key=f"{_build_checksum_job_dedupe_key(CHECKSUM)}:terminal_failure:job_failed_retired",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    _seed_job(
        source_file_id="file_new",
        job_id="job_new",
        task_state=TaskState.QUEUED,
        created_at=datetime(2026, 1, 2, tzinfo=UTC),
    )

    with get_engine().begin() as connection:
        assert _is_bank_statement_checksum_canonical_owner(
            connection,
            company_id=COMPANY_ID,
            source_file_id="file_new",
            job_id="job_new",
        )


def test_same_source_file_redispatch_clears_stale_parse_record_payload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _bootstrap_db(tmp_path, monkeypatch)
    _seed_job(source_file_id="file_same", job_id="job_failed", task_state=TaskState.FAILED)
    _seed_record(source_file_id="file_same", job_id="job_failed")

    submission = _submit("file_same")

    assert submission.is_new is True
    with get_engine().begin() as connection:
        record = (
            connection.execute(
                select(bank_statement_parse_records).where(
                    bank_statement_parse_records.c.source_file_id == "file_same"
                )
            )
            .mappings()
            .one()
        )
    assert record["job_id"] == submission.job_id
    assert record["raw_rows_json"] is None
    assert record["normalized_rows_json"] is None
    assert record["checker_json"] is None


def test_ofx_failed_history_redispatch_creates_new_job_and_reaches_parser(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _bootstrap_db(tmp_path, monkeypatch)
    _seed_job(source_file_id="file_old", job_id="job_failed_ofx", task_state=TaskState.FAILED)

    submission = _submit(
        "file_new",
        file_name="statement.ofx",
        file_text=_read_bank_statement_fixture("sample_qonto.ofx"),
        mime_type="application/ofx",
    )

    from keeya_worker.runtime import bank_statement as bank_statement_runtime

    assert submission.is_new is True
    assert bank_statement_runtime.process_queued_bank_statement_job(submission.job_id) is True
    with get_engine().begin() as connection:
        job_row = (
            connection.execute(select(jobs).where(jobs.c.id == submission.job_id))
            .mappings()
            .one()
        )
        record = (
            connection.execute(
                select(bank_statement_parse_records).where(
                    bank_statement_parse_records.c.source_file_id == "file_new"
                )
            )
            .mappings()
            .one()
        )

    assert job_row["task_state"] == TaskState.SUCCEEDED.value
    assert record["raw_rows_json"]
    assert record["normalized_rows_json"]
    assert record["checker_json"]["reason_codes"] == []
