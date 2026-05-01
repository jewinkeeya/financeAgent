from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine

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
from migrations.schema import companies, jobs, metadata, source_files, users


@dataclass(frozen=True, slots=True)
class _AttachmentContext:
    auto_dispatch_skipped_reason: str | None = None
    auto_dispatched_job: dict[str, str] | None = None
    source_file_id: str | None = None


def _auth_context(
    *,
    actor_id: str = "actor_finance_1",
    company_id: str = "company_demo",
    user_id: str = "user_finance_1",
) -> AuthContext:
    return AuthContext(
        user_id=user_id,
        actor_id=actor_id,
        actor_type=ActorType.USER,
        company_id=company_id,
        role=AppRole.FINANCE,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=["task.view_self", "ocr.confirm"],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.PARTIAL_MASK,
        channel=Channel.DESKTOP,
        session_id=parse_session_identifier("test:desktop:finance-session", Channel.DESKTOP),
        request_source=RequestSource.CHAT,
        share_scope=None,
    )


def _payload(message_text: str, *, forwarded_props: dict[str, object] | None = None) -> dict[str, object]:
    return {
        "messages": [
            {
                "content": message_text,
                "id": "msg_user_1",
                "role": "user",
            }
        ],
        "forwardedProps": forwarded_props or {},
        "state": {},
        "context": [],
    }


def _bootstrap_context_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> str:
    database_url = f"sqlite:///{tmp_path / 'chat_attachment_context.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(companies.insert().values(id="company_other", name="Other Company"))
        connection.execute(users.insert().values(id="user_finance_1", email="finance@example.com"))
        connection.execute(users.insert().values(id="user_other", email="other@example.com"))
    engine.dispose()
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    return database_url


def _insert_source_file(
    database_url: str,
    *,
    company_id: str = "company_demo",
    created_at: datetime | None = None,
    source_file_id: str,
    uploader_id: str = "user_finance_1",
) -> None:
    timestamp = created_at or datetime(2026, 4, 17, 12, 0, tzinfo=UTC)
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                source_files.insert().values(
                    id=source_file_id,
                    company_id=company_id,
                    storage_key=f"source_files/{company_id}/{source_file_id}.pdf",
                    mime_type="application/pdf",
                    file_size=9,
                    checksum=f"{source_file_id}:checksum",
                    source_channel="desktop",
                    uploader_id=uploader_id,
                    created_at=timestamp,
                    updated_at=timestamp,
                )
            )
    finally:
        engine.dispose()


def _insert_job(
    database_url: str,
    *,
    company_id: str = "company_demo",
    created_at: datetime | None = None,
    job_id: str,
    job_type: str,
    source_file_id: str,
    task_state: str = "queued",
) -> None:
    timestamp = created_at or datetime(2026, 4, 17, 12, 0, tzinfo=UTC)
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                jobs.insert().values(
                    id=job_id,
                    company_id=company_id,
                    job_type=job_type,
                    source_channel="desktop",
                    initiator_id="actor_finance_1",
                    business_ref_type="source_file",
                    business_ref_id=source_file_id,
                    task_state=task_state,
                    verification_status="pending",
                    dedupe_key=f"{job_type}:{job_id}",
                    latest_message="accepted",
                    job_version=1,
                    created_at=timestamp,
                    updated_at=timestamp,
                )
            )
    finally:
        engine.dispose()


@pytest.fixture(autouse=True)
def clear_recent_index() -> None:
    from keeya_api.infra import recent_upload_index

    recent_upload_index.clear()


def test_extract_prefers_metadata_source_file_ids_in_order() -> None:
    from keeya_api.application import chat_attachment_context

    assert chat_attachment_context.extract(
        {
            "metadata": {
                "attachments": {
                    "source_file_ids": [
                        "file_invoice_1",
                        "",
                        "file_invoice_2",
                        42,
                        "file_invoice_1",
                    ]
                }
            }
        },
        actor_id="actor_finance_1",
        allow_fallback=False,
    ) == ["file_invoice_1", "file_invoice_2"]


