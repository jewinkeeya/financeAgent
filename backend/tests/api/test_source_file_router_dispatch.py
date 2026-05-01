from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select

from keeya_api.app import create_app
from keeya_api.application.source_file_dispatch_models import DispatchDecision, DispatchResult
from keeya_api.infra.database import reset_engine_cache
from migrations.schema import bank_accounts, jobs, source_files
from tests.api.test_source_file_intake import (
    CSV_BYTES,
    JPEG_BYTES,
    PDF_BYTES,
    _auth_headers,
    _bootstrap_source_file_db,
)


@pytest.fixture()
def source_file_dispatch_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[TestClient, str, Path]:
    database_url, store_root = _bootstrap_source_file_db(tmp_path, monkeypatch)
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                bank_accounts.insert().values(
                    id="bank_demo_1",
                    company_id="company_demo",
                    display_name="BNP Main Account",
                )
            )
    finally:
        engine.dispose()
    client = TestClient(create_app())
    try:
        yield client, database_url, store_root
    finally:
        reset_engine_cache()


def _upload(
    client: TestClient,
    body: bytes,
    *,
    filename: str = "invoice.pdf",
    content_type: str = "application/pdf",
    source_channel: str = "desktop",
    actor_id: str = "user_finance_1",
    role: str = "finance",
    channel: str = "desktop",
    company_id: str = "company_demo",
    task_kind: str | None = None,
    auto_dispatch: bool | None = None,
) -> Any:
    headers = _auth_headers(actor_id=actor_id, role=role, channel=channel, company_id=company_id)
    headers["X-Keeya-Session-Id"] = (
        "teams:chat:employee-session" if channel == "team_bot" else "local:desktop:user_finance_1"
    )
    headers["Content-Type"] = content_type
    headers["X-Keeya-Source-Filename"] = filename
    params: dict[str, object] = {
        "source_channel": source_channel,
        "actor_id": actor_id,
        "role": role,
        "channel": channel,
        "company_id": company_id,
    }
    if task_kind is not None:
        params["task_kind"] = task_kind
    if auto_dispatch is not None:
        params["auto_dispatch"] = str(auto_dispatch).lower()
    return client.post("/source-files", params=params, headers=headers, content=body)


def _job_count(database_url: str) -> int:
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            return int(connection.execute(select(func.count()).select_from(jobs)).scalar_one())
    finally:
        engine.dispose()


def _source_file_count(database_url: str) -> int:
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            count = connection.execute(
                select(func.count()).select_from(source_files)
            ).scalar_one()
            return int(count)
    finally:
        engine.dispose()


def test_upload_voucher_task_kind_auto_dispatches_invoice_ocr(
    source_file_dispatch_client: tuple[TestClient, str, Path],
) -> None:
    client, _, _ = source_file_dispatch_client

    response = _upload(client, PDF_BYTES, task_kind="voucher")

    assert response.status_code == 201
    payload = response.json()
    assert payload["auto_dispatched_job"]["job_type"] == "invoice_ocr"
    assert payload["auto_dispatched_job"]["task_state"] == "queued"


def test_upload_bank_statement_task_kind_auto_dispatches_statement_parse(
    source_file_dispatch_client: tuple[TestClient, str, Path],
) -> None:
    client, _, _ = source_file_dispatch_client

    response = _upload(
        client,
        CSV_BYTES,
        filename="statement.csv",
        content_type="text/csv",
        task_kind="bank_statement",
    )

    assert response.status_code == 201
    payload = response.json()
    assert payload["auto_dispatched_job"]["job_type"] == "bank_statement_parse"
    assert payload["auto_dispatched_job"]["task_state"] == "queued"


def test_upload_without_task_kind_uses_mime_fallback(
    source_file_dispatch_client: tuple[TestClient, str, Path],
) -> None:
    client, _, _ = source_file_dispatch_client

    response = _upload(client, JPEG_BYTES, filename="receipt.jpg", content_type="image/jpeg")

    assert response.status_code == 201
    assert response.json()["auto_dispatched_job"]["job_type"] == "invoice_ocr"


def test_upload_returns_needs_clarification_when_decision_cannot_route(
    source_file_dispatch_client: tuple[TestClient, str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from keeya_api.routers import source_files as source_files_router

    client, _, _ = source_file_dispatch_client
    monkeypatch.setattr(
        source_files_router.source_file_dispatch,
        "decide_dispatch",
        lambda *_args, **_kwargs: DispatchDecision(
            dispatch_kind="needs_clarification",
            job_type=None,
            reason_code="needs_clarification",
        ),
    )

    response = _upload(client, PDF_BYTES)

    assert response.status_code == 201
    assert response.json()["auto_dispatch_skipped"]["reason_code"] == "needs_clarification"


def test_upload_can_disable_auto_dispatch(
    source_file_dispatch_client: tuple[TestClient, str, Path],
) -> None:
    client, database_url, _ = source_file_dispatch_client

    response = _upload(client, PDF_BYTES, task_kind="voucher", auto_dispatch=False)

    assert response.status_code == 201
    assert response.json()["auto_dispatch_skipped"]["reason_code"] == "auto_dispatch_disabled"
    assert _job_count(database_url) == 0


def test_repeated_checksum_returns_existing_active_job_without_duplicate_submit(
    source_file_dispatch_client: tuple[TestClient, str, Path],
) -> None:
    client, database_url, _ = source_file_dispatch_client

    first = _upload(client, PDF_BYTES, task_kind="voucher")
    second = _upload(client, PDF_BYTES, task_kind="voucher")

    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json()["idempotent_reused"] is True
    assert (
        second.json()["auto_dispatched_job"]["job_id"]
        == first.json()["auto_dispatched_job"]["job_id"]
    )
    assert _job_count(database_url) == 1


def test_dispatch_failure_keeps_upload_success_and_logs_warning(
    source_file_dispatch_client: tuple[TestClient, str, Path],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from keeya_api.routers import source_files as source_files_router

    client, database_url, _ = source_file_dispatch_client

    def fail_dispatch(*_: object, **__: object) -> DispatchResult:
        raise RuntimeError("queue unavailable")

    monkeypatch.setattr(source_files_router.source_file_dispatch, "dispatch", fail_dispatch)

    response = _upload(client, PDF_BYTES, task_kind="voucher")

    assert response.status_code == 201
    payload = response.json()
    assert payload.get("auto_dispatched_job") is None
    assert payload["auto_dispatch_skipped"]["reason_code"] == "dispatch_failed"
    assert _source_file_count(database_url) == 1
    assert any(
        record.levelname == "WARNING" and "source_file_auto_dispatch_failed" in record.message
        for record in caplog.records
    )


def test_team_bot_bank_statement_hint_does_not_bypass_dispatch_permissions(
    source_file_dispatch_client: tuple[TestClient, str, Path],
) -> None:
    client, _, _ = source_file_dispatch_client

    response = _upload(
        client,
        JPEG_BYTES,
        filename="receipt.jpg",
        content_type="image/jpeg",
        source_channel="team_bot",
        actor_id="user_employee_1",
        role="employee",
        channel="team_bot",
        task_kind="bank_statement",
    )

    assert response.status_code == 201
    payload = response.json()
    assert payload.get("auto_dispatched_job") is None
    assert payload["auto_dispatch_skipped"]["reason_code"] == "bank_statement_forbidden"
