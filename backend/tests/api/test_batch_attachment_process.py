from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select

from keeya_api.app import create_app
from keeya_api.infra.database import reset_engine_cache
from keeya_skills.result import SkillResult
from migrations.schema import (
    companies,
    invoices,
    job_items,
    jobs,
    user_company_access,
    metadata,
    sessions,
    source_files,
    users,
)


def _bootstrap_batch_db(tmp_path: Path) -> str:
    database_url = f"sqlite:///{tmp_path / 'batch_attachment_process.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(companies.insert().values(id="company_other", name="Other Company"))
        connection.execute(
            users.insert(),
            [
                {"id": "user_finance_1", "email": "finance@example.com"},
                {"id": "user_employee_1", "email": "employee@example.com"},
                {"id": "user_owner_1", "email": "owner@example.com"},
            ],
        )
        # 中文注释：batch attachment API 使用正式 session 恢复 AuthContext，
        # 测试库必须和真实入口一样种入 user_company_access/sessions；Local 调试头只保留
        # 为兼容旧 payload 断言，不能再作为权限真相源。
        connection.execute(
            user_company_access.insert(),
            [
                {
                    "id": "access_finance_1",
                    "company_id": "company_demo",
                    "user_id": "user_finance_1",
                    "role": "finance",
                },
                {
                    "id": "access_employee_1",
                    "company_id": "company_demo",
                    "user_id": "user_employee_1",
                    "role": "employee",
                },
                {
                    "id": "access_owner_1",
                    "company_id": "company_demo",
                    "user_id": "user_owner_1",
                    "role": "owner",
                },
            ],
        )
        connection.execute(
            sessions.insert(),
            [
                {
                    "id": _session_id(actor_id="user_finance_1", channel="desktop"),
                    "company_id": "company_demo",
                    "actor_id": "user_finance_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": _session_id(actor_id="user_finance_1", channel="team_bot"),
                    "company_id": "company_demo",
                    "actor_id": "user_finance_1",
                    "actor_type": "user",
                    "channel": "team_bot",
                },
                {
                    "id": _session_id(actor_id="user_employee_1", channel="desktop"),
                    "company_id": "company_demo",
                    "actor_id": "user_employee_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": _session_id(actor_id="user_owner_1", channel="desktop"),
                    "company_id": "company_demo",
                    "actor_id": "user_owner_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
            ],
        )
        long_source_file_id = "f" * 64
        connection.execute(
            source_files.insert(),
            [
                {
                    "id": "file_batch_a",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_batch_a.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": "checksum-file-batch-a",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
                {
                    "id": "file_batch_b",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_batch_b.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": "checksum-file-batch-b",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
                {
                    "id": "file_batch_c",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_batch_c.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": "checksum-file-batch-c",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
                {
                    "id": long_source_file_id,
                    "company_id": "company_demo",
                    "storage_key": f"uploads/{long_source_file_id}.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": "checksum-long-source-file-id",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
                {
                    "id": "file_other_company",
                    "company_id": "company_other",
                    "storage_key": "uploads/file_other_company.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": "checksum-file-other-company",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
            ],
        )
    engine.dispose()
    return database_url


def _auth_headers(
    *,
    actor_id: str = "user_finance_1",
    role: str = "finance",
    channel: str = "desktop",
    company_id: str = "company_demo",
) -> dict[str, str]:
    return {
        "X-Keeya-Session-Id": _session_id(actor_id=actor_id, channel=channel),
        "X-Keeya-Local-Actor-Id": actor_id,
        "X-Keeya-Local-User-Id": actor_id,
        "X-Keeya-Local-Role": role,
        "X-Keeya-Local-Channel": channel,
        "X-Keeya-Local-Company-Id": company_id,
    }


def _session_id(*, actor_id: str, channel: str) -> str:
    return f"{'teams:chat' if channel == 'team_bot' else 'web:desktop'}:{actor_id}"


def _batch_payload(
    *,
    source_file_ids: list[str],
    source_batch_id: str | None = "batch_api_upload_1",
    actor_id: str = "user_finance_1",
    role: str = "finance",
    channel: str = "desktop",
    company_id: str = "company_demo",
) -> dict[str, object]:
    payload: dict[str, object] = {
        "source_file_ids": source_file_ids,
        "source_channel": "desktop",
        "actor_id": actor_id,
        "role": role,
        "channel": channel,
        "locale": "fr-FR",
        "company_id": company_id,
    }
    if source_batch_id is not None:
        payload["source_batch_id"] = source_batch_id
    return payload


def _setup_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    database_url = _bootstrap_batch_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    return TestClient(create_app())


def _count_jobs_for_url(database_url: str, job_type: str) -> int:
    engine = create_engine(database_url)
    with engine.begin() as connection:
        count = connection.execute(
            select(func.count()).select_from(jobs).where(jobs.c.job_type == job_type)
        ).scalar_one()
    engine.dispose()
    return int(count)


def _batch_job(database_url: str, source_batch_id: str) -> Mapping[str, object]:
    engine = create_engine(database_url)
    with engine.begin() as connection:
        row = (
            connection.execute(
                select(jobs).where(
                    jobs.c.job_type == "batch_attachment_process",
                    jobs.c.business_ref_id == source_batch_id,
                )
            )
            .mappings()
            .one()
        )
    engine.dispose()
    return dict(row)


def _batch_manifest(database_url: str, source_batch_id: str) -> list[tuple[str, str, int]]:
    engine = create_engine(database_url)
    with engine.begin() as connection:
        batch_row = connection.execute(
            select(jobs.c.id).where(
                jobs.c.job_type == "batch_attachment_process",
                jobs.c.business_ref_id == source_batch_id,
            )
        ).one()
        rows = (
            connection.execute(
                select(job_items.c.item_key, job_items.c.resume_target, job_items.c.seq_no)
                .where(job_items.c.job_id == batch_row.id)
                .order_by(job_items.c.seq_no)
            )
            .mappings()
            .all()
        )
    engine.dispose()
    return [
        (str(row["item_key"]), str(row["resume_target"]), int(row["seq_no"]))
        for row in rows
    ]


def _batch_manifest_item_id(database_url: str, source_batch_id: str, source_file_id: str) -> str:
    engine = create_engine(database_url)
    with engine.begin() as connection:
        batch_row = connection.execute(
            select(jobs.c.id).where(
                jobs.c.job_type == "batch_attachment_process",
                jobs.c.business_ref_id == source_batch_id,
            )
        ).one()
        item_row = connection.execute(
            select(job_items.c.id).where(
                job_items.c.job_id == batch_row.id,
                job_items.c.resume_target == source_file_id,
            )
        ).one()
    engine.dispose()
    return str(item_row.id)


def _ocr_job_id(database_url: str, source_file_id: str) -> str:
    engine = create_engine(database_url)
    with engine.begin() as connection:
        row = connection.execute(
            select(jobs.c.id).where(
                jobs.c.job_type == "invoice_ocr",
                jobs.c.business_ref_id == source_file_id,
            )
        ).one()
    engine.dispose()
    return str(row.id)


def _build_parse_result(
    *,
    verification_status: str,
    required_action_type: str | None,
    checker_message: str,
    reason_codes: list[str] | None = None,
) -> SkillResult:
    return SkillResult(
        skill="ingestion",
        action="parse_invoice_document",
        status="ok",
        payload={
            "message": checker_message,
            "raw_values": {"supplier_name": "ACME"},
            "normalized_values": {
                "supplier_name": "ACME",
                "invoice_date": "2026-04-01",
                "amount_ttc": 120.5,
            },
            "confirmed_values": (
                {
                    "supplier_name": "ACME",
                    "invoice_date": "2026-04-01",
                    "amount_ttc": 120.5,
                }
                if required_action_type is None
                else {}
            ),
            "checker": {
                "verification_status": verification_status,
                "required_action_type": required_action_type,
                "checker_message": checker_message,
                "reason_codes": reason_codes or [],
            },
        },
    )


def _process_ocr_job(
    *,
    database_url: str,
    source_file_id: str,
    result: SkillResult,
) -> None:
    job_id = _ocr_job_id(database_url, source_file_id)
    from keeya_worker.runtime import ocr as ocr_runtime

    # 批量入口只负责提交/聚合，真正 OCR 收口仍由现有 worker runtime 完成。
    # 测试通过 patch 单文件 worker 的 tool 调用来制造 PASS/WARN/FAIL 三类终态，
    # 从而守住“批量层不得重造 OCR 状态机”的高风险边界。
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(ocr_runtime, "dispatch_tool_call", lambda *_args, **_kwargs: result)
        assert ocr_runtime.process_queued_ocr_job(job_id) is True


def test_process_batch_creates_parent_job_manifest_and_processing_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_process_batch_creates_parent_job_manifest_and_processing_snapshot
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_batch_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    response = client.post(
        "/batch-attachments/process",
        headers=_auth_headers(),
        json=_batch_payload(source_file_ids=["file_batch_b", "file_batch_a"]),
    )

    assert response.status_code == 202
    payload = response.json()
    assert payload["source_batch_id"] == "batch_api_upload_1"
    assert payload["status"] == "processing"
    assert payload["total_files"] == 2
    assert payload["auto_confirmed_count"] == 0
    assert payload["requires_user_action_count"] == 0
    assert payload["failed_count"] == 0
    assert payload["processing_count"] == 2
    assert payload["items"][0] == {
        "file_id": "file_batch_b",
        "status": "processing",
        "job_ref": f"invoice_ocr:{_ocr_job_id(database_url, 'file_batch_b')}",
        "next_action": None,
        "error_code": None,
        "failure_reason": None,
    }
    assert payload["items"][1] == {
        "file_id": "file_batch_a",
        "status": "processing",
        "job_ref": f"invoice_ocr:{_ocr_job_id(database_url, 'file_batch_a')}",
        "next_action": None,
        "error_code": None,
        "failure_reason": None,
    }

    # 这里直接检查 parent batch job 与 manifest，防止实现退化成无状态聚合接口。
    # 该断言对应 merge-plan 中“batch_attachment_process 归属 PRD 04 任务系统”的核心要求。
    batch_row = _batch_job(database_url, "batch_api_upload_1")
    assert batch_row["job_type"] == "batch_attachment_process"
    assert batch_row["business_ref_type"] == "source_batch"
    assert batch_row["business_ref_id"] == "batch_api_upload_1"
    assert batch_row["dedupe_key"] == "batch_attachment_process:batch_api_upload_1"
    assert _batch_manifest(database_url, "batch_api_upload_1") == [
        ("f001", "file_batch_b", 1),
        ("f002", "file_batch_a", 2),
    ]


def test_repeated_submit_reuses_manifest_and_get_reads_batch_by_source_batch_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_repeated_submit_reuses_manifest_and_get_reads_batch_by_source_batch_id
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_batch_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    first = client.post(
        "/batch-attachments/process",
        headers=_auth_headers(),
        json=_batch_payload(
            source_batch_id="batch_repeat",
            source_file_ids=["file_batch_a", "file_batch_c"],
        ),
    )
    second = client.post(
        "/batch-attachments/process",
        headers=_auth_headers(),
        json=_batch_payload(
            source_batch_id="batch_repeat",
            source_file_ids=["file_batch_a", "file_batch_c"],
        ),
    )
    fetched = client.get("/batch-attachments/batch_repeat", headers=_auth_headers())

    assert first.status_code == 202
    assert second.status_code == 202
    assert fetched.status_code == 200
    assert _count_jobs_for_url(database_url, "batch_attachment_process") == 1
    assert _count_jobs_for_url(database_url, "invoice_ocr") == 2
    assert fetched.json()["items"] == first.json()["items"]
    assert _batch_manifest(database_url, "batch_repeat") == [
        ("f001", "file_batch_a", 1),
        ("f002", "file_batch_c", 2),
    ]


def test_repeated_submit_with_different_manifest_is_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_repeated_submit_with_different_manifest_is_rejected
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = _setup_client(tmp_path, monkeypatch)

    first = client.post(
        "/batch-attachments/process",
        headers=_auth_headers(),
        json=_batch_payload(
            source_batch_id="batch_conflict",
            source_file_ids=["file_batch_a", "file_batch_b"],
        ),
    )
    conflict = client.post(
        "/batch-attachments/process",
        headers=_auth_headers(),
        json=_batch_payload(
            source_batch_id="batch_conflict",
            source_file_ids=["file_batch_a", "file_batch_c"],
        ),
    )

    assert first.status_code == 202
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["reason_code"] == "CONFLICT_BATCH_SET"


def test_repeated_submit_with_same_files_in_different_order_is_manifest_conflict(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_repeated_submit_with_same_files_in_different_order_is_manifest_conflict
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = _setup_client(tmp_path, monkeypatch)

    first = client.post(
        "/batch-attachments/process",
        headers=_auth_headers(),
        json=_batch_payload(
            source_batch_id="batch_order_conflict",
            source_file_ids=["file_batch_a", "file_batch_b"],
        ),
    )
    conflict = client.post(
        "/batch-attachments/process",
        headers=_auth_headers(),
        json=_batch_payload(
            source_batch_id="batch_order_conflict",
            source_file_ids=["file_batch_b", "file_batch_a"],
        ),
    )

    # manifest 的顺序就是桌面端一次批量操作的用户可见顺序，不能因为文件集合
    # 相同就把两次不同顺序的提交合并，否则后续逐文件错误定位会错位。
    assert first.status_code == 202
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["reason_code"] == "CONFLICT_BATCH_SET"


def test_manifest_uses_short_item_key_and_resume_target_for_64_char_source_file_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_manifest_uses_short_item_key_and_resume_target_for_64_char_source_file_id
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_batch_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())
    long_source_file_id = "f" * 64

    response = client.post(
        "/batch-attachments/process",
        headers=_auth_headers(),
        json=_batch_payload(
            source_batch_id="batch_long_file_id",
            source_file_ids=[long_source_file_id],
        ),
    )

    assert response.status_code == 202
    # job_items.item_key 只有 64 字符，不能再把 64 字符 source_file_id 加前缀写入；
    # 原始文件 ID 存在 resume_target，短 key 只服务 manifest 顺序和唯一约束。
    assert _batch_manifest(database_url, "batch_long_file_id") == [
        ("f001", long_source_file_id, 1)
    ]


def test_missing_file_becomes_failed_item_without_blocking_valid_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_missing_file_becomes_failed_item_without_blocking_valid_files
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_batch_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    response = client.post(
        "/batch-attachments/process",
        headers=_auth_headers(),
        json=_batch_payload(
            source_batch_id="batch_with_missing_file",
            source_file_ids=["file_missing", "file_batch_a"],
        ),
    )

    assert response.status_code == 202
    assert response.json()["status"] == "processing"
    assert response.json()["failed_count"] == 1
    missing_ref = _batch_manifest_item_id(
        database_url,
        "batch_with_missing_file",
        "file_missing",
    )
    valid_ocr_ref = _ocr_job_id(database_url, "file_batch_a")
    assert response.json()["processing_count"] == 1
    assert response.json()["items"] == [
        {
            "file_id": "file_missing",
            "status": "failed",
            "job_ref": f"batch_manifest_item:{missing_ref}",
            "next_action": "upload_missing_file",
            "error_code": "SOURCE_FILE_NOT_FOUND_OR_NOT_ACCESSIBLE",
            "failure_reason": "source file was not found or is not accessible",
        },
        {
            "file_id": "file_batch_a",
            "status": "processing",
            "job_ref": f"invoice_ocr:{valid_ocr_ref}",
            "next_action": None,
            "error_code": None,
            "failure_reason": None,
        },
    ]


def test_cross_tenant_source_file_is_item_failure_without_leaking_existence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_cross_tenant_source_file_is_item_failure_without_leaking_existence
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_batch_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    response = client.post(
        "/batch-attachments/process",
        headers=_auth_headers(),
        json=_batch_payload(
            source_batch_id="batch_cross_tenant_file",
            source_file_ids=["file_other_company", "file_batch_a"],
        ),
    )

    hidden_ref = _batch_manifest_item_id(
        database_url,
        "batch_cross_tenant_file",
        "file_other_company",
    )
    assert response.status_code == 202
    assert response.json()["items"][0] == {
        "file_id": "file_other_company",
        "status": "failed",
        "job_ref": f"batch_manifest_item:{hidden_ref}",
        "next_action": "upload_missing_file",
        "error_code": "SOURCE_FILE_NOT_FOUND_OR_NOT_ACCESSIBLE",
        "failure_reason": "source file was not found or is not accessible",
    }


def test_single_file_submission_error_is_item_failure_and_parent_severity_is_fail(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_single_file_submission_error_is_item_failure_and_parent_severity_is_fail
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_batch_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    from keeya_api.application.ocr import submit_invoice_ocr as real_submit_invoice_ocr

    rejected_submit_count = 0

    def submit_with_one_rejected_file(request: Any, auth_context: Any) -> object:
        nonlocal rejected_submit_count
        if request.source_file_id == "file_batch_b":
            rejected_submit_count += 1
            raise RuntimeError("simulated per-file submission rejection")
        return real_submit_invoice_ocr(request, auth_context)

    # 这个用例模拟单文件提交阶段异常，验证批量层只能把该文件标记为
    # 固定错误码的 item 失败，不能中断其他文件进入既有 invoice_ocr 主链。
    monkeypatch.setattr(
        "keeya_api.application.batch_attachment.submit_invoice_ocr",
        submit_with_one_rejected_file,
    )

    response = client.post(
        "/batch-attachments/process",
        headers=_auth_headers(),
        json=_batch_payload(
            source_batch_id="batch_submission_rejected",
            source_file_ids=["file_batch_a", "file_batch_b"],
        ),
    )
    fetched = client.get("/batch-attachments/batch_submission_rejected", headers=_auth_headers())
    repeated = client.post(
        "/batch-attachments/process",
        headers=_auth_headers(),
        json=_batch_payload(
            source_batch_id="batch_submission_rejected",
            source_file_ids=["file_batch_a", "file_batch_b"],
        ),
    )

    assert response.status_code == 202
    assert response.json()["status"] == "processing"
    assert response.json()["failed_count"] == 1
    rejected_ref = _batch_manifest_item_id(
        database_url,
        "batch_submission_rejected",
        "file_batch_b",
    )
    assert response.json()["items"] == [
        {
            "file_id": "file_batch_a",
            "status": "processing",
            "job_ref": f"invoice_ocr:{_ocr_job_id(database_url, 'file_batch_a')}",
            "next_action": None,
            "error_code": None,
            "failure_reason": None,
        },
        {
            "file_id": "file_batch_b",
            "status": "failed",
            "job_ref": f"batch_manifest_item:{rejected_ref}",
            "next_action": "retry_batch",
            "error_code": "OCR_SUBMISSION_REJECTED",
            "failure_reason": "simulated per-file submission rejection",
        },
    ]
    assert fetched.status_code == 200
    assert fetched.json()["items"] == response.json()["items"]
    assert repeated.status_code == 202
    assert repeated.json()["items"] == response.json()["items"]
    assert rejected_submit_count == 1
    assert _count_jobs_for_url(database_url, "invoice_ocr") == 1

    batch_row = _batch_job(database_url, "batch_submission_rejected")
    assert batch_row["task_state"] == "running"
    assert batch_row["verification_status"] == "FAIL"


def test_completed_batch_counts_mixed_invoice_ocr_results_without_duplicate_outputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_completed_batch_counts_mixed_invoice_ocr_results_without_duplicate_outputs
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_batch_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())
    headers = _auth_headers()

    submit = client.post(
        "/batch-attachments/process",
        headers=headers,
        json=_batch_payload(
            source_batch_id="batch_completed_mixed",
            source_file_ids=["file_batch_a", "file_batch_b", "file_batch_c"],
        ),
    )
    assert submit.status_code == 202

    _process_ocr_job(
        database_url=database_url,
        source_file_id="file_batch_a",
        result=_build_parse_result(
            verification_status="PASS",
            required_action_type=None,
            checker_message="OCR confirmed",
        ),
    )
    _process_ocr_job(
        database_url=database_url,
        source_file_id="file_batch_b",
        result=_build_parse_result(
            verification_status="WARN",
            required_action_type="confirm_fields",
            checker_message="Finance review required",
            reason_codes=["legal_risk:siret_missing"],
        ),
    )
    _process_ocr_job(
        database_url=database_url,
        source_file_id="file_batch_c",
        result=_build_parse_result(
            verification_status="FAIL",
            required_action_type="mark_invalid",
            checker_message="Document is not a formal invoice",
            reason_codes=["non_formal_document"],
        ),
    )

    summary = client.get("/batch-attachments/batch_completed_mixed", headers=headers)
    repeat = client.post(
        "/batch-attachments/process",
        headers=headers,
        json=_batch_payload(
            source_batch_id="batch_completed_mixed",
            source_file_ids=["file_batch_a", "file_batch_b", "file_batch_c"],
        ),
    )

    assert summary.status_code == 200
    assert repeat.status_code == 202
    assert summary.json()["status"] == "completed"
    assert summary.json()["auto_confirmed_count"] == 1
    assert summary.json()["requires_user_action_count"] == 1
    assert summary.json()["failed_count"] == 1
    assert summary.json()["processing_count"] == 0
    assert summary.json()["items"] == [
        {
            "file_id": "file_batch_a",
            "status": "confirmed",
            "job_ref": f"invoice_ocr:{_ocr_job_id(database_url, 'file_batch_a')}",
            "next_action": None,
            "error_code": None,
            "failure_reason": None,
        },
        {
            "file_id": "file_batch_b",
            "status": "requires_user_action",
            "job_ref": f"invoice_ocr:{_ocr_job_id(database_url, 'file_batch_b')}",
            "next_action": "confirm_fields",
            "error_code": None,
            "failure_reason": None,
        },
        {
            "file_id": "file_batch_c",
            "status": "failed",
            "job_ref": f"invoice_ocr:{_ocr_job_id(database_url, 'file_batch_c')}",
            "next_action": "mark_invalid",
            "error_code": "NON_FORMAL_DOCUMENT",
            "failure_reason": "OCR result failed verification",
        },
    ]
    assert repeat.json() == summary.json()
    assert _count_jobs_for_url(database_url, "batch_attachment_process") == 1
    assert _count_jobs_for_url(database_url, "invoice_ocr") == 3

    engine = create_engine(database_url)
    with engine.begin() as connection:
        invoice_count = connection.execute(select(func.count()).select_from(invoices)).scalar_one()
        batch_row = connection.execute(
            select(jobs).where(
                jobs.c.job_type == "batch_attachment_process",
                jobs.c.business_ref_id == "batch_completed_mixed",
            )
        ).mappings().one()
    engine.dispose()
    assert invoice_count == 3
    assert batch_row["task_state"] == "succeeded"
    assert batch_row["verification_status"] == "FAIL"


def test_worker_exception_reason_is_not_promoted_to_error_code(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_exception_reason_is_not_promoted_to_error_code
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_batch_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    submit = client.post(
        "/batch-attachments/process",
        headers=_auth_headers(),
        json=_batch_payload(
            source_batch_id="batch_worker_exception",
            source_file_ids=["file_batch_a"],
        ),
    )
    assert submit.status_code == 202

    from keeya_worker.runtime import ocr as ocr_runtime

    job_id = _ocr_job_id(database_url, "file_batch_a")

    # worker 原始异常会被写入 jobs.failure_reason/audit reason，但它不是
    # checker reason_codes，不能被批量层反向规范化成业务 error_code。
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            ocr_runtime,
            "dispatch_tool_call",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("boom")),
        )
        with pytest.raises(RuntimeError, match="boom"):
            ocr_runtime.process_queued_ocr_job(job_id)

    summary = client.get("/batch-attachments/batch_worker_exception", headers=_auth_headers())

    assert summary.status_code == 200
    assert summary.json()["items"] == [
        {
            "file_id": "file_batch_a",
            "status": "failed",
            "job_ref": f"invoice_ocr:{job_id}",
            "next_action": "contact_support",
            "error_code": "OCR_RESULT_FAILED",
            "failure_reason": "invoice OCR job did not complete successfully",
        }
    ]


def test_rejects_invalid_batch_size_and_duplicate_file_ids(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_rejects_invalid_batch_size_and_duplicate_file_ids
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_batch_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    over_limit = client.post(
        "/batch-attachments/process",
        headers=_auth_headers(),
        json=_batch_payload(
            source_batch_id="batch_over_limit",
            source_file_ids=[f"file_{index:02d}" for index in range(21)],
        ),
    )
    duplicate = client.post(
        "/batch-attachments/process",
        headers=_auth_headers(),
        json=_batch_payload(
            source_batch_id="batch_duplicate",
            source_file_ids=["file_batch_a", "file_batch_a"],
        ),
    )

    assert over_limit.status_code == 422
    assert over_limit.json()["detail"]["reason_code"] == "BATCH_SIZE_EXCEEDED"
    assert duplicate.status_code == 422
    assert duplicate.json()["detail"]["reason_code"] == "DUPLICATE_SOURCE_FILE_ID"
    assert _count_jobs_for_url(database_url, "batch_attachment_process") == 0
    assert _count_jobs_for_url(database_url, "invoice_ocr") == 0


def test_openapi_marks_source_batch_id_as_required(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_openapi_marks_source_batch_id_as_required
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = _setup_client(tmp_path, monkeypatch)

    schema = client.get("/openapi.json").json()
    request_schema = schema["components"]["schemas"]["BatchAttachmentProcessRequestModel"]

    assert "source_batch_id" in request_schema["required"]


def test_batch_id_is_required_and_not_generated_from_file_set(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_batch_id_is_required_and_not_generated_from_file_set
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_batch_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    response = client.post(
        "/batch-attachments/process",
        headers=_auth_headers(),
        json=_batch_payload(source_batch_id=None, source_file_ids=["file_batch_a"]),
    )

    assert response.status_code == 422
    assert response.json()["detail"]["reason_code"] == "BATCH_ID_REQUIRED"
    assert _count_jobs_for_url(database_url, "batch_attachment_process") == 0
    assert _count_jobs_for_url(database_url, "invoice_ocr") == 0


def test_post_and_get_reject_owner_employee_and_non_desktop_contexts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_post_and_get_reject_owner_employee_and_non_desktop_contexts
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = _setup_client(tmp_path, monkeypatch)

    owner = client.post(
        "/batch-attachments/process",
        headers=_auth_headers(actor_id="user_owner_1", role="owner"),
        json=_batch_payload(
            actor_id="user_owner_1",
            role="owner",
            source_file_ids=["file_batch_a"],
        ),
    )
    employee = client.post(
        "/batch-attachments/process",
        headers=_auth_headers(actor_id="user_employee_1", role="employee"),
        json=_batch_payload(
            actor_id="user_employee_1",
            role="employee",
            source_file_ids=["file_batch_a"],
        ),
    )
    team_bot = client.post(
        "/batch-attachments/process",
        headers=_auth_headers(channel="team_bot"),
        json=_batch_payload(channel="team_bot", source_file_ids=["file_batch_a"]),
    )
    wrong_source_channel_payload = _batch_payload(source_file_ids=["file_batch_a"])
    wrong_source_channel_payload["source_channel"] = "team_bot"
    wrong_source_channel = client.post(
        "/batch-attachments/process",
        headers=_auth_headers(),
        json=wrong_source_channel_payload,
    )
    get_as_owner = client.get(
        "/batch-attachments/any_batch",
        headers=_auth_headers(actor_id="user_owner_1", role="owner"),
    )

    # PRD 08 明确老板只读、员工和 Teams Bot 不能走桌面端批量工作台；
    # 这里锁定 POST 和 GET 都必须使用同一 finance+desktop 权限口径。
    assert owner.status_code == 403
    assert owner.json()["detail"]["reason_code"] == "BATCH_FORBIDDEN"
    assert employee.status_code == 403
    assert employee.json()["detail"]["reason_code"] == "BATCH_FORBIDDEN"
    assert team_bot.status_code == 403
    assert team_bot.json()["detail"]["reason_code"] == "BATCH_FORBIDDEN"
    assert wrong_source_channel.status_code == 422
    assert wrong_source_channel.json()["detail"]["reason_code"] == "SOURCE_CHANNEL_INVALID"
    assert get_as_owner.status_code == 403
