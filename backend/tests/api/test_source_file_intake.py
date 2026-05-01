from __future__ import annotations

import asyncio
import hashlib
from collections.abc import AsyncIterator, Iterator, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select

from keeya_api.app import create_app
from keeya_api.application.verifier.sync_gate import SyncVerifierGateDecision
from keeya_api.infra.database import reset_engine_cache
from keeya_api.routers.source_files import _decode_source_filename_header
from keeya_domain import VerificationStatus
from migrations.schema import (
    companies,
    jobs,
    metadata,
    sessions,
    source_files,
    teams_user_bindings,
    user_company_access,
    users,
)

PDF_BYTES = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n"
CSV_BYTES = b"date,description,amount\n2026-04-16,Cafe,-12.30\n"
OFX_BYTES = b"OFXHEADER:100\nDATA:OFXSGML\n<OFX><BANKMSGSRSV1></BANKMSGSRSV1></OFX>\n"
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"jpeg-demo"
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"png-demo"
HEIC_BYTES = b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00heicmif1" + b"heic-demo"
BANK_STATEMENT_FIXTURE_ROOT = Path(__file__).resolve().parents[1] / "skills" / "fixtures"


def _read_bank_statement_fixture_bytes(name: str) -> bytes:
    # 中文注释：source-file 上传端到端用例复用银行流水正式 fixture，
    # 避免轻量 CSV 因 checker 规则变化而不能稳定进入 succeeded 复用场景。
    direct_path = BANK_STATEMENT_FIXTURE_ROOT / name
    if direct_path.exists():
        return direct_path.read_bytes()
    return (BANK_STATEMENT_FIXTURE_ROOT / "bank_statement" / name).read_bytes()


def test_source_file_default_store_root_is_backend_relative(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 中文注释：API 与 worker 可能从不同 cwd 启动；默认 source_file 存储根
    # 必须绑定 backend 项目目录，而不能随进程 cwd 漂移，否则 worker 会找不到
    # API 已经写入的原始凭证文件。
    from keeya_api.infra import source_file_store

    monkeypatch.delenv("KEEYA_SOURCE_FILE_STORE_DIR", raising=False)
    monkeypatch.chdir(tmp_path)

    expected_root = (
        Path(source_file_store.__file__).resolve().parents[4] / "output" / "source_files"
    )
    assert source_file_store.resolve_source_file_store_root() == expected_root


def _bootstrap_source_file_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[str, Path]:
    database_url = f"sqlite:///{tmp_path / 'source_file_intake.db'}"
    store_root = tmp_path / "source_file_store"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(
            companies.insert(),
            [
                {"id": "company_demo", "name": "Demo Company"},
                {"id": "company_other", "name": "Other Company"},
            ],
        )
        connection.execute(
            users.insert(),
            [
                {"id": "user_finance_1", "email": "finance@example.com"},
                {"id": "user_employee_1", "email": "employee@example.com"},
                {"id": "user_employee_2", "email": "employee2@example.com"},
                {"id": "user_department_head_1", "email": "manager@example.com"},
                {"id": "user_owner_1", "email": "owner@example.com"},
            ],
        )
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
                    "id": "access_employee_2",
                    "company_id": "company_demo",
                    "user_id": "user_employee_2",
                    "role": "employee",
                },
                {
                    "id": "access_owner_1",
                    "company_id": "company_demo",
                    "user_id": "user_owner_1",
                    "role": "owner",
                },
                {
                    "id": "access_department_head_1",
                    "company_id": "company_demo",
                    "user_id": "user_department_head_1",
                    "role": "department_head",
                },
                {
                    "id": "access_finance_other_1",
                    "company_id": "company_other",
                    "user_id": "user_finance_1",
                    "role": "finance",
                },
            ],
        )
        connection.execute(
            sessions.insert(),
            [
                {
                    # 中文注释：正式鉴权不再支持 local fallback；该 session 只供
                    # source-file 自动派单端到端用例恢复 finance desktop 身份。
                    "id": "local:desktop:user_finance_1",
                    "company_id": "company_demo",
                    "actor_id": "user_finance_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": "teams:chat:employee-session",
                    "company_id": "company_demo",
                    "actor_id": "user_employee_1",
                    "actor_type": "user",
                    "channel": "team_bot",
                },
                {
                    "id": "teams:chat:employee-bound-session",
                    "company_id": "company_demo",
                    "actor_id": "teams-user-employee-1",
                    "actor_type": "user",
                    "channel": "team_bot",
                },
                {
                    "id": "teams:chat:employee-2-session",
                    "company_id": "company_demo",
                    "actor_id": "user_employee_2",
                    "actor_type": "user",
                    "channel": "team_bot",
                },
                {
                    "id": "teams:chat:department-head-session",
                    "company_id": "company_demo",
                    "actor_id": "user_department_head_1",
                    "actor_type": "user",
                    "channel": "team_bot",
                },
                {
                    "id": "teams:chat:department-head-bound-session",
                    "company_id": "company_demo",
                    "actor_id": "teams-user-department-head-1",
                    "actor_type": "user",
                    "channel": "team_bot",
                },
                {
                    "id": "web:desktop:employee-session",
                    "company_id": "company_demo",
                    "actor_id": "user_employee_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": "web:desktop:employee-2-session",
                    "company_id": "company_demo",
                    "actor_id": "user_employee_2",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": "web:desktop:department-head-session",
                    "company_id": "company_demo",
                    "actor_id": "user_department_head_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": "teams:chat:finance-session",
                    "company_id": "company_demo",
                    "actor_id": "user_finance_1",
                    "actor_type": "user",
                    "channel": "team_bot",
                },
                {
                    "id": "web:desktop:owner-session",
                    "company_id": "company_demo",
                    "actor_id": "user_owner_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": "web:desktop:finance-other-session",
                    "company_id": "company_other",
                    "actor_id": "user_finance_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": "share:reviewer-session",
                    "company_id": "company_demo",
                    "actor_id": "external_reviewer_1",
                    "actor_type": "reviewer",
                    "channel": "share",
                },
                {
                    "id": "system:session",
                    "company_id": "company_demo",
                    "actor_id": "system",
                    "actor_type": "system",
                    "channel": "system",
                },
            ],
        )
        connection.execute(
            teams_user_bindings.insert().values(
                id="binding_employee_1",
                company_id="company_demo",
                user_id="user_employee_1",
                teams_user_id="teams-user-employee-1",
                teams_tenant_id="tenant-employee",
                teams_object_id="object-employee",
                teams_conversation_id="conversation-employee",
                teams_user_name="Employee One",
                conversation_reference={
                    "service_url": "https://service.example.com",
                    "conversation_id": "conversation-employee",
                },
            )
        )
        connection.execute(
            teams_user_bindings.insert().values(
                id="binding_department_head_1",
                company_id="company_demo",
                user_id="user_department_head_1",
                teams_user_id="teams-user-department-head-1",
                teams_tenant_id="tenant-department-head",
                teams_object_id="object-department-head",
                teams_conversation_id="conversation-department-head",
                teams_user_name="Department Head One",
                conversation_reference={
                    "service_url": "https://service.example.com",
                    "conversation_id": "conversation-department-head",
                },
            )
        )
    engine.dispose()
    monkeypatch.delenv("AUTH_ENABLED", raising=False)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("KEEYA_SOURCE_FILE_STORE_DIR", str(store_root))
    reset_engine_cache()
    return database_url, store_root


