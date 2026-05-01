from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import JSON, Column, DateTime, MetaData, String, Table, create_engine, select
from sqlalchemy.engine import Engine

from keeya_api.app import create_app
from keeya_api.application import copilot_orchestrator
from keeya_api.application.source_file_dispatch_models import DispatchDecision, DispatchResult
from keeya_api.auth.policy import parse_session_identifier
from keeya_api.infra.database import reset_engine_cache
from keeya_contracts.auth import AuthContext
from keeya_domain import (
    ActorType,
    AppRole,
    Channel,
    DataScope,
    LlmViewScope,
    MaskingPolicy,
    RequestSource,
)
from tests.api.test_source_file_intake import (
    CSV_BYTES,
    PDF_BYTES,
    _auth_headers,
    _bootstrap_source_file_db,
)

TEST_METADATA = MetaData()
telemetry = Table(
    "telemetry",
    TEST_METADATA,
    Column("id", String(64), primary_key=True),
    Column("company_id", String(64), nullable=False),
    Column("event_type", String(64), nullable=False),
    Column("occurred_at", DateTime(timezone=True), nullable=False),
    Column("metadata", JSON(), nullable=False),
)

_UPLOAD_RELATED_EVENT_TYPES = {
    "upload_event",
    "upload.route_decided",
    "upload.no_business_result",
    "manual_intervention.required",
}


@pytest.fixture()
def source_file_telemetry_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[TestClient, Engine]]:
    database_url, _ = _bootstrap_source_file_db(tmp_path, monkeypatch)
    engine = create_engine(database_url, future=True)
    telemetry.create(engine)
    client = TestClient(create_app())
    try:
        yield client, engine
    finally:
        engine.dispose()
        reset_engine_cache()


def test_upload_success_records_received_and_route_decided_events(
    source_file_telemetry_client: tuple[TestClient, Engine],
) -> None:
    """主链上传成功时只记录 received + route_decided 两类上传埋点。"""

    client, engine = source_file_telemetry_client
    start = len(_all_telemetry_rows(engine))

    response = _upload(client, PDF_BYTES, task_kind="voucher", request_source="chat")

    assert response.status_code == 201
    rows = _upload_related_rows_since(engine, start)
    assert [row["event_type"] for row in rows] == ["upload_event", "upload.route_decided"]
    received_metadata = rows[0]["metadata"]
    route_metadata = rows[1]["metadata"]
    assert received_metadata["source_file_id"] == response.json()["source_file_id"]
    assert received_metadata["dedup_hit"] is False
    assert route_metadata["surface"] == "main_chat"
    assert route_metadata["source_file_kind"] == "invoice"
    assert route_metadata["intake_route"] == "voucher_intake"


