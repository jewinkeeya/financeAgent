from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, update

from keeya_api.app import create_app
from keeya_api.infra.bank_statement_task_store import bank_statement_parse_records
from keeya_api.infra.database import reset_engine_cache
from migrations.schema import source_files, work_items
from tests.api.test_source_file_intake import (
    CSV_BYTES,
    _auth_headers,
    _bootstrap_source_file_db,
)
from tests.worker.test_bank_statement_worker_runtime import (
    _bootstrap_runtime_db,
    _check_result_rows,
    _read_fixture,
    _submit_parse_job,
)


@pytest.fixture()
def source_file_guard_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[TestClient, str, Path]]:
    database_url, store_root = _bootstrap_source_file_db(tmp_path, monkeypatch)
    client = TestClient(create_app())
    try:
        yield client, database_url, store_root
    finally:
        reset_engine_cache()


def _upload_statement(
    client: TestClient,
    body: bytes = CSV_BYTES,
    *,
    auto_dispatch: bool = False,
) -> object:
    headers = _auth_headers()
    headers["Content-Type"] = "text/csv"
    headers["X-Keeya-Source-Filename"] = "statement.csv"
    headers["X-Keeya-Session-Id"] = "local:desktop:user_finance_1"
    return client.post(
        "/source-files",
        params={
            "source_channel": "desktop",
            "actor_id": "user_finance_1",
            "role": "finance",
            "channel": "desktop",
            "company_id": "company_demo",
            "auto_dispatch": str(auto_dispatch).lower(),
        },
        headers=headers,
        content=body,
    )


def _source_file_rows(database_url: str) -> list[dict[str, object]]:
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            return [
                dict(row)
                for row in connection.execute(select(source_files).order_by(source_files.c.id))
                .mappings()
                .all()
            ]
    finally:
        engine.dispose()


def test_reuses_history_when_storage_object_is_readable(
    source_file_guard_client: tuple[TestClient, str, Path],
) -> None:
    """历史 source_file 对象仍可读时，checksum 幂等复用行为保持不变。"""

    client, database_url, _store_root = source_file_guard_client

    first = _upload_statement(client)
    second = _upload_statement(client)

    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json()["idempotent_reused"] is True
    assert second.json()["source_file_id"] == first.json()["source_file_id"]
    assert len(_source_file_rows(database_url)) == 1


def test_missing_storage_object_is_restored_and_reuses_existing_row(
    source_file_guard_client: tuple[TestClient, str, Path],
) -> None:
    """历史行存在但对象缺失时，同文件重传应恢复历史 object 并继续复用。"""

    client, database_url, store_root = source_file_guard_client
    first = _upload_statement(client)
    first_payload = first.json()
    missing_path = store_root / first_payload["storage_key"]
    missing_path.unlink()

    second = _upload_statement(client)

    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json()["idempotent_reused"] is True
    assert second.json()["source_file_id"] == first_payload["source_file_id"]
    assert missing_path.is_file()
    assert missing_path.read_bytes() == CSV_BYTES
    assert len(_source_file_rows(database_url)) == 1


def test_permission_error_uses_same_recoverable_storage_missing_branch(
    source_file_guard_client: tuple[TestClient, str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """storage HEAD 权限异常仍要阻断复用，避免把基础设施问题伪装成成功重传。"""

    from keeya_api.application import source_file_storage_guard

    client, database_url, _store_root = source_file_guard_client
    first = _upload_statement(client)
    first_payload = first.json()

    def deny_head(_record: object) -> object:
        raise PermissionError("denied")

    monkeypatch.setattr(source_file_storage_guard, "head_object", deny_head)

    second = _upload_statement(client)

    assert first.status_code == 201
    assert second.status_code == 409
    detail = second.json()["detail"]
    assert detail["reason_code"] == "STORAGE_OBJECT_MISSING"
    assert detail["blocked_source_file_id"] == first_payload["source_file_id"]
    assert "source_files/" not in str(detail)
    assert len(_source_file_rows(database_url)) == 1


def test_missing_storage_object_in_worker_retry_creates_reupload_work_item(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """worker 重试侧缺失 source snapshot 时创建 upload_missing_file 待办。"""

    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    job_id = _submit_parse_job(
        source_file_id="file_worker_stmt_1",
        file_name="bank_statement.csv",
        mime_type="text/csv",
        file_text=_read_fixture("bank_statement_pass.csv"),
    )

    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            update(bank_statement_parse_records)
            .where(
                bank_statement_parse_records.c.company_id == "company_demo",
                bank_statement_parse_records.c.source_file_id == "file_worker_stmt_1",
            )
            .values(source_file_json=None)
        )

    from keeya_worker.runtime import bank_statement as bank_statement_runtime

    assert bank_statement_runtime.process_queued_bank_statement_job(job_id) is True

    with engine.begin() as connection:
        work_item = (
            connection.execute(
                select(work_items).where(
                    work_items.c.job_id == job_id,
                    work_items.c.closed_at.is_(None),
                )
            )
            .mappings()
            .one()
        )
    engine.dispose()

    check_rows = _check_result_rows(job_id)
    assert work_item["required_action_type"] == "upload_missing_file"
    assert work_item["object_id"] == "file_worker_stmt_1"
    assert check_rows[-1]["reason_code"] == "STORAGE_OBJECT_MISSING"
    assert check_rows[-1]["details_json"]["blocker_surface"] == "storage"
    assert check_rows[-1]["details_json"]["recommended_action"] == "retry_after_fix"