@pytest.fixture()
def source_file_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[TestClient, str, Path]]:
    database_url, store_root = _bootstrap_source_file_db(tmp_path, monkeypatch)
    client = TestClient(create_app())
    try:
        yield client, database_url, store_root
    finally:
        reset_engine_cache()


def _auth_headers(
    *,
    actor_id: str = "user_finance_1",
    role: str = "finance",
    channel: str = "desktop",
    company_id: str = "company_demo",
) -> dict[str, str]:
    session_id = {
        ("user_finance_1", "desktop", "company_demo"): "local:desktop:user_finance_1",
        ("user_finance_1", "desktop", "company_other"): "web:desktop:finance-other-session",
        ("user_finance_1", "team_bot", "company_demo"): "teams:chat:finance-session",
        ("user_employee_1", "desktop", "company_demo"): "web:desktop:employee-session",
        ("user_employee_2", "desktop", "company_demo"): "web:desktop:employee-2-session",
        ("user_employee_1", "team_bot", "company_demo"): "teams:chat:employee-session",
        ("user_employee_2", "team_bot", "company_demo"): "teams:chat:employee-2-session",
        (
            "user_department_head_1",
            "desktop",
            "company_demo",
        ): "web:desktop:department-head-session",
        (
            "user_department_head_1",
            "team_bot",
            "company_demo",
        ): "teams:chat:department-head-session",
        ("user_owner_1", "desktop", "company_demo"): "web:desktop:owner-session",
        ("external_reviewer_1", "share", "company_demo"): "share:reviewer-session",
        ("system", "system", "company_demo"): "system:session",
    }.get((actor_id, channel, company_id))
    return {
        **({"X-Keeya-Session-Id": session_id} if session_id is not None else {}),
        "X-Keeya-Local-Actor-Id": actor_id,
        "X-Keeya-Local-User-Id": actor_id,
        "X-Keeya-Local-Role": role,
        "X-Keeya-Local-Channel": channel,
        "X-Keeya-Local-Company-Id": company_id,
    }


def _upload(
    client: TestClient,
    body: bytes,
    *,
    filename: str = "invoice.pdf",
    content_type: str | None = "application/pdf",
    source_channel: str = "desktop",
    actor_id: str = "user_finance_1",
    role: str = "finance",
    channel: str = "desktop",
    company_id: str = "company_demo",
    auth_actor_id: str | None = None,
    auth_role: str | None = None,
    auth_channel: str | None = None,
    auth_company_id: str | None = None,
    checksum: str | None = None,
    session_id: str | None = None,
) -> Any:
    headers = _auth_headers(
        actor_id=auth_actor_id or actor_id,
        role=auth_role or role,
        channel=auth_channel or channel,
        company_id=auth_company_id or company_id,
    )
    if content_type is not None:
        headers["Content-Type"] = content_type
    headers["X-Keeya-Source-Filename"] = filename
    if session_id is not None:
        headers["X-Keeya-Session-Id"] = session_id
    if checksum is not None:
        headers["X-Keeya-Content-Sha256"] = checksum
    return client.post(
        "/source-files",
        params={
            "source_channel": source_channel,
            "actor_id": actor_id,
            "role": role,
            "channel": channel,
            "company_id": company_id,
        },
        headers=headers,
        content=body,
    )


def _source_file_rows(database_url: str) -> list[Mapping[str, object]]:
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            return list(
                connection.execute(select(source_files).order_by(source_files.c.created_at))
                .mappings()
                .all()
            )
    finally:
        engine.dispose()


def _stored_files(store_root: Path) -> list[Path]:
    if not store_root.exists():
        return []
    return sorted(path for path in store_root.rglob("*") if path.is_file())


def _count_source_files(database_url: str) -> int:
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            count = connection.execute(
                select(func.count()).select_from(source_files)
            ).scalar_one()
            return int(count)
    finally:
        engine.dispose()


def _ocr_job_rows(database_url: str) -> list[Mapping[str, object]]:
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            return list(
                connection.execute(
                    select(jobs)
                    .where(jobs.c.job_type == "invoice_ocr")
                    .order_by(jobs.c.created_at, jobs.c.id)
                )
                .mappings()
                .all()
            )
    finally:
        engine.dispose()


def _set_source_file_created_at(
    database_url: str,
    source_file_id: str,
    created_at: datetime,
) -> None:
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                source_files.update()
                .where(source_files.c.id == source_file_id)
                .values(created_at=created_at)
            )
    finally:
        engine.dispose()


