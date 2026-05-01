from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import create_engine, select

from keeya_api.application.work_item_service import create_from_blocked_job
from keeya_domain import BusinessState, RequiredActionType
from migrations.schema import companies, metadata, users, work_items


BLOCKED_WORK_ITEM_BENCHMARK_SAMPLES = (
    {
        "sample_id": "verifier_blocked_pending_registered",
        "job_id": "bench-verifier-blocked",
        "source_file_id": "bench-file-verifier",
        "reason_code": "verifier_gate_blocked",
        "reason_message": "Verifier blocked persistence",
        "blocker_surface": "verifier",
        "recommended_action": "contact_admin",
        "copy_variant": "pending_registered",
        "inbox_visible": True,
    },
    {
        "sample_id": "checker_fail_pending_registered",
        "job_id": "bench-checker-fail",
        "source_file_id": "bench-file-checker",
        "reason_code": "SCANNED_PDF_DETECTED",
        "reason_message": "statement is invalid",
        "blocker_surface": "checker",
        "recommended_action": "mark_invalid",
        "copy_variant": "pending_registered",
        "inbox_visible": True,
    },
    {
        "sample_id": "storage_missing_pending_registered",
        "job_id": "bench-storage-missing",
        "source_file_id": "bench-file-storage",
        "reason_code": "STORAGE_OBJECT_MISSING",
        "reason_message": "historical storage object is unavailable",
        "blocker_surface": "storage",
        "recommended_action": "retry_after_fix",
        "copy_variant": "pending_registered",
        "inbox_visible": True,
    },
)


def test_verifier_blocked_work_item_benchmark_creates_all_required_samples(
    tmp_path: Path,
) -> None:
    """三类阻断样本必须都能通过统一 service 创建 Pending work_item。"""

    assert BLOCKED_WORK_ITEM_BENCHMARK_SAMPLES, "fixture must not be empty"
    database_url = f"sqlite:///{tmp_path / 'blocked_work_item_benchmark.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    now = datetime(2026, 4, 20, 12, 0, tzinfo=UTC)
    failures: list[dict[str, object]] = []
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo"))
        connection.execute(users.insert().values(id="user_finance_1", email="finance@example.com"))
        for sample in BLOCKED_WORK_ITEM_BENCHMARK_SAMPLES:
            try:
                create_from_blocked_job(
                    connection,
                    company_id="company_demo",
                    job_id=str(sample["job_id"]),
                    source_file_id=str(sample["source_file_id"]),
                    reason_code=str(sample["reason_code"]),
                    reason_message=str(sample["reason_message"]),
                    blocker_surface=str(sample["blocker_surface"]),
                    recommended_action=str(sample["recommended_action"]),
                    required_action_type=RequiredActionType.UPLOAD_MISSING_FILE,
                    assignee_role="finance",
                    assignee_user_id="user_finance_1",
                    deadline_at=now + timedelta(hours=24),
                    now=now,
                    business_state=BusinessState.PENDING_FINANCE_REVIEW,
                )
            except Exception as exc:  # pragma: no cover - failure payload is the assertion
                failures.append({**sample, "error": type(exc).__name__})

        rows = connection.execute(select(work_items)).mappings().all()
    engine.dispose()

    # AI 编辑注释：benchmark 输出失败样本必须带 sample/job/reason/blocker/copy/inbox，
    # 这样 CI failure 能直接定位是 verifier、checker 还是 storage 路径断裂。
    assert not failures, failures
    assert len(rows) == len(BLOCKED_WORK_ITEM_BENCHMARK_SAMPLES)
    required_result_keys = {
        "sample_id",
        "job_id",
        "reason_code",
        "blocker_surface",
        "recommended_action",
        "copy_variant",
        "inbox_visible",
    }
    missing_fields = [
        {
            "sample_id": sample.get("sample_id"),
            "job_id": sample.get("job_id"),
            "reason_code": sample.get("reason_code"),
            "blocker_surface": sample.get("blocker_surface"),
            "copy_variant": sample.get("copy_variant"),
            "missing": sorted(required_result_keys - set(sample)),
        }
        for sample in BLOCKED_WORK_ITEM_BENCHMARK_SAMPLES
        if required_result_keys - set(sample)
    ]
    assert not missing_fields, missing_fields
    assert all(sample["inbox_visible"] is True for sample in BLOCKED_WORK_ITEM_BENCHMARK_SAMPLES)
    assert {
        (
            sample["sample_id"],
            sample["job_id"],
            sample["reason_code"],
            sample["blocker_surface"],
            sample["recommended_action"],
            sample["copy_variant"],
            sample["inbox_visible"],
        )
        for sample in BLOCKED_WORK_ITEM_BENCHMARK_SAMPLES
    } == {
        (
            "verifier_blocked_pending_registered",
            "bench-verifier-blocked",
            "verifier_gate_blocked",
            "verifier",
            "contact_admin",
            "pending_registered",
            True,
        ),
        (
            "checker_fail_pending_registered",
            "bench-checker-fail",
            "SCANNED_PDF_DETECTED",
            "checker",
            "mark_invalid",
            "pending_registered",
            True,
        ),
        (
            "storage_missing_pending_registered",
            "bench-storage-missing",
            "STORAGE_OBJECT_MISSING",
            "storage",
            "retry_after_fix",
            "pending_registered",
            True,
        ),
    }
