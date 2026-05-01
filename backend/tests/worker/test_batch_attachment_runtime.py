from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, func, select, update

from keeya_api.infra.batch_attachment_store import get_or_create_batch_context
from keeya_api.infra.database import reset_engine_cache
from keeya_api.infra.ocr_task_store import create_ocr_submission
from keeya_domain import SourceChannel, TaskState, VerificationStatus
from migrations.schema import companies, job_items, jobs, metadata, source_files, users


def _bootstrap_batch_runtime_db(tmp_path: Path) -> str:
    database_url = f"sqlite:///{tmp_path / 'batch_attachment_runtime.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(
            users.insert(),
            [{"id": "user_finance_1", "email": "finance@example.com"}],
        )
        connection.execute(
            source_files.insert(),
            [
                {
                    "id": f"file_batch_{index}",
                    "company_id": "company_demo",
                    "storage_key": f"uploads/file_batch_{index}.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": f"checksum-file-batch-{index}",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                }
                for index in range(1, 5)
            ],
        )
    engine.dispose()
    return database_url


def _seed_parent_and_children(source_batch_id: str, file_ids: list[str]) -> str:
    # 测试直接使用 store 建 parent manifest 和 OCR submission，
    # 避免经过 HTTP/API 批量入口后把 parent 预先同步成 running，从而能精确验证
    # worker 自己的 claim、attempt_count 和 lease/backoff 行为。
    context = get_or_create_batch_context(
        company_id="company_demo",
        source_batch_id=source_batch_id,
        source_file_ids=tuple(file_ids),
        source_channel=SourceChannel.DESKTOP,
        initiator_id="user_finance_1",
    )
    for source_file_id in file_ids:
        create_ocr_submission(
            company_id="company_demo",
            source_file_id=source_file_id,
            source_channel=SourceChannel.DESKTOP,
            initiator_id="user_finance_1",
        )
    return context.job_id


@pytest.fixture(autouse=True)
def batch_runtime_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    database_url = _bootstrap_batch_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    yield database_url
    reset_engine_cache()


def _child_job_ids(database_url: str) -> dict[str, str]:
    engine = create_engine(database_url)
    with engine.begin() as connection:
        rows = (
            connection.execute(
                select(jobs.c.business_ref_id, jobs.c.id).where(jobs.c.job_type == "invoice_ocr")
            )
            .mappings()
            .all()
        )
    engine.dispose()
    return {str(row["business_ref_id"]): str(row["id"]) for row in rows}


def _job_row(database_url: str, job_id: str) -> dict[str, object]:
    engine = create_engine(database_url)
    with engine.begin() as connection:
        row = connection.execute(select(jobs).where(jobs.c.id == job_id)).mappings().one()
    engine.dispose()
    return dict(row)


def _manifest_rows(database_url: str, parent_job_id: str) -> list[dict[str, object]]:
    engine = create_engine(database_url)
    with engine.begin() as connection:
        rows = (
            connection.execute(
                select(job_items)
                .where(job_items.c.job_id == parent_job_id)
                .order_by(job_items.c.seq_no)
            )
            .mappings()
            .all()
        )
    engine.dispose()
    return [dict(row) for row in rows]