def test_create_app_registers_raw_upload_without_python_multipart(
    source_file_client: tuple[TestClient, str, Path],
) -> None:
    """
    测试说明：
    测试场景标识：
    test_create_app_registers_raw_upload_without_python_multipart
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client, _, _ = source_file_client

    response = _upload(client, PDF_BYTES)

    assert response.status_code == 201
    payload = response.json()
    assert payload["source_file_id"]
    assert payload["mime_type"] == "application/pdf"
    assert payload["file_size"] == len(PDF_BYTES)
    assert payload["checksum"] == hashlib.sha256(PDF_BYTES).hexdigest()
    assert payload["idempotent_reused"] is False


def test_utf8_encoded_source_filename_header_decodes_before_intake() -> None:
    """
    测试说明：
    测试场景标识：
    test_utf8_encoded_source_filename_header_decodes_before_intake
    确认聊天附件上传链路可安全携带中文文件名，后端还原后再进入 source_file 判定。
    若失败通常说明浏览器 header 编码协议或服务端 metadata 解析出现回归。
    """

    assert (
        _decode_source_filename_header(
            "UTF-8''%E9%98%BF%E9%87%8C%E4%BA%913%E6%9C%88%E5%8F%91%E7%A5%A8.pdf"
        )
        == "阿里云3月发票.pdf"
    )


def test_upload_persists_original_filename_and_download_uses_it(
    source_file_client: tuple[TestClient, str, Path],
) -> None:
    """
    测试说明：
    测试场景标识：
    test_upload_persists_original_filename_and_download_uses_it
    确认用户上传文件名进入正式 source_files 字段，后续读取和下载不再依赖聊天 metadata。
    若失败通常说明 original_filename 契约、清洗或下载响应头出现回归。
    """
    client, database_url, _ = source_file_client

    response = _upload(
        client,
        PDF_BYTES,
        filename="C:\\Users\\finance\\invoce Maik Bollig-1.pdf",
        content_type="application/pdf",
    )

    assert response.status_code == 201
    payload = response.json()
    assert payload["original_filename"] == "invoce Maik Bollig-1.pdf"
    rows = _source_file_rows(database_url)
    assert rows[0]["original_filename"] == "invoce Maik Bollig-1.pdf"

    detail_response = client.get(
        f"/source-files/{payload['source_file_id']}",
        headers=_auth_headers(),
    )
    assert detail_response.status_code == 200
    assert detail_response.json()["original_filename"] == "invoce Maik Bollig-1.pdf"

    download_response = client.get(
        f"/source-files/{payload['source_file_id']}/download",
        headers=_auth_headers(),
    )
    assert download_response.status_code == 200
    assert 'filename="invoce Maik Bollig-1.pdf"' in download_response.headers[
        "content-disposition"
    ]


def test_upload_persists_metadata_local_file_and_allows_ocr_reference(
    source_file_client: tuple[TestClient, str, Path],
) -> None:
    """
    测试说明：
    测试场景标识：
    test_upload_persists_metadata_local_file_and_allows_ocr_reference
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client, database_url, store_root = source_file_client

    upload_response = _upload(client, CSV_BYTES, filename="statement.csv", content_type="text/csv")

    assert upload_response.status_code == 201
    upload_payload = upload_response.json()
    rows = _source_file_rows(database_url)
    assert len(rows) == 1
    assert rows[0]["company_id"] == "company_demo"
    assert rows[0]["source_channel"] == "desktop"
    assert rows[0]["mime_type"] == "text/csv"
    assert rows[0]["file_size"] == len(CSV_BYTES)
    assert rows[0]["checksum"] == hashlib.sha256(CSV_BYTES).hexdigest()
    assert rows[0]["uploader_id"] == "user_finance_1"
    assert rows[0]["original_filename"] == "statement.csv"
    stored_path = store_root / str(rows[0]["storage_key"])
    assert stored_path.read_bytes() == CSV_BYTES

    ocr_response = client.post(
        "/ocr/parse-invoice",
        headers=_auth_headers(),
        json={
            "source_file_id": upload_payload["source_file_id"],
            "source_channel": "desktop",
            "actor_id": "user_finance_1",
            "role": "finance",
            "channel": "desktop",
            "locale": "fr-FR",
            "company_id": "company_demo",
        },
    )

    assert ocr_response.status_code == 202
    assert ocr_response.json()["business_ref_id"] == upload_payload["source_file_id"]
    assert ocr_response.json()["task_state"] == "queued"
    assert _count_source_files(database_url) == 1


def test_repeated_checksum_reuses_existing_row_in_same_company(
    source_file_client: tuple[TestClient, str, Path],
) -> None:
    """
    测试说明：
    测试场景标识：
    test_repeated_checksum_reuses_existing_row_in_same_company
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client, database_url, store_root = source_file_client

    first = _upload(client, PDF_BYTES, filename="first-upload.pdf")
    second = _upload(client, PDF_BYTES, filename="second-upload.pdf")

    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json()["idempotent_reused"] is True
    assert second.json()["source_file_id"] == first.json()["source_file_id"]
    assert first.json()["original_filename"] == "first-upload.pdf"
    assert second.json()["original_filename"] == "first-upload.pdf"
    assert _source_file_rows(database_url)[0]["original_filename"] == "first-upload.pdf"
    assert _count_source_files(database_url) == 1
    assert len(_stored_files(store_root)) == 1


def test_repeated_uploaded_statement_auto_dispatch_reuses_succeeded_job(
    source_file_client: tuple[TestClient, str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_repeated_uploaded_statement_auto_dispatch_reuses_succeeded_job
    确认 source-files 幂等复用同一原始文件后，自动派单返回既有成功流水任务。
    若失败通常说明成功 checksum 复用又被误映射成 dispatch_failed。
    """
    client, database_url, store_root = source_file_client
    statement_bytes = _read_bank_statement_fixture_bytes("bank_statement_pass.csv")
    # 中文注释：本用例只验证 source_file checksum 复用能拿回同一个已成功
    # bank_statement_parse 任务；Verifier 降级阻断由独立测试覆盖，这里固定为 PASS。
    monkeypatch.setattr(
        "keeya_api.infra.bank_statement_task.processing.evaluate_sync_verifier_gate",
        lambda **_kwargs: SyncVerifierGateDecision(
            allow_write=True,
            verification_status=VerificationStatus.PASS,
            reason_codes=("verifier_passed",),
            degraded=False,
            provider_error_code=None,
            human_review_required=False,
            evidence={"verdict": "PASS", "reason_codes": ["verifier_passed"]},
        ),
    )

    first = _upload(
        client,
        statement_bytes,
        filename="bank_statement.csv",
        content_type="text/csv",
        session_id="local:desktop:user_finance_1",
    )
    first_payload = first.json()
    from keeya_worker.runtime import bank_statement as bank_statement_runtime

    assert first.status_code == 201
    assert first_payload["auto_dispatched_job"]["job_type"] == "bank_statement_parse"
    assert first_payload["auto_dispatched_job"]["task_state"] == "queued"
    assert bank_statement_runtime.process_queued_bank_statement_job(
        first_payload["auto_dispatched_job"]["job_id"]
    )

    second = _upload(
        client,
        statement_bytes,
        filename="bank_statement.csv",
        content_type="text/csv",
        session_id="local:desktop:user_finance_1",
    )
    second_payload = second.json()

    assert second.status_code == 200
    assert second_payload["idempotent_reused"] is True
    assert second_payload["source_file_id"] == first_payload["source_file_id"]
    assert second_payload.get("auto_dispatch_skipped") is None
    assert second_payload["auto_dispatched_job"]["job_id"] == first_payload[
        "auto_dispatched_job"
    ]["job_id"]
    assert second_payload["auto_dispatched_job"]["job_type"] == "bank_statement_parse"
    assert second_payload["auto_dispatched_job"]["task_state"] == "succeeded"
    assert _count_source_files(database_url) == 1
    assert len(_stored_files(store_root)) == 1