def test_extract_supports_legacy_single_source_file_id() -> None:
    from keeya_api.application import chat_attachment_context

    assert chat_attachment_context.extract(
        {"metadata": {"source_file_id": "file_invoice_1"}},
        actor_id="actor_finance_1",
        allow_fallback=False,
    ) == ["file_invoice_1"]


def test_extract_ignores_historical_message_attachment_metadata() -> None:
    from keeya_api.application import chat_attachment_context

    assert chat_attachment_context.extract(
        {
            "messages": [
                {
                    "content": {
                        "metadata": {"source_file_id": "file_historical_invoice"}
                    },
                    "role": "user",
                },
                {"content": "识别一下发票", "role": "user"},
            ],
            "forwardedProps": {},
        },
        actor_id="actor_finance_1",
        allow_fallback=False,
    ) == []


def test_extract_uses_recent_index_fallback_when_allowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from keeya_api.application import chat_attachment_context
    from keeya_api.infra import recent_upload_index

    observed: dict[str, object] = {}

    def fake_list_recent(**kwargs: object) -> list[str]:
        observed.update(kwargs)
        return ["file_recent_1"]

    monkeypatch.setattr(recent_upload_index, "list_recent", fake_list_recent)

    assert chat_attachment_context.extract(
        {"metadata": {"attachments": {"source_file_ids": []}}},
        actor_id="actor_finance_1",
        allow_fallback=True,
        company_id="company_demo",
        uploader_id="user_finance_1",
        window_sec=300,
    ) == ["file_recent_1"]
    assert observed["company_id"] == "company_demo"
    assert observed["actor_id"] == "actor_finance_1"
    assert observed["uploader_id"] == "user_finance_1"


def test_bind_context_ignores_plain_followup_without_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from keeya_api.application import chat_attachment_context
    from keeya_api.infra import recent_upload_index

    def fail_if_called(**_: object) -> list[str]:
        raise AssertionError("plain follow-up must not query recent uploads")

    monkeypatch.setattr(recent_upload_index, "list_recent", fail_if_called)

    context = chat_attachment_context.bind_attachment_context(
        _AttachmentContext(),
        _payload("谢谢"),
        _auth_context(),
        intent="plain_text",
    )

    assert context == _AttachmentContext()