def _make_child_executor(
    database_url: str,
    outcomes_by_file_id: dict[str, str],
    calls: list[str],
) -> Callable[[str], bool]:
    def execute(job_id: str) -> bool:
        # 这里模拟既有 invoice_ocr runtime 的终态副作用，不调用真实 OCR
        # tool/prompt。这样测试只约束 batch parent executor 的编排、聚合和幂等，
        # 不把单文件 OCR checker 行为混进本任务的 worker 边界。
        engine = create_engine(database_url)
        now = datetime.now(UTC)
        with engine.begin() as connection:
            job_row = connection.execute(select(jobs).where(jobs.c.id == job_id)).mappings().one()
            source_file_id = str(job_row["business_ref_id"])
            calls.append(source_file_id)
            outcome = outcomes_by_file_id[source_file_id]
            if outcome == "pass":
                connection.execute(
                    update(jobs)
                    .where(jobs.c.id == job_id)
                    .values(
                        task_state=TaskState.SUCCEEDED.value,
                        verification_status=VerificationStatus.PASS.value,
                        latest_message="invoice OCR completed",
                        finished_at=now,
                        updated_at=now,
                    )
                )
                connection.execute(
                    update(job_items)
                    .where(job_items.c.job_id == job_id)
                    .values(
                        task_state=TaskState.SUCCEEDED.value,
                        finished_at=now,
                        updated_at=now,
                    )
                )
            else:
                connection.execute(
                    update(jobs)
                    .where(jobs.c.id == job_id)
                    .values(
                        task_state=TaskState.FAILED.value,
                        verification_status=VerificationStatus.FAIL.value,
                        latest_message="invoice OCR failed",
                        failure_reason="child_ocr_failed",
                        finished_at=now,
                        updated_at=now,
                    )
                )
                connection.execute(
                    update(job_items)
                    .where(job_items.c.job_id == job_id)
                    .values(
                        task_state=TaskState.FAILED.value,
                        finished_at=now,
                        last_error="child_ocr_failed",
                        updated_at=now,
                    )
                )
        engine.dispose()
        return True

    return execute


def _set_child_job_outcome(
    database_url: str,
    *,
    source_file_id: str,
    outcome: str,
    now: datetime,
) -> None:
    # 中文说明：这些 worker recovery 回归需要构造“child OCR 已经收口，
    # parent 仍停留在 running”的重启现场。测试直接写 child job/task item 终态，
    # 避免调用 parent runtime 时再次 dispatch 子 OCR，从而能精确断言 recovery
    # 分支不会产生重复副作用。
    engine = create_engine(database_url)
    with engine.begin() as connection:
        child_job_id = _child_job_ids(database_url)[source_file_id]
        task_state = (
            TaskState.SUCCEEDED.value if outcome == "pass" else TaskState.FAILED.value
        )
        verification_status = (
            VerificationStatus.PASS.value
            if outcome == "pass"
            else VerificationStatus.FAIL.value
        )
        connection.execute(
            update(jobs)
            .where(jobs.c.id == child_job_id)
            .values(
                task_state=task_state,
                verification_status=verification_status,
                latest_message=(
                    "invoice OCR completed" if outcome == "pass" else "invoice OCR failed"
                ),
                failure_reason=None if outcome == "pass" else "child_ocr_failed",
                finished_at=now,
                updated_at=now,
            )
        )
        connection.execute(
            update(job_items)
            .where(job_items.c.job_id == child_job_id)
            .values(
                task_state=task_state,
                finished_at=now,
                last_error=None if outcome == "pass" else "child_ocr_failed",
                updated_at=now,
            )
        )
    engine.dispose()


def _set_parent_running_manifest(
    database_url: str,
    *,
    parent_job_id: str,
    now: datetime,
    attempt_count: int,
    max_attempts: int = 3,
    lease_expires_at: datetime | None = None,
    manifest_states: dict[str, str] | None = None,
) -> None:
    # 中文说明：parent running/manifest 状态是本任务的恢复入口事实。
    # helper 只在测试库中设置 job/job_items，不改变生产 retry budget helper；
    # production 仍必须从 runtime 当前 SQL 字段读取这些值。
    engine = create_engine(database_url)
    rows = _manifest_rows(database_url, parent_job_id)
    current_item_id = str(rows[0]["id"])
    states = manifest_states or {str(row["resume_target"]): "running" for row in rows}
    with engine.begin() as connection:
        connection.execute(
            update(jobs)
            .where(jobs.c.id == parent_job_id)
            .values(
                task_state=TaskState.RUNNING.value,
                current_job_item_id=current_item_id,
                attempt_count=attempt_count,
                max_attempts=max_attempts,
                started_at=now,
                finished_at=None,
                updated_at=now,
            )
        )
        for row in rows:
            file_id = str(row["resume_target"])
            state = states[file_id]
            connection.execute(
                update(job_items)
                .where(job_items.c.id == row["id"])
                .values(
                    task_state=state,
                    attempt_count=attempt_count,
                    max_attempts=max_attempts,
                    lease_owner=(
                        f"batch_attachment_process:{parent_job_id}"
                        if state == TaskState.RUNNING.value
                        else None
                    ),
                    lease_expires_at=(
                        lease_expires_at if state == TaskState.RUNNING.value else None
                    ),
                    heartbeat_at=(
                        now - timedelta(seconds=5)
                        if state == TaskState.RUNNING.value
                        else None
                    ),
                    last_error=(
                        "child_ocr_failed" if state == TaskState.FAILED.value else None
                    ),
                    started_at=now,
                    finished_at=now if state != TaskState.RUNNING.value else None,
                    updated_at=now,
                )
            )
    engine.dispose()