def test_upload_ocr_failure_records_no_business_result(
    source_file_telemetry_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OCR 失败型跳过必须写 `upload.no_business_result`，但不误报人工介入。"""

    from keeya_api.routers import source_files as source_files_router

    client, engine = source_file_telemetry_client
    start = len(_all_telemetry_rows(engine))
    monkeypatch.setattr(
        source_files_router.source_file_dispatch,
        "dispatch",
        lambda *_args, **_kwargs: DispatchResult(skipped_reason_code="ocr_failed"),
    )

    response = _upload(client, PDF_BYTES + b"-ocr-fail", task_kind="voucher")

    assert response.status_code == 201
    assert response.json()["auto_dispatch_skipped"]["reason_code"] == "ocr_failed"
    rows = _upload_related_rows_since(engine, start)
    assert [row["event_type"] for row in rows] == [
        "upload_event",
        "upload.route_decided",
        "upload.no_business_result",
    ]
    route_metadata = rows[1]["metadata"]
    no_business_result_metadata = rows[2]["metadata"]
    assert route_metadata["surface"] == "ingestion_panel"
    assert route_metadata["intake_route"] == "voucher_intake"
    assert no_business_result_metadata["business_result_generated"] is False
    assert no_business_result_metadata["primary_reason_code"] == "OCR_FAIL"
    assert no_business_result_metadata["next_action"] == "retry_ocr"


def test_duplicate_upload_records_duplicate_no_business_result(
    source_file_telemetry_client: tuple[TestClient, Engine],
) -> None:
    """checksum 复用只能复用既有 source_file，同时记录 duplicate 无业务结果。"""

    client, engine = source_file_telemetry_client

    first = _upload(client, PDF_BYTES, task_kind="voucher")
    assert first.status_code == 201
    start = len(_all_telemetry_rows(engine))

    second = _upload(client, PDF_BYTES, task_kind="voucher")

    assert second.status_code == 200
    rows = _upload_related_rows_since(engine, start)
    assert [row["event_type"] for row in rows] == [
        "upload_event",
        "upload.route_decided",
        "upload.no_business_result",
    ]
    received_metadata = rows[0]["metadata"]
    no_business_result_metadata = rows[2]["metadata"]
    assert received_metadata["source_file_id"] == first.json()["source_file_id"]
    assert received_metadata["dedup_hit"] is True
    assert no_business_result_metadata["primary_reason_code"] == "DUPLICATE"
    assert no_business_result_metadata["next_action"] == "user_confirm"


def test_non_voucher_upload_records_no_business_result_only(
    source_file_telemetry_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """非凭证上传不应伪装成 route_decided 或人工介入，而应直接落无业务结果。"""

    from keeya_api.routers import source_files as source_files_router

    client, engine = source_file_telemetry_client
    start = len(_all_telemetry_rows(engine))
    monkeypatch.setattr(
        source_files_router.source_file_dispatch,
        "decide_dispatch",
        lambda *_args, **_kwargs: DispatchDecision(
            dispatch_kind="needs_clarification",
            job_type=None,
            reason_code="non_voucher_document",
        ),
    )

    response = _upload(client, CSV_BYTES, filename="withdrawal-proof.bin", content_type="text/csv")

    assert response.status_code == 201
    assert response.json()["auto_dispatch_skipped"]["reason_code"] == "non_voucher_document"
    rows = _upload_related_rows_since(engine, start)
    assert [row["event_type"] for row in rows] == ["upload_event", "upload.no_business_result"]
    no_business_result_metadata = rows[1]["metadata"]
    assert no_business_result_metadata["business_result_generated"] is False
    assert no_business_result_metadata["primary_reason_code"] == "NON_VOUCHER"
    assert no_business_result_metadata["next_action"] == "discard"


def test_manual_intervention_upload_records_manual_event_sequence(
    source_file_telemetry_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """需要人工收口的上传必须同时记录 no_business_result 与 manual_intervention。"""

    from keeya_api.routers import source_files as source_files_router

    client, engine = source_file_telemetry_client
    start = len(_all_telemetry_rows(engine))
    monkeypatch.setattr(
        source_files_router.source_file_dispatch,
        "dispatch",
        lambda *_args, **_kwargs: DispatchResult(skipped_reason_code="manual_review_required"),
    )

    response = _upload(
        client,
        PDF_BYTES + b"-manual-review",
        task_kind="voucher",
        request_source="bot_card",
    )

    assert response.status_code == 201
    assert response.json()["auto_dispatch_skipped"]["reason_code"] == "manual_review_required"
    rows = _upload_related_rows_since(engine, start)
    assert [row["event_type"] for row in rows] == [
        "upload_event",
        "upload.route_decided",
        "upload.no_business_result",
        "manual_intervention.required",
    ]
    route_metadata = rows[1]["metadata"]
    no_business_result_metadata = rows[2]["metadata"]
    manual_metadata = rows[3]["metadata"]
    assert route_metadata["surface"] == "task_inbox"
    assert route_metadata["intake_route"] == "voucher_intake"
    assert no_business_result_metadata["primary_reason_code"] == "UNKNOWN"
    assert no_business_result_metadata["next_action"] == "manual_review"
    assert manual_metadata["intake_route"] == "voucher_intake"
    assert manual_metadata["blocking_item"] == "manual_review_required"
    assert manual_metadata["next_action"] == "manual_review"


def test_dispatch_event_records_success_needs_clarification_and_failure(
    source_file_telemetry_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """派单观测必须覆盖三态，且失败不能回滚上传成功。"""

    from keeya_api.application import source_file_dispatch
    from keeya_api.routers import source_files as source_files_router

    client, engine = source_file_telemetry_client
    original_decide_dispatch = source_file_dispatch.decide_dispatch

    success = _upload(client, PDF_BYTES, task_kind="voucher")
    assert success.status_code == 201

    monkeypatch.setattr(
        source_files_router.source_file_dispatch,
        "decide_dispatch",
        lambda *_args, **_kwargs: DispatchDecision(
            dispatch_kind="needs_clarification",
            job_type=None,
            reason_code="needs_clarification",
        ),
    )
    needs = _upload(client, CSV_BYTES, filename="unknown.bin", content_type="text/csv")
    assert needs.status_code == 201

    def fail_submit(*_: object, **__: object) -> object:
        raise RuntimeError("queue unavailable")

    monkeypatch.setattr(
        source_files_router.source_file_dispatch,
        "decide_dispatch",
        original_decide_dispatch,
    )
    monkeypatch.setattr(source_file_dispatch, "submit_invoice_ocr", fail_submit)
    failed = _upload(client, PDF_BYTES + b"-new", task_kind="voucher")
    assert failed.status_code == 201
    assert failed.json()["auto_dispatch_skipped"]["reason_code"] == "dispatch_failed"

    dispatch_events = [row["metadata"] for row in _telemetry_rows(engine, "dispatch_event")]
    success_event = next(event for event in dispatch_events if event.get("job_id"))
    needs_event = next(
        event for event in dispatch_events if event.get("reason_code") == "needs_clarification"
    )
    failed_event = next(
        event for event in dispatch_events if event.get("reason_code") == "dispatch_failed"
    )
    assert success_event["dispatch_kind"] == "invoice_ocr"
    assert success_event["source_file_id"] == success.json()["source_file_id"]
    assert needs_event["dispatch_kind"] == "needs_clarification"
    assert failed_event["dispatch_kind"] == "dispatch_failed"
    assert failed_event["source_file_id"] == failed.json()["source_file_id"]


def test_auto_dispatched_chat_records_link_before_inline_worker(
    source_file_telemetry_client: tuple[TestClient, Engine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """chat_link_event 必须先于主聊天内联 worker，worker 才能接力 session。"""

    _, engine = source_file_telemetry_client
    observed_links: list[dict[str, object]] = []

    def assert_chat_link_before_worker(
        _auth_context: AuthContext,
        _job: dict[str, str],
    ) -> None:
        observed_links.extend(row["metadata"] for row in _telemetry_rows(engine, "chat_link_event"))
        return None

    monkeypatch.setattr(
        copilot_orchestrator,
        "_process_auto_dispatched_ocr_job_once",
        assert_chat_link_before_worker,
    )

    reply = copilot_orchestrator._build_auto_dispatched_job_reply(
        _auth_context(),
        source_file_id="source_file_chat_1",
        job={"job_id": "job_chat_1", "job_type": "invoice_ocr", "task_state": "queued"},
    )

    assert reply.result["status"] == "accepted"
    assert len(observed_links) == 1
    chat_link = observed_links[0]
    assert chat_link["chat_session_id"] == "web:desktop:finance-session"
    assert chat_link["source_file_id"] == "source_file_chat_1"
    assert chat_link["job_id"] == "job_chat_1"
    assert chat_link["intent"] == "invoice_ocr"
    assert "chat_text" not in chat_link


def _upload(
    client: TestClient,
    body: bytes,
    *,
    filename: str = "invoice.pdf",
    content_type: str = "application/pdf",
    task_kind: str | None = None,
    auto_dispatch: bool | None = None,
    request_source: str | None = None,
) -> Any:
    headers = _auth_headers()
    headers["X-Keeya-Session-Id"] = "local:desktop:user_finance_1"
    headers["Content-Type"] = content_type
    headers["X-Keeya-Source-Filename"] = filename
    if request_source is not None:
        headers["X-Keeya-Request-Source"] = request_source
    params: dict[str, object] = {
        "source_channel": "desktop",
        "actor_id": "user_finance_1",
        "role": "finance",
        "channel": "desktop",
        "company_id": "company_demo",
    }
    if task_kind is not None:
        params["task_kind"] = task_kind
    if auto_dispatch is not None:
        params["auto_dispatch"] = str(auto_dispatch).lower()
    return client.post("/source-files", params=params, headers=headers, content=body)


def _auth_context() -> AuthContext:
    return AuthContext(
        user_id="user_finance_1",
        actor_id="user_finance_1",
        actor_type=ActorType.USER,
        company_id="company_demo",
        role=AppRole.FINANCE,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=["ocr.confirm", "task.view_self"],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.PARTIAL_MASK,
        channel=Channel.DESKTOP,
        session_id=parse_session_identifier("web:desktop:finance-session", Channel.DESKTOP),
        request_source=RequestSource.CHAT,
        share_scope=None,
    )


def _telemetry_rows(engine: Engine, event_type: str) -> list[dict[str, object]]:
    return [row for row in _all_telemetry_rows(engine) if row["event_type"] == event_type]


def _all_telemetry_rows(engine: Engine) -> list[dict[str, object]]:
    with engine.begin() as connection:
        return [
            dict(row)
            for row in connection.execute(select(telemetry).order_by(telemetry.c.occurred_at))
            .mappings()
            .all()
        ]


def _upload_related_rows_since(engine: Engine, start: int) -> list[dict[str, object]]:
    return [
        row
        for row in _all_telemetry_rows(engine)[start:]
        if row["event_type"] in _UPLOAD_RELATED_EVENT_TYPES
    ]