def test_bind_context_uses_fallback_for_ocr_text_and_active_invoice_job(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from keeya_api.application import chat_attachment_context
    from keeya_api.infra import recent_upload_index

    database_url = _bootstrap_context_db(tmp_path, monkeypatch)
    now = datetime(2026, 4, 17, 12, 0, tzinfo=UTC)
    _insert_source_file(
        database_url,
        source_file_id="file_recent_invoice",
        created_at=now - timedelta(seconds=20),
    )
    _insert_job(
        database_url,
        job_id="job_invoice_ocr_1",
        job_type="invoice_ocr",
        source_file_id="file_recent_invoice",
    )

    try:
        recent_upload_index.push(
            company_id="company_demo",
            actor_id="actor_finance_1",
            source_file_id="file_recent_invoice",
            uploaded_at=now - timedelta(seconds=20),
        )
        context = chat_attachment_context.bind_attachment_context(
            _AttachmentContext(),
            _payload("识别一下发票"),
            _auth_context(),
            intent="ocr",
            now=now,
        )
    finally:
        reset_engine_cache()

    assert context.source_file_id == "file_recent_invoice"
    assert context.auto_dispatched_job == {
        "job_id": "job_invoice_ocr_1",
        "job_type": "invoice_ocr",
        "task_state": "queued",
    }


def test_orchestrator_binds_metadata_attachment_even_without_ocr_keyword(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from keeya_api.application import copilot_orchestrator

    database_url = _bootstrap_context_db(tmp_path, monkeypatch)
    _insert_source_file(database_url, source_file_id="file_recent_invoice")
    _insert_job(
        database_url,
        job_id="job_invoice_ocr_1",
        job_type="invoice_ocr",
        source_file_id="file_recent_invoice",
    )
    monkeypatch.setattr(
        copilot_orchestrator,
        "_process_auto_dispatched_ocr_job_once",
        lambda *_: None,
    )

    try:
        reply = copilot_orchestrator.run_copilot_orchestrator(
            auth_context=_auth_context(),
            request_payload=_payload(
                "处理一下",
                forwarded_props={
                    "metadata": {
                        "attachments": {"source_file_ids": ["file_recent_invoice"]}
                    }
                },
            ),
        )
    finally:
        reset_engine_cache()

    assert reply.result["reply_kind"] == "ocr_task"
    assert reply.result["source_file_id"] == "file_recent_invoice"
    assert reply.result["job_id"] == "job_invoice_ocr_1"


def test_bind_context_preserves_order_and_binds_first_active_bank_job(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from keeya_api.application import chat_attachment_context

    database_url = _bootstrap_context_db(tmp_path, monkeypatch)
    _insert_source_file(database_url, source_file_id="file_without_job")
    _insert_source_file(database_url, source_file_id="file_bank")
    _insert_source_file(database_url, source_file_id="file_invoice")
    _insert_job(
        database_url,
        job_id="job_bank_statement_1",
        job_type="bank_statement_parse",
        source_file_id="file_bank",
    )
    _insert_job(
        database_url,
        job_id="job_invoice_ocr_1",
        job_type="invoice_ocr",
        source_file_id="file_invoice",
    )

    try:
        context = chat_attachment_context.bind_attachment_context(
            _AttachmentContext(),
            _payload(
                "帮我解析流水",
                forwarded_props={
                    "metadata": {
                        "attachments": {
                            "source_file_ids": [
                                "file_without_job",
                                "file_bank",
                                "file_invoice",
                            ]
                        }
                    }
                },
            ),
            _auth_context(),
            intent="ocr",
        )
    finally:
        reset_engine_cache()

    assert context.source_file_id == "file_bank"
    assert context.auto_dispatched_job == {
        "job_id": "job_bank_statement_1",
        "job_type": "bank_statement_parse",
        "task_state": "queued",
    }


def test_bind_context_does_not_fabricate_job_when_metadata_has_no_active_job(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from keeya_api.application import chat_attachment_context

    database_url = _bootstrap_context_db(tmp_path, monkeypatch)
    _insert_source_file(database_url, source_file_id="file_terminal")
    _insert_job(
        database_url,
        job_id="job_terminal_invoice",
        job_type="invoice_ocr",
        source_file_id="file_terminal",
        task_state="succeeded",
    )

    try:
        context = chat_attachment_context.bind_attachment_context(
            _AttachmentContext(),
            _payload(
                "识别一下发票",
                forwarded_props={
                    "metadata": {
                        "attachments": {"source_file_ids": ["file_terminal"]}
                    }
                },
            ),
            _auth_context(),
            intent="ocr",
        )
    finally:
        reset_engine_cache()

    assert context.source_file_id == "file_terminal"
    assert context.auto_dispatched_job is None


def test_bind_context_filters_company_and_uploader(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from keeya_api.application import chat_attachment_context

    database_url = _bootstrap_context_db(tmp_path, monkeypatch)
    _insert_source_file(
        database_url,
        source_file_id="file_other_company",
        company_id="company_other",
    )
    _insert_source_file(
        database_url,
        source_file_id="file_other_user",
        uploader_id="user_other",
    )
    _insert_job(
        database_url,
        job_id="job_other_company",
        job_type="invoice_ocr",
        company_id="company_other",
        source_file_id="file_other_company",
    )
    _insert_job(
        database_url,
        job_id="job_other_user",
        job_type="invoice_ocr",
        source_file_id="file_other_user",
    )

    try:
        context = chat_attachment_context.bind_attachment_context(
            _AttachmentContext(),
            _payload(
                "识别一下发票",
                forwarded_props={
                    "metadata": {
                        "attachments": {
                            "source_file_ids": [
                                "file_other_company",
                                "file_other_user",
                            ]
                        }
                    }
                },
            ),
            _auth_context(),
            intent="ocr",
        )
    finally:
        reset_engine_cache()

    assert context == _AttachmentContext()