def test_missing_storage_reupload_restores_object_and_reuses_succeeded_job(
    source_file_client: tuple[TestClient, str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_missing_storage_reupload_restores_object_and_reuses_succeeded_job
    确认历史 source_file object 缺失时，同文件重传会恢复原 object，
    并继续复用既有成功流水任务，不回退成 409 blocker。
    """
    client, database_url, store_root = source_file_client
    statement_bytes = _read_bank_statement_fixture_bytes("bank_statement_pass.csv")
    monkeypatch.setattr(
        "keeya_api.infra.bank_statement_task.processing.evaluate_sync_verifier_gate",
        lambda **_kwargs: SyncVerifierGateDecision(
            allow_write=True,
            verification_status=VerificationStatus.PASS,
            reason_codes=("verifier_passed",),
            degraded=False,
            provider_error_code=None,
            human_review_required=False,
            evidence={"verdict": "PASS", "reason_codes": ["verifier_passed"]},
        ),
    )

    first = _upload(
        client,
        statement_bytes,
        filename="bank_statement.csv",
        content_type="text/csv",
        session_id="local:desktop:user_finance_1",
    )
    first_payload = first.json()
    from keeya_worker.runtime import bank_statement as bank_statement_runtime

    assert first.status_code == 201
    assert bank_statement_runtime.process_queued_bank_statement_job(
        first_payload["auto_dispatched_job"]["job_id"]
    )

    stored_path = store_root / str(first_payload["storage_key"])
    stored_path.unlink()
    assert _stored_files(store_root) == []

    second = _upload(
        client,
        statement_bytes,
        filename="bank_statement.csv",
        content_type="text/csv",
        session_id="local:desktop:user_finance_1",
    )
    second_payload = second.json()

    assert second.status_code == 200
    assert second_payload["idempotent_reused"] is True
    assert second_payload["source_file_id"] == first_payload["source_file_id"]
    assert second_payload["auto_dispatched_job"]["job_id"] == first_payload[
        "auto_dispatched_job"
    ]["job_id"]
    assert second_payload["auto_dispatched_job"]["task_state"] == "succeeded"
    assert _count_source_files(database_url) == 1
    assert len(_stored_files(store_root)) == 1
    assert stored_path.is_file()
    assert stored_path.read_bytes() == statement_bytes


def test_same_checksum_is_company_scoped_and_cross_company_access_is_not_found(
    source_file_client: tuple[TestClient, str, Path],
) -> None:
    """
    测试说明：
    测试场景标识：
    test_same_checksum_is_company_scoped_and_cross_company_access_is_not_found
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client, database_url, _ = source_file_client

    first = _upload(client, PNG_BYTES, filename="receipt.png", content_type="image/png")
    second = _upload(
        client,
        PNG_BYTES,
        filename="receipt.png",
        content_type="image/png",
        actor_id="user_finance_1",
        company_id="company_other",
        auth_company_id="company_other",
    )

    assert first.status_code == 201
    assert second.status_code == 201
    assert first.json()["source_file_id"] != second.json()["source_file_id"]
    assert _count_source_files(database_url) == 2
    cross_company = client.get(
        f"/source-files/{second.json()['source_file_id']}",
        headers=_auth_headers(company_id="company_demo"),
    )
    assert cross_company.status_code == 404
    assert cross_company.json()["detail"]["reason_code"] == "SOURCE_FILE_NOT_FOUND"


def test_employee_can_download_own_team_bot_upload_but_not_other_employee_file(
    source_file_client: tuple[TestClient, str, Path],
) -> None:
    """
    测试说明：
    测试场景标识：
    test_employee_can_download_own_team_bot_upload_but_not_other_employee_file
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client, _, _ = source_file_client

    own_upload = _upload(
        client,
        JPEG_BYTES,
        filename="receipt.jpg",
        content_type="image/jpeg",
        source_channel="team_bot",
        actor_id="user_employee_1",
        role="employee",
        channel="team_bot",
    )
    other_upload = _upload(
        client,
        PNG_BYTES,
        filename="other-receipt.png",
        content_type="image/png",
        source_channel="team_bot",
        actor_id="user_employee_2",
        role="employee",
        channel="team_bot",
    )

    assert own_upload.status_code == 201
    assert own_upload.json()["auto_dispatched_job"]["job_type"] == "invoice_ocr"
    assert own_upload.json()["auto_dispatched_job"]["task_state"] == "queued"
    assert other_upload.status_code == 201
    assert other_upload.json()["auto_dispatched_job"]["job_type"] == "invoice_ocr"
    own_download = client.get(
        f"/source-files/{own_upload.json()['source_file_id']}/download",
        headers=_auth_headers(
            actor_id="user_employee_1",
            role="employee",
            channel="team_bot",
        ),
    )
    denied_download = client.get(
        f"/source-files/{other_upload.json()['source_file_id']}/download",
        headers=_auth_headers(
            actor_id="user_employee_1",
            role="employee",
            channel="team_bot",
        ),
    )

    assert own_download.status_code == 200
    assert own_download.content == JPEG_BYTES
    assert own_download.headers["content-type"].startswith("image/jpeg")
    assert denied_download.status_code == 403
    assert denied_download.json()["detail"]["reason_code"] == "SOURCE_FILE_FORBIDDEN"


@pytest.mark.parametrize(
    ("actor_id", "role", "filename", "body", "content_type"),
    [
        ("user_employee_1", "employee", "desktop-receipt.jpg", JPEG_BYTES, "image/jpeg"),
        (
            "user_department_head_1",
            "department_head",
            "desktop-manager-receipt.png",
            PNG_BYTES,
            "image/png",
        ),
    ],
)
def test_self_service_roles_can_upload_and_download_own_desktop_receipt(
    source_file_client: tuple[TestClient, str, Path],
    actor_id: str,
    role: str,
    filename: str,
    body: bytes,
    content_type: str,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_self_service_roles_can_upload_and_download_own_desktop_receipt
    确认网页主聊天放开员工/部门负责人上传后，后端仍只允许其读取本人上传的原始材料。
    若失败通常说明桌面自助报销上传或 self-scope 读取边界出现回归。
    """
    client, _, _ = source_file_client

    own_upload = _upload(
        client,
        body,
        filename=filename,
        content_type=content_type,
        source_channel="desktop",
        actor_id=actor_id,
        role=role,
        channel="desktop",
    )
    other_upload = _upload(
        client,
        PNG_BYTES,
        filename="other-desktop-receipt.png",
        content_type="image/png",
        source_channel="desktop",
        actor_id="user_employee_2",
        role="employee",
        channel="desktop",
    )

    assert own_upload.status_code == 201
    assert own_upload.json()["auto_dispatched_job"]["job_type"] == "invoice_ocr"
    assert own_upload.json()["auto_dispatched_job"]["task_state"] == "queued"
    assert other_upload.status_code == 201
    assert other_upload.json()["auto_dispatched_job"]["job_type"] == "invoice_ocr"
    own_download = client.get(
        f"/source-files/{own_upload.json()['source_file_id']}/download",
        headers=_auth_headers(
            actor_id=actor_id,
            role=role,
            channel="desktop",
        ),
    )
    denied_download = client.get(
        f"/source-files/{other_upload.json()['source_file_id']}/download",
        headers=_auth_headers(
            actor_id=actor_id,
            role=role,
            channel="desktop",
        ),
    )

    assert own_download.status_code == 200
    assert own_download.content == body
    assert denied_download.status_code == 403
    assert denied_download.json()["detail"]["reason_code"] == "SOURCE_FILE_FORBIDDEN"


def test_real_auth_team_bot_upload_uses_bound_user_id_for_uploader_scope(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_real_auth_team_bot_upload_uses_bound_user_id_for_uploader_scope
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url, _ = _bootstrap_source_file_db(tmp_path, monkeypatch)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    reset_engine_cache()
    client = TestClient(create_app())

    session_headers = {
        "X-Keeya-Session-Id": "teams:chat:employee-bound-session",
        "X-Keeya-Source-Filename": "receipt.jpg",
        "Content-Type": "image/jpeg",
    }
    upload = client.post(
        "/source-files",
        params={
            "source_channel": "team_bot",
            "actor_id": "teams-user-employee-1",
            "role": "employee",
            "channel": "team_bot",
            "company_id": "company_demo",
        },
        headers=session_headers,
        content=JPEG_BYTES,
    )
    rows = _source_file_rows(database_url)
    download = client.get(
        f"/source-files/{upload.json()['source_file_id']}/download",
        headers={"X-Keeya-Session-Id": "teams:chat:employee-bound-session"},
    )

    assert upload.status_code == 201
    assert rows[0]["uploader_id"] == "user_employee_1"
    assert download.status_code == 200
    assert download.content == JPEG_BYTES


def test_real_auth_owner_desktop_can_upload_source_file_for_main_chat(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_real_auth_owner_desktop_can_upload_source_file_for_main_chat
    确认桌面端 owner 会话在主聊天附件上传时能创建 SourceFile 留存事实。
    若失败通常说明主聊天附件上传被角色守卫错误拦截。
    """
    database_url, _ = _bootstrap_source_file_db(tmp_path, monkeypatch)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    reset_engine_cache()
    client = TestClient(create_app())

    upload = client.post(
        "/source-files",
        params={
            "source_channel": "desktop",
            "actor_id": "user_owner_1",
            "role": "owner",
            "channel": "desktop",
            "company_id": "company_demo",
        },
        headers={
            "X-Keeya-Session-Id": "web:desktop:owner-session",
            "X-Keeya-Source-Filename": "invoice.pdf",
            "Content-Type": "application/pdf",
        },
        content=PDF_BYTES,
    )
    rows = _source_file_rows(database_url)

    assert upload.status_code == 201
    assert upload.json()["source_file_id"]
    assert rows[0]["uploader_id"] == "user_owner_1"


def test_real_auth_owner_desktop_upload_bank_statement_auto_dispatches(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_real_auth_owner_desktop_upload_bank_statement_auto_dispatches
    确认桌面端 owner 上传流水文件时会按 finance 兼容身份进入银行流水任务派单。
    若失败通常说明 bank statement runtime 角色归一化把 owner 错误排除。
    """
    database_url, _ = _bootstrap_source_file_db(tmp_path, monkeypatch)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    reset_engine_cache()
    client = TestClient(create_app())

    upload = client.post(
        "/source-files",
        params={
            "source_channel": "desktop",
            "actor_id": "user_owner_1",
            "role": "owner",
            "channel": "desktop",
            "company_id": "company_demo",
        },
        headers={
            "X-Keeya-Session-Id": "web:desktop:owner-session",
            "X-Keeya-Source-Filename": "fr_bank_statement_demo.csv",
            "Content-Type": "text/csv",
        },
        content=(
            b"date,description,amount,currency\n"
            b"2026-03-01,Cloud service,-12.50,EUR\n"
        ),
    )
    payload = upload.json()

    assert upload.status_code == 201
    assert payload.get("auto_dispatch_skipped") is None
    assert payload["auto_dispatched_job"]["job_type"] == "bank_statement_parse"
    assert payload["auto_dispatched_job"]["task_state"] == "queued"


def test_department_head_team_bot_can_upload_and_read_own_source_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_department_head_team_bot_can_upload_and_read_own_source_file
    确认新增 department_head 角色仍可沿用员工侧 Teams 报销入口上传并读取自己的材料。
    若失败通常说明角色统一后把部门负责人错误排除在自助报销链路之外。
    """
    _bootstrap_source_file_db(tmp_path, monkeypatch)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    reset_engine_cache()
    client = TestClient(create_app())

    upload = client.post(
        "/source-files",
        params={
            "source_channel": "team_bot",
            "actor_id": "teams-user-department-head-1",
            "role": "department_head",
            "channel": "team_bot",
            "company_id": "company_demo",
        },
        headers={
            "X-Keeya-Session-Id": "teams:chat:department-head-bound-session",
            "X-Keeya-Source-Filename": "receipt.jpg",
            "Content-Type": "image/jpeg",
        },
        content=JPEG_BYTES,
    )

    assert upload.status_code == 201
    source_file_id = upload.json()["source_file_id"]

    read = client.get(
        f"/source-files/{source_file_id}",
        headers={
            "X-Keeya-Session-Id": "teams:chat:department-head-bound-session",
        },
    )
    download = client.get(
        f"/source-files/{source_file_id}/download",
        headers={
            "X-Keeya-Session-Id": "teams:chat:department-head-bound-session",
        },
    )

    assert read.status_code == 200
    assert download.status_code == 200


def test_owner_can_read_and_upload_desktop_source_file(
    source_file_client: tuple[TestClient, str, Path],
) -> None:
    """
    测试说明：
    测试场景标识：
    test_owner_can_read_and_upload_desktop_source_file
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client, _, _ = source_file_client

    upload = _upload(client, PDF_BYTES)
    owner_read = client.get(
        f"/source-files/{upload.json()['source_file_id']}",
        headers=_auth_headers(actor_id="user_owner_1", role="owner"),
    )
    owner_upload = _upload(
        client,
        PDF_BYTES + b"owner",
        actor_id="user_owner_1",
        role="owner",
    )

    assert upload.status_code == 201
    assert owner_read.status_code == 200
    assert owner_read.json()["source_file_id"] == upload.json()["source_file_id"]
    assert owner_upload.status_code == 201
    assert owner_upload.json()["source_file_id"]


def test_finance_desktop_can_upload_reimbursement_receipt(
    source_file_client: tuple[TestClient, str, Path],
) -> None:
    """
    测试说明：
    测试场景标识：
    test_finance_desktop_can_upload_reimbursement_receipt
    确认 finance 作为公司财务人员也可以在网页主聊天上传自己的报销票据；
    该入口不再把“财务人员”只理解为替公司上传企业文件。
    """
    client, _, _ = source_file_client

    upload = _upload(
        client,
        PDF_BYTES + b"finance-reimbursement",
        filename="finance-reimbursement.pdf",
        content_type="application/pdf",
        actor_id="user_finance_1",
        role="finance",
        channel="desktop",
    )

    assert upload.status_code == 201
    assert upload.json()["source_file_id"]
    assert upload.json()["original_filename"] == "finance-reimbursement.pdf"


def test_finance_team_bot_can_read_and_download_company_file(
    source_file_client: tuple[TestClient, str, Path],
) -> None:
    """
    测试说明：
    测试场景标识：
    test_finance_team_bot_can_read_and_download_company_file
    确认 finance/owner 对 source_file 的企业级读取不按桌面或 Teams 端区分；
    端入口只影响动作承接，不能把 finance team_bot 降级成员工 self-scope。
    """
    client, _, _ = source_file_client

    upload = _upload(client, PDF_BYTES)
    metadata_response = client.get(
        f"/source-files/{upload.json()['source_file_id']}",
        headers=_auth_headers(role="finance", channel="team_bot"),
    )
    download_response = client.get(
        f"/source-files/{upload.json()['source_file_id']}/download",
        headers=_auth_headers(role="finance", channel="team_bot"),
    )

    assert upload.status_code == 201
    assert metadata_response.status_code == 200
    assert metadata_response.json()["source_file_id"] == upload.json()["source_file_id"]
    assert download_response.status_code == 200
    assert download_response.content == PDF_BYTES


def test_validation_errors_are_stable_and_cleanup_local_files(
    source_file_client: tuple[TestClient, str, Path],
) -> None:
    """
    测试说明：
    测试场景标识：
    test_validation_errors_are_stable_and_cleanup_local_files
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client, _, store_root = source_file_client

    empty = _upload(client, b"")
    missing_content_type = _upload(client, PDF_BYTES, content_type=None)
    bad_mime = _upload(client, b"not a pdf", filename="bad.pdf", content_type="application/pdf")
    malformed_heic = _upload(
        client,
        b"not a real image payload ftypheic text",
        filename="fake.heic",
        content_type="image/heic",
    )
    bad_checksum = _upload(client, PDF_BYTES, checksum="0" * 64)
    auth_mismatch = _upload(
        client,
        PDF_BYTES,
        company_id="company_other",
        auth_company_id="company_demo",
    )

    assert empty.status_code == 422
    assert empty.json()["detail"]["reason_code"] == "SOURCE_FILE_EMPTY"
    assert missing_content_type.status_code == 422
    assert missing_content_type.json()["detail"]["reason_code"] == "SOURCE_FILE_MIME_UNSUPPORTED"
    assert bad_mime.status_code == 422
    assert bad_mime.json()["detail"]["reason_code"] == "SOURCE_FILE_MIME_UNSUPPORTED"
    assert malformed_heic.status_code == 422
    assert malformed_heic.json()["detail"]["reason_code"] == "SOURCE_FILE_MIME_UNSUPPORTED"
    assert bad_checksum.status_code == 422
    assert bad_checksum.json()["detail"]["reason_code"] == "SOURCE_FILE_CHECKSUM_MISMATCH"
    assert auth_mismatch.status_code == 403
    assert auth_mismatch.json()["detail"]["reason_code"] == "SOURCE_FILE_AUTH_MISMATCH"
    assert _stored_files(store_root) == []


def test_repeated_checksum_from_different_employees_keeps_separate_self_scoped_rows(
    source_file_client: tuple[TestClient, str, Path],
) -> None:
    """
    测试说明：
    测试场景标识：
    test_repeated_checksum_from_different_employees_keeps_separate_self_scoped_rows
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client, database_url, _ = source_file_client

    first = _upload(
        client,
        JPEG_BYTES,
        filename="shared-receipt.jpg",
        content_type="image/jpeg",
        source_channel="team_bot",
        actor_id="user_employee_1",
        role="employee",
        channel="team_bot",
    )
    second = _upload(
        client,
        JPEG_BYTES,
        filename="shared-receipt.jpg",
        content_type="image/jpeg",
        source_channel="team_bot",
        actor_id="user_employee_2",
        role="employee",
        channel="team_bot",
    )
    _set_source_file_created_at(
        database_url,
        first.json()["source_file_id"],
        datetime(2026, 4, 16, 0, 0, 0),
    )
    _set_source_file_created_at(
        database_url,
        second.json()["source_file_id"],
        datetime(2026, 4, 16, 0, 0, 1),
    )
    second_reupload = _upload(
        client,
        JPEG_BYTES,
        filename="shared-receipt.jpg",
        content_type="image/jpeg",
        source_channel="team_bot",
        actor_id="user_employee_2",
        role="employee",
        channel="team_bot",
    )

    assert first.status_code == 201
    assert second.status_code == 201
    assert second_reupload.status_code == 200
    assert first.json()["source_file_id"] != second.json()["source_file_id"]
    assert second.json()["idempotent_reused"] is False
    assert second_reupload.json()["source_file_id"] == second.json()["source_file_id"]
    assert second_reupload.json()["idempotent_reused"] is True
    assert _count_source_files(database_url) == 2


def test_same_checksum_desktop_employee_upload_creates_own_ocr_job(
    source_file_client: tuple[TestClient, str, Path],
) -> None:
    """
    测试说明：
    测试场景标识：
    test_same_checksum_desktop_employee_upload_creates_own_ocr_job
    确认网页主聊天里不同员工上传同一张发票时，OCR job 不能复用其它 uploader 的
    source_file；否则审批草稿会绑定新 source_file，却查不到自己的 OCR 结果。
    若失败通常说明 checksum 复用又绕过了报销草稿 evidence 绑定边界。
    """
    client, database_url, _ = source_file_client

    first = _upload(
        client,
        JPEG_BYTES,
        filename="shared-desktop-receipt.jpg",
        content_type="image/jpeg",
        source_channel="desktop",
        actor_id="user_employee_1",
        role="employee",
        channel="desktop",
    )
    second = _upload(
        client,
        JPEG_BYTES,
        filename="shared-desktop-receipt.jpg",
        content_type="image/jpeg",
        source_channel="desktop",
        actor_id="user_employee_2",
        role="employee",
        channel="desktop",
    )

    assert first.status_code == 201
    assert second.status_code == 201
    assert first.json()["source_file_id"] != second.json()["source_file_id"]
    assert first.json()["auto_dispatched_job"]["job_id"] != second.json()[
        "auto_dispatched_job"
    ]["job_id"]
    ocr_jobs = _ocr_job_rows(database_url)
    assert len(ocr_jobs) == 2
    assert {row["business_ref_id"] for row in ocr_jobs} == {
        first.json()["source_file_id"],
        second.json()["source_file_id"],
    }


def test_desktop_and_team_bot_upload_limits_are_enforced(
    source_file_client: tuple[TestClient, str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_desktop_and_team_bot_upload_limits_are_enforced
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_api.application import source_file as source_file_app

    client, _, store_root = source_file_client
    assert source_file_app.DESKTOP_UPLOAD_LIMIT_BYTES == 50 * 1024 * 1024
    assert source_file_app.TEAM_BOT_UPLOAD_LIMIT_BYTES == 10 * 1024 * 1024
    monkeypatch.setattr(source_file_app, "DESKTOP_UPLOAD_LIMIT_BYTES", len(PDF_BYTES) - 1)
    monkeypatch.setattr(source_file_app, "TEAM_BOT_UPLOAD_LIMIT_BYTES", len(JPEG_BYTES) - 1)

    desktop_too_large = _upload(client, PDF_BYTES)
    team_bot_too_large = _upload(
        client,
        JPEG_BYTES,
        filename="receipt.jpg",
        content_type="image/jpeg",
        source_channel="team_bot",
        actor_id="user_employee_1",
        role="employee",
        channel="team_bot",
    )

    assert desktop_too_large.status_code == 413
    assert desktop_too_large.json()["detail"]["reason_code"] == "SOURCE_FILE_SIZE_EXCEEDED"
    assert team_bot_too_large.status_code == 413
    assert team_bot_too_large.json()["detail"]["reason_code"] == "SOURCE_FILE_SIZE_EXCEEDED"
    assert _stored_files(store_root) == []


@pytest.mark.parametrize(
    ("body", "filename", "content_type", "role", "actor_id", "source_channel", "channel"),
    [
        (
            CSV_BYTES,
            "statement.csv",
            "text/csv",
            "employee",
            "user_employee_1",
            "team_bot",
            "team_bot",
        ),
        (
            OFX_BYTES,
            "statement.ofx",
            "application/x-ofx",
            "employee",
            "user_employee_1",
            "team_bot",
            "team_bot",
        ),
        (
            PDF_BYTES,
            "bank_statement.pdf",
            "application/pdf",
            "employee",
            "user_employee_1",
            "team_bot",
            "team_bot",
        ),
        (
            CSV_BYTES,
            "department_statement.csv",
            "text/csv",
            "department_head",
            "user_department_head_1",
            "team_bot",
            "team_bot",
        ),
        (
            CSV_BYTES,
            "desktop_statement.csv",
            "text/csv",
            "employee",
            "user_employee_1",
            "desktop",
            "desktop",
        ),
        (
            CSV_BYTES,
            "desktop_department_statement.csv",
            "text/csv",
            "department_head",
            "user_department_head_1",
            "desktop",
            "desktop",
        ),
    ],
)
def test_employee_and_department_head_self_service_bank_statement_uploads_do_not_dispatch(
    source_file_client: tuple[TestClient, str, Path],
    body: bytes,
    filename: str,
    content_type: str,
    role: str,
    actor_id: str,
    source_channel: str,
    channel: str,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_employee_and_department_head_self_service_bank_statement_uploads_do_not_dispatch
    确认 employee/department_head 仍可把附件落为 source_file，但 CSV/OFX/银行 PDF
    不得进入银行流水解析，也不得回退到凭证 OCR，避免端入口绕过 finance/owner 权限。
    """
    client, _, _ = source_file_client

    response = _upload(
        client,
        body,
        filename=filename,
        content_type=content_type,
        source_channel=source_channel,
        actor_id=actor_id,
        role=role,
        channel=channel,
    )

    payload = response.json()
    assert response.status_code == 201
    assert payload.get("auto_dispatched_job") is None
    assert payload["auto_dispatch_skipped"]["reason_code"] == "bank_statement_forbidden"


def test_share_and_system_uploads_are_forbidden(
    source_file_client: tuple[TestClient, str, Path],
) -> None:
    """
    测试说明：
    测试场景标识：
    test_share_and_system_uploads_are_forbidden
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client, _, _ = source_file_client

    share_response = _upload(
        client,
        PDF_BYTES,
        source_channel="share",
        actor_id="external_reviewer_1",
        role="external_reviewer",
        channel="share",
    )
    system_response = _upload(
        client,
        PDF_BYTES,
        source_channel="system",
        actor_id="system",
        role="system",
        channel="system",
    )

    assert share_response.status_code == 403
    assert share_response.json()["detail"]["reason_code"] == "SOURCE_FILE_FORBIDDEN"
    assert system_response.status_code == 403
    assert system_response.json()["detail"]["reason_code"] == "SOURCE_FILE_FORBIDDEN"


def test_storage_and_db_failures_cleanup_unreferenced_files(
    source_file_client: tuple[TestClient, str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_storage_and_db_failures_cleanup_unreferenced_files
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_api.application import source_file as source_file_app
    from keeya_api.infra.source_file_store import (
        SourceFileDatabaseWriteError,
        SourceFileStorageWriteError,
    )

    client, _, store_root = source_file_client

    def fail_db_insert(**_: object) -> object:
        raise SourceFileDatabaseWriteError("forced db failure")

    original_insert = source_file_app.insert_source_file_record
    monkeypatch.setattr(source_file_app, "insert_source_file_record", fail_db_insert)
    db_failure = _upload(client, PDF_BYTES)
    assert db_failure.status_code == 500
    assert db_failure.json()["detail"]["reason_code"] == "SOURCE_FILE_DB_WRITE_FAILED"
    assert _stored_files(store_root) == []
    monkeypatch.setattr(source_file_app, "insert_source_file_record", original_insert)

    def fail_move(**_: object) -> None:
        raise SourceFileStorageWriteError("forced move failure")

    monkeypatch.setattr(source_file_app, "move_temp_upload_to_storage", fail_move)
    move_failure = _upload(client, PDF_BYTES)
    assert move_failure.status_code == 500
    assert move_failure.json()["detail"]["reason_code"] == "SOURCE_FILE_STORAGE_WRITE_FAILED"
    assert _stored_files(store_root) == []


def test_checksum_lookup_failure_cleans_temp_upload(
    source_file_client: tuple[TestClient, str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_checksum_lookup_failure_cleans_temp_upload
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_api.application import source_file as source_file_app
    from keeya_api.infra.source_file_store import SourceFileDatabaseWriteError

    _, _, store_root = source_file_client
    client = TestClient(create_app(), raise_server_exceptions=False)

    def fail_checksum_lookup(**_: object) -> object:
        raise SourceFileDatabaseWriteError("forced checksum lookup failure")

    monkeypatch.setattr(source_file_app, "list_source_files_by_checksum", fail_checksum_lookup)

    response = _upload(client, PDF_BYTES)

    assert response.status_code == 500
    assert response.json()["detail"]["reason_code"] == "SOURCE_FILE_DB_WRITE_FAILED"
    assert _stored_files(store_root) == []


def test_temp_upload_stream_os_error_cleans_partial_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_temp_upload_stream_os_error_cleans_partial_file
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_api.infra.source_file_store import (
        SourceFileStorageWriteError,
        write_upload_stream_to_temp,
    )

    store_root = tmp_path / "source_file_store"
    monkeypatch.setenv("KEEYA_SOURCE_FILE_STORE_DIR", str(store_root))

    async def broken_chunks() -> AsyncIterator[bytes]:
        yield b"partial-pdf-body"
        raise OSError("forced body stream failure")

    with pytest.raises(SourceFileStorageWriteError):
        asyncio.run(write_upload_stream_to_temp(broken_chunks(), limit_bytes=1024))

    assert _stored_files(store_root) == []


def test_supported_format_detection_uses_extension_content_type_and_magic(
    source_file_client: tuple[TestClient, str, Path],
) -> None:
    """
    测试说明：
    测试场景标识：
    test_supported_format_detection_uses_extension_content_type_and_magic
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client, database_url, _ = source_file_client

    cases = [
        (OFX_BYTES, "statement.ofx", "application/octet-stream", "application/x-ofx"),
        (HEIC_BYTES, "receipt.heic", "image/heic", "image/heic"),
        (CSV_BYTES, "statement.csv", "application/octet-stream", "text/csv"),
    ]
    for body, filename, content_type, expected_mime in cases:
        response = _upload(client, body, filename=filename, content_type=content_type)
        assert response.status_code == 201
        assert response.json()["mime_type"] == expected_mime

    assert _count_source_files(database_url) == len(cases)


def test_download_reports_storage_missing_and_checksum_mismatch(
    source_file_client: tuple[TestClient, str, Path],
) -> None:
    """
    测试说明：
    测试场景标识：
    test_download_reports_storage_missing_and_checksum_mismatch
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client, _, store_root = source_file_client

    missing_upload = _upload(client, PDF_BYTES)
    missing_path = store_root / missing_upload.json()["storage_key"]
    missing_path.unlink()
    missing_response = client.get(
        f"/source-files/{missing_upload.json()['source_file_id']}/download",
        headers=_auth_headers(),
    )

    mismatch_upload = _upload(client, PDF_BYTES + b"new")
    mismatch_path = store_root / mismatch_upload.json()["storage_key"]
    mismatch_path.write_bytes(b"tampered")
    mismatch_response = client.get(
        f"/source-files/{mismatch_upload.json()['source_file_id']}/download",
        headers=_auth_headers(),
    )

    assert missing_response.status_code == 404
    assert missing_response.json()["detail"]["reason_code"] == "SOURCE_FILE_STORAGE_MISSING"
    assert mismatch_response.status_code == 500
    assert (
        mismatch_response.json()["detail"]["reason_code"]
        == "SOURCE_FILE_STORED_CHECKSUM_MISMATCH"
    )