def test_runtime_is_registered_for_batch_attachment_process() -> None:
    """
    测试说明：
    测试场景标识：
    test_runtime_is_registered_for_batch_attachment_process
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime import get_runtime_executor

    executor = get_runtime_executor("batch_attachment_process")

    assert executor.__name__ == "process_queued_batch_attachment_job"


def test_all_child_items_success_finalize_parent_succeeded(
    batch_runtime_db: str,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_all_child_items_success_finalize_parent_succeeded
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    parent_job_id = _seed_parent_and_children(
        "batch_all_success",
        ["file_batch_1", "file_batch_2"],
    )
    calls: list[str] = []
    child_executor = _make_child_executor(
        batch_runtime_db,
        {"file_batch_1": "pass", "file_batch_2": "pass"},
        calls,
    )

    from keeya_worker.runtime.batch_attachment import BatchAttachmentRuntime

    result = BatchAttachmentRuntime(child_executor=child_executor).process(parent_job_id)

    assert result is not None
    assert result.outcome == "succeeded"
    assert calls == ["file_batch_1", "file_batch_2"]
    parent = _job_row(batch_runtime_db, parent_job_id)
    assert parent["task_state"] == "succeeded"
    assert parent["verification_status"] == "PASS"
    assert parent["latest_message"] == "batch attachment processing completed"
    assert {row["task_state"] for row in _manifest_rows(batch_runtime_db, parent_job_id)} == {
        "succeeded"
    }


def test_partial_child_failure_finishes_parent_without_failed_state(
    batch_runtime_db: str,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_partial_child_failure_finishes_parent_without_failed_state
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    parent_job_id = _seed_parent_and_children(
        "batch_partial",
        ["file_batch_1", "file_batch_2"],
    )
    calls: list[str] = []
    child_executor = _make_child_executor(
        batch_runtime_db,
        {"file_batch_1": "pass", "file_batch_2": "fail"},
        calls,
    )

    from keeya_worker.runtime.batch_attachment import BatchAttachmentRuntime

    result = BatchAttachmentRuntime(child_executor=child_executor).process(parent_job_id)

    assert result is not None
    assert result.outcome == "partial"
    parent = _job_row(batch_runtime_db, parent_job_id)
    assert parent["task_state"] == "succeeded"
    assert parent["verification_status"] == "FAIL"
    assert parent["latest_message"] == "batch attachment processing completed with partial failures"
    item_states = {
        str(row["resume_target"]): str(row["task_state"])
        for row in _manifest_rows(batch_runtime_db, parent_job_id)
    }
    assert item_states == {"file_batch_1": "succeeded", "file_batch_2": "failed"}


def test_all_failed_schedules_retry_with_lease_backoff_and_blocks_duplicate_claim(
    batch_runtime_db: str,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_all_failed_schedules_retry_with_lease_backoff_and_blocks_duplicate_claim
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    parent_job_id = _seed_parent_and_children(
        "batch_retry",
        ["file_batch_1", "file_batch_2"],
    )
    fixed_now = datetime(2026, 4, 17, 10, 0, tzinfo=UTC)
    calls: list[str] = []
    child_executor = _make_child_executor(
        batch_runtime_db,
        {"file_batch_1": "fail", "file_batch_2": "fail"},
        calls,
    )

    from keeya_worker.runtime.batch_attachment import BatchAttachmentRuntime

    runtime = BatchAttachmentRuntime(child_executor=child_executor, clock=lambda: fixed_now)
    result = runtime.process(parent_job_id)
    duplicate = runtime.process(parent_job_id)

    assert result is not None
    assert result.outcome == "retry_scheduled"
    assert duplicate is None
    assert calls == ["file_batch_1", "file_batch_2"]
    parent = _job_row(batch_runtime_db, parent_job_id)
    assert parent["task_state"] == "queued"
    assert parent["verification_status"] == "FAIL"
    assert parent["attempt_count"] == 1
    locked_item = next(
        row
        for row in _manifest_rows(batch_runtime_db, parent_job_id)
        if row["id"] == parent["current_job_item_id"]
    )
    assert locked_item["lease_owner"] == f"batch_attachment_process:{parent_job_id}"
    # SQLite 方言回读 timezone-aware datetime 时会丢失 tzinfo；这里把测试回读值
    # 重新标记为 UTC，只验证 worker 写入的退避秒数，不把数据库方言行为误判为 runtime 失败。
    assert locked_item["lease_expires_at"].replace(tzinfo=UTC) == fixed_now + timedelta(seconds=2)


def test_stale_parent_claim_cannot_overwrite_existing_manifest_lease(
    batch_runtime_db: str,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_stale_parent_claim_cannot_overwrite_existing_manifest_lease
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    parent_job_id = _seed_parent_and_children("batch_atomic_claim", ["file_batch_1"])
    first_now = datetime(2026, 4, 17, 10, 0, tzinfo=UTC)
    second_now = first_now + timedelta(seconds=1)

    from keeya_worker.runtime.batch_attachment import _load_manifest_rows, _try_claim_batch_job

    engine = create_engine(batch_runtime_db)
    with engine.begin() as connection:
        # 这里故意保留第一轮 claim 前读取到的 stale row/manifest snapshot，
        # 模拟两个 worker 同时读到 queued parent 后先后提交的竞态。第二轮必须被
        # manifest lease 的 DB 条件更新挡住，不能仅靠 Python 里先读 lease 判断。
        stale_parent = connection.execute(
            select(jobs).where(jobs.c.id == parent_job_id)
        ).mappings().one()
        stale_lock = _load_manifest_rows(connection, parent_job_id)[0]
        first_claim = _try_claim_batch_job(
            connection,
            row=stale_parent,
            lock_row=stale_lock,
            now=first_now,
        )
    assert first_claim is not None

    with engine.begin() as connection:
        second_claim = _try_claim_batch_job(
            connection,
            row=stale_parent,
            lock_row=stale_lock,
            now=second_now,
        )
        parent = connection.execute(select(jobs).where(jobs.c.id == parent_job_id)).mappings().one()
        manifest_item = connection.execute(
            select(job_items).where(job_items.c.id == stale_lock["id"])
        ).mappings().one()
    engine.dispose()

    assert second_claim is None
    assert parent["attempt_count"] == 1
    assert manifest_item["lease_owner"] == f"batch_attachment_process:{parent_job_id}"
    assert manifest_item["lease_expires_at"].replace(tzinfo=UTC) == first_now + timedelta(
        seconds=60
    )


def test_all_failed_after_three_attempts_requires_manual_action(
    batch_runtime_db: str,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_all_failed_after_three_attempts_requires_manual_action
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    parent_job_id = _seed_parent_and_children(
        "batch_retry_exhausted",
        ["file_batch_1", "file_batch_2"],
    )
    engine = create_engine(batch_runtime_db)
    with engine.begin() as connection:
        connection.execute(
            update(jobs).where(jobs.c.id == parent_job_id).values(attempt_count=2)
        )
    engine.dispose()
    calls: list[str] = []
    child_executor = _make_child_executor(
        batch_runtime_db,
        {"file_batch_1": "fail", "file_batch_2": "fail"},
        calls,
    )

    from keeya_worker.runtime.batch_attachment import BatchAttachmentRuntime

    result = BatchAttachmentRuntime(child_executor=child_executor).process(parent_job_id)

    assert result is not None
    assert result.outcome == "requires_user_action"
    parent = _job_row(batch_runtime_db, parent_job_id)
    assert parent["task_state"] == "requires_user_action"
    assert parent["verification_status"] == "FAIL"
    assert parent["retryable"] is False
    assert parent["required_actor_role"] == "finance"
    assert parent["failure_reason"] == "all_batch_attachment_items_failed_after_retries"
    current_item = next(
        row
        for row in _manifest_rows(batch_runtime_db, parent_job_id)
        if row["id"] == parent["current_job_item_id"]
    )
    assert current_item["task_state"] == "requires_user_action"
    assert current_item["blocked_action_type"] == "manual_batch_attachment_review"
    assert current_item["action_token"] is None


def test_second_invocation_does_not_dispatch_terminal_children_again(
    batch_runtime_db: str,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_second_invocation_does_not_dispatch_terminal_children_again
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    parent_job_id = _seed_parent_and_children(
        "batch_idempotent",
        ["file_batch_1", "file_batch_2"],
    )
    calls: list[str] = []
    child_executor = _make_child_executor(
        batch_runtime_db,
        {"file_batch_1": "pass", "file_batch_2": "pass"},
        calls,
    )

    from keeya_worker.runtime.batch_attachment import BatchAttachmentRuntime

    runtime = BatchAttachmentRuntime(child_executor=child_executor)
    first = runtime.process(parent_job_id)
    second = runtime.process(parent_job_id)

    assert first is not None
    assert first.outcome == "succeeded"
    assert second is None
    assert calls == ["file_batch_1", "file_batch_2"]
    assert len(set(_child_job_ids(batch_runtime_db).values())) == 2
    engine = create_engine(batch_runtime_db)
    with engine.begin() as connection:
        child_count = connection.execute(
            select(func.count()).select_from(jobs).where(jobs.c.job_type == "invoice_ocr")
        ).scalar_one()
    engine.dispose()
    assert child_count == 2


def test_structured_logs_trace_dispatch_and_collection(
    batch_runtime_db: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_structured_logs_trace_dispatch_and_collection
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    parent_job_id = _seed_parent_and_children("batch_logs", ["file_batch_1"])
    calls: list[str] = []
    child_executor = _make_child_executor(batch_runtime_db, {"file_batch_1": "pass"}, calls)

    from keeya_worker.runtime.batch_attachment import BatchAttachmentRuntime

    with caplog.at_level("INFO", logger="keeya_worker.runtime.batch_attachment"):
        BatchAttachmentRuntime(child_executor=child_executor).process(parent_job_id)

    # logging 对单个 mapping 参数会把 `record.args` 保持为 dict，而不是
    # 普通 tuple；测试只关心结构化字段存在和取值，避免绑定 logging 的内部包装形式。
    payloads = [
        record.args if isinstance(record.args, dict) else record.args[0]
        for record in caplog.records
        if record.msg
        in {
            "batch_attachment_child_dispatched %s",
            "batch_attachment_child_collected %s",
        }
    ]
    assert payloads
    assert all(payload["parent_job_id"] == parent_job_id for payload in payloads)
    assert all(payload["attachment_id"] == "file_batch_1" for payload in payloads)
    assert all("job_id" in payload and "outcome" in payload for payload in payloads)


def test_recovered_partial_success_finalizes_without_reclaiming_or_dispatching_children(
    batch_runtime_db: str,
) -> None:
    """
    测试说明：
    business_result_written=True 的恢复现场必须走 `converge_succeeded`，
    只收敛 parent summary，不重新 claim manifest lease、不再次 dispatch child OCR。
    若 parent attempt_count 被递增，说明 worker 仍在绕过 unified recovery 直接抢占。
    """
    parent_job_id = _seed_parent_and_children(
        "batch_recovered_partial",
        ["file_batch_1", "file_batch_2"],
    )
    fixed_now = datetime(2026, 4, 26, 10, 0, tzinfo=UTC)
    _set_child_job_outcome(
        batch_runtime_db,
        source_file_id="file_batch_1",
        outcome="pass",
        now=fixed_now,
    )
    _set_child_job_outcome(
        batch_runtime_db,
        source_file_id="file_batch_2",
        outcome="fail",
        now=fixed_now,
    )
    _set_parent_running_manifest(
        batch_runtime_db,
        parent_job_id=parent_job_id,
        now=fixed_now,
        attempt_count=1,
        lease_expires_at=fixed_now - timedelta(seconds=1),
        manifest_states={"file_batch_1": "succeeded", "file_batch_2": "failed"},
    )
    calls: list[str] = []

    from keeya_worker.runtime.batch_attachment import BatchAttachmentRuntime

    result = BatchAttachmentRuntime(
        child_executor=lambda job_id: calls.append(job_id) is None,
        clock=lambda: fixed_now,
    ).process(parent_job_id)

    assert result is not None
    assert result.outcome == "partial"
    assert calls == []
    parent = _job_row(batch_runtime_db, parent_job_id)
    assert parent["task_state"] == "succeeded"
    assert parent["verification_status"] == "FAIL"
    assert parent["attempt_count"] == 1


def test_expired_running_parent_with_exhausted_retry_budget_fails_without_dispatch(
    batch_runtime_db: str,
) -> None:
    """
    测试说明：
    lease 过期但 retry budget 已耗尽时，`recover_job` 仍只给
    `requeue_keep_identity`；batch runtime 必须在模块内兜底为 failed，
    不能继续抢占、递增 attempt 或 dispatch 子 OCR。
    """
    parent_job_id = _seed_parent_and_children("batch_recovery_exhausted", ["file_batch_1"])
    fixed_now = datetime(2026, 4, 26, 10, 0, tzinfo=UTC)
    _set_parent_running_manifest(
        batch_runtime_db,
        parent_job_id=parent_job_id,
        now=fixed_now,
        attempt_count=3,
        max_attempts=3,
        lease_expires_at=fixed_now - timedelta(seconds=1),
    )
    calls: list[str] = []

    from keeya_worker.runtime.batch_attachment import BatchAttachmentRuntime

    result = BatchAttachmentRuntime(
        child_executor=lambda job_id: calls.append(job_id) is None,
        clock=lambda: fixed_now,
    ).process(parent_job_id)

    assert result is None
    assert calls == []
    parent = _job_row(batch_runtime_db, parent_job_id)
    assert parent["task_state"] == "failed"
    assert parent["verification_status"] == "FAIL"
    assert parent["failure_reason"] == "lease_expired_retry_exhausted"
    assert parent["attempt_count"] == 3


def test_active_heartbeat_recovery_skip_uses_unified_recovery_without_claiming(
    batch_runtime_db: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    active heartbeat/lease 的 running parent 必须通过 unified recovery 得到
    `resume_running` 后跳过。本测试 patch runtime 内的 resolver 来证明 pickup
    分支确实调用了 adapter；同时断言不会写入 `_try_claim_batch_job` 覆盖 lease。
    """
    parent_job_id = _seed_parent_and_children("batch_active_recovery", ["file_batch_1"])
    fixed_now = datetime(2026, 4, 26, 10, 0, tzinfo=UTC)
    future_lease = fixed_now + timedelta(seconds=60)
    _set_parent_running_manifest(
        batch_runtime_db,
        parent_job_id=parent_job_id,
        now=fixed_now,
        attempt_count=1,
        lease_expires_at=future_lease,
    )
    calls: list[str] = []

    from keeya_worker.runtime import batch_attachment as runtime_module

    original_resolver = runtime_module.resolve_batch_attachment_recovery_branch

    def recording_resolver(*args, **kwargs):
        decision = original_resolver(*args, **kwargs)
        calls.append(decision.recovery_outcome.decision)
        return decision

    monkeypatch.setattr(
        runtime_module,
        "resolve_batch_attachment_recovery_branch",
        recording_resolver,
    )

    result = runtime_module.BatchAttachmentRuntime(clock=lambda: fixed_now).process(parent_job_id)

    assert result is None
    assert calls == ["resume_running"]
    parent = _job_row(batch_runtime_db, parent_job_id)
    manifest_item = _manifest_rows(batch_runtime_db, parent_job_id)[0]
    assert parent["attempt_count"] == 1
    assert manifest_item["lease_expires_at"].replace(tzinfo=UTC) == future_lease
