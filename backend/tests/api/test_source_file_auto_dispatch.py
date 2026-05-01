from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import create_engine, select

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
    TaskState,
)
from migrations.schema import (
    companies,
    job_items,
    jobs,
    metadata,
    notifications,
    source_files,
    users,
)


@dataclass(frozen=True, slots=True)
class _Record:
    source_file_id: str = "file_dispatch_1"
    company_id: str = "company_demo"
    storage_key: str = "source_files/company_demo/file_dispatch_1.pdf"
    mime_type: str = "application/pdf"
    file_size: int = 0
    checksum: str = "0" * 64
    source_channel: str = "desktop"
    download_url: str | None = None
    created_at: str = "2026-04-17T00:00:00"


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
        masking_policy=MaskingPolicy.NONE,
        channel=Channel.DESKTOP,
        session_id=parse_session_identifier("local:desktop:user_finance_1", Channel.DESKTOP),
        request_source=RequestSource.PAGE_ACTION,
        share_scope=None,
    )


def _bootstrap_dispatch_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> str:
    database_url = f"sqlite:///{tmp_path / 'source_file_auto_dispatch.db'}"
    store_root = tmp_path / "source_file_store"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(users.insert().values(id="user_finance_1", email="finance@example.com"))
    engine.dispose()
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("KEEYA_SOURCE_FILE_STORE_DIR", str(store_root))
    reset_engine_cache()
    return database_url


def _insert_source_file(
    database_url: str,
    *,
    source_file_id: str,
    storage_key: str,
    content: bytes = b"date,description,amount\n2026-04-17,Cafe,-12.30\n",
    mime_type: str = "text/csv",
    checksum: str | None = None,
) -> _Record:
    digest = checksum or hashlib.sha256(content).hexdigest()
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                source_files.insert().values(
                    id=source_file_id,
                    company_id="company_demo",
                    storage_key=storage_key,
                    mime_type=mime_type,
                    file_size=len(content),
                    checksum=digest,
                    source_channel="desktop",
                    uploader_id="user_finance_1",
                )
            )
    finally:
        engine.dispose()
    storage_root = Path(
        str(Path(database_url.replace("sqlite:///", "")).parent / "source_file_store")
    )
    path = storage_root / storage_key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return _Record(
        source_file_id=source_file_id,
        storage_key=storage_key,
        mime_type=mime_type,
        file_size=len(content),
        checksum=digest,
    )


def _insert_job(
    database_url: str,
    *,
    job_id: str,
    source_file_id: str,
    job_type: str,
    task_state: str,
    verification_status: str = "pending",
    dedupe_key: str | None = None,
    created_at: datetime | None = None,
) -> None:
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                jobs.insert().values(
                    id=job_id,
                    company_id="company_demo",
                    job_type=job_type,
                    source_channel="desktop",
                    initiator_id="user_finance_1",
                    business_ref_type="source_file",
                    business_ref_id=source_file_id,
                    task_state=task_state,
                    verification_status=verification_status,
                    dedupe_key=dedupe_key or f"{job_type}:{job_id}",
                    latest_message="accepted",
                    job_version=1,
                    created_at=created_at or datetime(2026, 4, 17, tzinfo=UTC),
                    updated_at=created_at or datetime(2026, 4, 17, tzinfo=UTC),
                )
            )
    finally:
        engine.dispose()


def _insert_bank_statement_run_checker_item(database_url: str, *, job_id: str) -> None:
    # 中文注释：bank statement summary 读取 run_checker item 来恢复 required action。
    # 手工种 succeeded job 时也必须补这条最小 item，避免测试绕过真实 summary 契约。
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                job_items.insert().values(
                    id=f"{job_id}_run_checker",
                    job_id=job_id,
                    item_key="run_checker",
                    seq_no=3,
                    task_state="succeeded",
                    job_version=1,
                    created_at=datetime(2026, 4, 17, tzinfo=UTC),
                    updated_at=datetime(2026, 4, 17, tzinfo=UTC),
                )
            )
    finally:
        engine.dispose()


def test_decide_dispatch_prefers_task_kind_hint() -> None:
    from keeya_api.application.source_file_dispatch import decide_dispatch

    image_record = _Record(
        storage_key="source_files/company_demo/receipt.jpg",
        mime_type="image/jpeg",
    )
    csv_record = _Record(
        storage_key="source_files/company_demo/statement.csv",
        mime_type="text/csv",
    )

    assert decide_dispatch(image_record, "bank_statement").dispatch_kind == "bank_statement_parse"
    assert decide_dispatch(csv_record, "voucher").dispatch_kind == "invoice_ocr"


def test_decide_dispatch_routes_only_prd08_statement_extensions() -> None:
    from keeya_api.application.source_file_dispatch import decide_dispatch

    # 中文注释：PRD08 银行流水主链白名单只包含 CSV/OFX/电子 PDF。
    # QIF/TSV/TXT/text/plain 均不得自动派入 bank_statement_parse，避免旧格式嗅探
    # 把非正式入口伪装成可持久化的业务流水。
    assert (
        decide_dispatch(
            _Record(storage_key="source_files/company_demo/statement.csv", mime_type="text/csv"),
            None,
        ).dispatch_kind
        == "bank_statement_parse"
    )
    assert (
        decide_dispatch(
            _Record(
                storage_key="source_files/company_demo/statement.ofx",
                mime_type="application/x-ofx",
            ),
            None,
        ).dispatch_kind
        == "bank_statement_parse"
    )
    rejected_cases = [
        _Record(
            storage_key="source_files/company_demo/legacy.qif",
            mime_type="application/octet-stream",
        ),
        _Record(
            storage_key="source_files/company_demo/export.tsv",
            mime_type="text/tab-separated-values",
        ),
        _Record(storage_key="source_files/company_demo/export.txt", mime_type="text/plain"),
        _Record(storage_key="source_files/company_demo/export.txt", mime_type="text/csv"),
    ]
    assert [decide_dispatch(record, None).dispatch_kind for record in rejected_cases] == [
        "needs_clarification",
        "needs_clarification",
        "needs_clarification",
        "needs_clarification",
    ]


def test_decide_dispatch_uses_bounded_pdf_keyword_sample(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from keeya_api.application.source_file_dispatch import decide_dispatch

    store_root = tmp_path / "source_file_store"
    monkeypatch.setenv("KEEYA_SOURCE_FILE_STORE_DIR", str(store_root))
    storage_key = "source_files/company_demo/opaque.pdf"
    path = store_root / storage_key
    path.parent.mkdir(parents=True)
    path.write_bytes(b"%PDF-1.4\nIBAN FR76 BANK STATEMENT SOLDE\n%%EOF\n")

    decision = decide_dispatch(
        _Record(storage_key=storage_key, mime_type="application/pdf"),
        None,
    )

    assert decision.dispatch_kind == "bank_statement_parse"


def test_decide_dispatch_routes_pdf_without_bank_keyword_and_images_to_voucher(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from keeya_api.application.source_file_dispatch import decide_dispatch

    store_root = tmp_path / "source_file_store"
    monkeypatch.setenv("KEEYA_SOURCE_FILE_STORE_DIR", str(store_root))
    storage_key = "source_files/company_demo/invoice.pdf"
    path = store_root / storage_key
    path.parent.mkdir(parents=True)
    path.write_bytes(b"%PDF-1.4\ninvoice total supplier\n%%EOF\n")

    assert (
        decide_dispatch(
            _Record(storage_key=storage_key, mime_type="application/pdf"),
            None,
        ).dispatch_kind
        == "invoice_ocr"
    )
    assert (
        decide_dispatch(
            _Record(storage_key="source_files/company_demo/receipt.png", mime_type="image/png"),
            None,
        ).dispatch_kind
        == "invoice_ocr"
    )


def test_decide_dispatch_returns_needs_clarification_for_unknown_or_invalid_hint() -> None:
    from keeya_api.application.source_file_dispatch import decide_dispatch

    unknown = _Record(
        storage_key="source_files/company_demo/file.bin",
        mime_type="application/octet-stream",
    )
    csv_record = _Record(
        storage_key="source_files/company_demo/statement.csv",
        mime_type="text/csv",
    )

    assert decide_dispatch(unknown, None).dispatch_kind == "needs_clarification"
    assert decide_dispatch(csv_record, "spreadsheet").dispatch_kind == "needs_clarification"


def test_dispatch_reuses_same_file_active_job_without_custom_checksum_reuse(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from keeya_api.application.source_file_dispatch import dispatch
    from keeya_api.application.source_file_dispatch_models import DispatchDecision

    database_url = _bootstrap_dispatch_db(tmp_path, monkeypatch)
    _insert_source_file(
        database_url,
        source_file_id="file_active",
        storage_key="source_files/company_demo/file_active.pdf",
    )
    _insert_source_file(
        database_url,
        source_file_id="file_same_checksum_other",
        storage_key="source_files/company_demo/file_same_checksum_other.pdf",
        checksum="1" * 64,
    )
    _insert_job(
        database_url,
        job_id="job_active_invoice",
        source_file_id="file_active",
        job_type="invoice_ocr",
        task_state="queued",
    )
    _insert_job(
        database_url,
        job_id="job_other_same_checksum",
        source_file_id="file_same_checksum_other",
        job_type="invoice_ocr",
        task_state="queued",
    )

    def fail_submit(*_: object, **__: object) -> object:
        raise AssertionError("submit should not be called for same-file active job")

    monkeypatch.setattr(
        "keeya_api.application.source_file_dispatch.submit_invoice_ocr",
        fail_submit,
    )
    active_result = dispatch(
        DispatchDecision(dispatch_kind="invoice_ocr", job_type="invoice_ocr"),
        _auth_context(),
        source_file_id="file_active",
    )

    assert active_result.job_id == "job_active_invoice"
    assert active_result.task_state == "queued"

    called: dict[str, str] = {}

    def submit_new(request: Any, auth_context: AuthContext) -> object:
        called["source_file_id"] = request.source_file_id
        return SimpleNamespace(
            job_id="job_new_invoice",
            job_type="invoice_ocr",
            task_state=TaskState.QUEUED,
        )

    monkeypatch.setattr(
        "keeya_api.application.source_file_dispatch.submit_invoice_ocr",
        submit_new,
    )
    non_reused_result = dispatch(
        DispatchDecision(dispatch_kind="invoice_ocr", job_type="invoice_ocr"),
        _auth_context(),
        source_file_id="file_no_active",
    )

    assert called["source_file_id"] == "file_no_active"
    assert non_reused_result.job_id == "job_new_invoice"


def test_dispatch_does_not_reuse_terminal_same_file_job(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from keeya_api.application.source_file_dispatch import dispatch
    from keeya_api.application.source_file_dispatch_models import DispatchDecision

    database_url = _bootstrap_dispatch_db(tmp_path, monkeypatch)
    _insert_source_file(
        database_url,
        source_file_id="file_terminal",
        storage_key="source_files/company_demo/file_terminal.pdf",
    )
    _insert_job(
        database_url,
        job_id="job_terminal_invoice",
        source_file_id="file_terminal",
        job_type="invoice_ocr",
        task_state="succeeded",
    )

    def submit_new(request: Any, auth_context: AuthContext) -> object:
        return SimpleNamespace(
            job_id="job_after_terminal",
            job_type="invoice_ocr",
            task_state=TaskState.QUEUED,
        )

    monkeypatch.setattr(
        "keeya_api.application.source_file_dispatch.submit_invoice_ocr",
        submit_new,
    )

    result = dispatch(
        DispatchDecision(dispatch_kind="invoice_ocr", job_type="invoice_ocr"),
        _auth_context(),
        source_file_id="file_terminal",
    )

    assert result.job_id == "job_after_terminal"


def test_dispatch_reuses_succeeded_bank_statement_for_new_same_checksum_source_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from keeya_api.application.source_file_dispatch import dispatch
    from keeya_api.application.source_file_dispatch_models import DispatchDecision
    from keeya_api.infra.bank_statement_task.value_helpers import _build_checksum_job_dedupe_key

    # 中文注释：该用例覆盖“不同 source_file 行但 checksum 相同”的自动派单入口。
    # dispatch 只能调用 submit 的统一幂等判断，不能自己把成功复用降级成失败。
    database_url = _bootstrap_dispatch_db(tmp_path, monkeypatch)
    statement_content = b"date,description,amount\n2026-04-17,Cafe,-12.30\n"
    checksum = hashlib.sha256(statement_content).hexdigest()
    _insert_source_file(
        database_url,
        source_file_id="file_statement_success",
        storage_key="source_files/company_demo/file_statement_success.csv",
        content=statement_content,
        checksum=checksum,
    )
    _insert_source_file(
        database_url,
        source_file_id="file_statement_reupload",
        storage_key="source_files/company_demo/file_statement_reupload.csv",
        content=statement_content,
        checksum=checksum,
    )
    _insert_job(
        database_url,
        job_id="job_statement_success",
        source_file_id="file_statement_success",
        job_type="bank_statement_parse",
        task_state="succeeded",
        verification_status="WARN",
        dedupe_key=_build_checksum_job_dedupe_key(checksum),
    )
    _insert_bank_statement_run_checker_item(database_url, job_id="job_statement_success")
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            # 中文注释：成功复用不应写新的 job，也不应写 dispatch_failed finalizer。
            before_jobs = len(connection.execute(select(jobs.c.id)).all())
            before_notifications = len(connection.execute(select(notifications.c.id)).all())
    finally:
        engine.dispose()

    result = dispatch(
        DispatchDecision(dispatch_kind="bank_statement_parse", job_type="bank_statement_parse"),
        _auth_context(),
        source_file_id="file_statement_reupload",
    )

    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            after_jobs = len(connection.execute(select(jobs.c.id)).all())
            after_notifications = len(connection.execute(select(notifications.c.id)).all())
            finalizer_rows = (
                connection.execute(
                    select(notifications).where(
                        notifications.c.job_id == "job_statement_success",
                        notifications.c.dedupe_key.like("%ingestion_task_message_finalizer%"),
                    )
                )
                .mappings()
                .all()
            )
    finally:
        engine.dispose()

    assert result.job_id == "job_statement_success"
    assert result.job_type == "bank_statement_parse"
    assert result.task_state == "succeeded"
    assert after_jobs == before_jobs
    assert after_notifications == before_notifications
    assert finalizer_rows == []


def test_dispatch_builds_submit_requests_and_skips_clarification(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from keeya_api.application.source_file_dispatch import dispatch
    from keeya_api.application.source_file_dispatch_models import DispatchDecision

    database_url = _bootstrap_dispatch_db(tmp_path, monkeypatch)
    record = _insert_source_file(
        database_url,
        source_file_id="file_statement",
        storage_key="source_files/company_demo/file_statement.csv",
    )
    captured: dict[str, object] = {}

    def submit_bank(request: Any, auth_context: AuthContext) -> object:
        captured["file_text"] = request.file_text
        captured["file_name"] = request.file_name
        captured["mime_type"] = request.mime_type
        return SimpleNamespace(
            job_id="job_bank_statement",
            job_type="bank_statement_parse",
            task_state=TaskState.QUEUED,
        )

    monkeypatch.setattr(
        "keeya_api.application.source_file_dispatch.submit_bank_statement_parse",
        submit_bank,
    )

    result = dispatch(
        DispatchDecision(dispatch_kind="bank_statement_parse", job_type="bank_statement_parse"),
        _auth_context(),
        source_file_id=record.source_file_id,
    )
    skipped = dispatch(
        DispatchDecision(
            dispatch_kind="needs_clarification",
            job_type=None,
            reason_code="needs_clarification",
        ),
        _auth_context(),
        source_file_id="file_unknown",
    )

    assert result.job_id == "job_bank_statement"
    assert "date,description,amount" in str(captured["file_text"])
    assert str(captured["file_name"]).endswith(".csv")
    assert captured["mime_type"] == "text/csv"
    assert skipped.skipped_reason_code == "needs_clarification"


def test_dispatch_builds_bank_statement_request_from_electronic_pdf_text_layer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from keeya_api.application.source_file_dispatch import dispatch
    from keeya_api.application.source_file_dispatch_models import DispatchDecision

    database_url = _bootstrap_dispatch_db(tmp_path, monkeypatch)
    fixture_pdf = (
        Path(__file__).resolve().parents[1]
        / "skills/fixtures/bank_statement/generated_fr_statement/fr_bank_statement_demo.pdf"
    )
    record = _insert_source_file(
        database_url,
        source_file_id="file_statement_pdf",
        storage_key="source_files/company_demo/file_statement_pdf.pdf",
        content=fixture_pdf.read_bytes(),
        mime_type="application/pdf",
    )
    captured: dict[str, object] = {}

    def submit_bank(request: Any, auth_context: AuthContext) -> object:
        captured["file_text"] = request.file_text
        captured["file_name"] = request.file_name
        captured["mime_type"] = request.mime_type
        return SimpleNamespace(
            job_id="job_bank_statement_pdf",
            job_type="bank_statement_parse",
            task_state=TaskState.QUEUED,
        )

    monkeypatch.setattr(
        "keeya_api.application.source_file_dispatch.submit_bank_statement_parse",
        submit_bank,
    )

    result = dispatch(
        DispatchDecision(dispatch_kind="bank_statement_parse", job_type="bank_statement_parse"),
        _auth_context(),
        source_file_id=record.source_file_id,
    )

    # 中文注释：dispatch 层必须和 `/bank-statements/parse` 一样读取已持久化 PDF 原文。
    # 这里断言传给 submit 的不是 `%PDF` sentinel，而是可进入 parser/checker 的真实文本层。
    assert result.job_id == "job_bank_statement_pdf"
    file_text = str(captured["file_text"])
    assert not file_text.startswith("%PDF")
    assert "Banque Demo France" in file_text
    assert "2026-03-03 VIREMENT CLIENT ACME SAS 2450.00 14450.00" in file_text


def test_active_lookup_filters_company_and_orders_oldest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from keeya_api.application.source_file_dispatch import dispatch
    from keeya_api.application.source_file_dispatch_models import DispatchDecision

    database_url = _bootstrap_dispatch_db(tmp_path, monkeypatch)
    _insert_source_file(
        database_url,
        source_file_id="file_ordered",
        storage_key="source_files/company_demo/file_ordered.pdf",
    )
    _insert_job(
        database_url,
        job_id="job_later",
        source_file_id="file_ordered",
        job_type="invoice_ocr",
        task_state="running",
        created_at=datetime(2026, 4, 17, 0, 0, 2, tzinfo=UTC),
    )
    _insert_job(
        database_url,
        job_id="job_earlier",
        source_file_id="file_ordered",
        job_type="invoice_ocr",
        task_state="requires_user_action",
        created_at=datetime(2026, 4, 17, 0, 0, 1, tzinfo=UTC),
    )

    result = dispatch(
        DispatchDecision(dispatch_kind="invoice_ocr", job_type="invoice_ocr"),
        _auth_context(),
        source_file_id="file_ordered",
    )

    assert result.job_id == "job_earlier"

    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            assert (
                connection.execute(select(jobs.c.id).where(jobs.c.id == "job_earlier")).scalar_one()
                == "job_earlier"
            )
    finally:
        engine.dispose()


def test_dispatch_failed_terminal_reparse_writes_finalizer_message_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from keeya_api.application.source_file_dispatch import dispatch
    from keeya_api.application.source_file_dispatch_models import DispatchDecision
    from keeya_api.application.task_inbox import get_task_inbox_item
    from keeya_api.infra.bank_statement_task.models import BankStatementConflictError

    database_url = _bootstrap_dispatch_db(tmp_path, monkeypatch)
    terminal_record = _insert_source_file(
        database_url,
        source_file_id="file_terminal_bank",
        storage_key="source_files/company_demo/file_terminal_bank.csv",
    )
    new_upload_record = _insert_source_file(
        database_url,
        source_file_id="file_terminal_bank_reupload",
        storage_key="source_files/company_demo/file_terminal_bank_reupload.csv",
        content=b"date,description,amount\n2026-04-18,Cafe,-12.30\n",
    )
    _insert_job(
        database_url,
        job_id="job_terminal_bank",
        source_file_id=terminal_record.source_file_id,
        job_type="bank_statement_parse",
        task_state="succeeded",
    )

    def reject_terminal_reparse(*_: object, **__: object) -> object:
        raise BankStatementConflictError(
            reason_code="terminal_job_reparse_forbidden",
            job_id="job_terminal_bank",
        )

    monkeypatch.setattr(
        "keeya_api.application.source_file_dispatch.submit_bank_statement_parse",
        reject_terminal_reparse,
    )

    decision = DispatchDecision(
        dispatch_kind="bank_statement_parse",
        job_type="bank_statement_parse",
    )
    with pytest.raises(BankStatementConflictError):
        dispatch(decision, _auth_context(), source_file_id=new_upload_record.source_file_id)
    with pytest.raises(BankStatementConflictError):
        dispatch(decision, _auth_context(), source_file_id=new_upload_record.source_file_id)

    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            rows = (
                connection.execute(
                    select(notifications)
                    .where(
                        notifications.c.job_id == "job_terminal_bank",
                        notifications.c.dedupe_key.like(
                            "%ingestion_task_message_finalizer%"
                        ),
                    )
                    .order_by(notifications.c.message_version.asc())
                )
                .mappings()
                .all()
            )
            job_row = (
                connection.execute(select(jobs).where(jobs.c.id == "job_terminal_bank"))
                .mappings()
                .one()
            )
    finally:
        engine.dispose()

    assert len(rows) == 1
    summary = str(rows[0]["summary"])
    assert "FAIL" in summary
    assert "terminal_job_reparse_forbidden" in summary
    assert "未能重新派单" in summary
    assert "不能重复解析" in summary
    assert "Pending" in summary
    assert "正在解析中" not in summary
    assert job_row["latest_message"] == summary

    inbox_item = get_task_inbox_item(
        auth_context=_auth_context(),
        item_id=str(rows[0]["id"]),
        surface="desktop",
        ref_type="notification",
        message_version=int(rows[0]["message_version"]),
    )
    assert inbox_item.display_summary == summary
    assert inbox_item.latest_message == summary
    assert inbox_item.latest_notification_id == rows[0]["id"]


def test_dispatch_non_terminal_bank_conflict_does_not_write_finalizer_message(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from keeya_api.application.source_file_dispatch import dispatch
    from keeya_api.application.source_file_dispatch_models import DispatchDecision
    from keeya_api.infra.bank_statement_task.models import BankStatementConflictError

    database_url = _bootstrap_dispatch_db(tmp_path, monkeypatch)
    source_record = _insert_source_file(
        database_url,
        source_file_id="file_bank_conflict",
        storage_key="source_files/company_demo/file_bank_conflict.csv",
    )
    new_upload_record = _insert_source_file(
        database_url,
        source_file_id="file_bank_conflict_reupload",
        storage_key="source_files/company_demo/file_bank_conflict_reupload.csv",
    )
    _insert_job(
        database_url,
        job_id="job_bank_conflict",
        source_file_id=source_record.source_file_id,
        job_type="bank_statement_parse",
        task_state="running",
    )

    def reject_bank_account_conflict(*_: object, **__: object) -> object:
        raise BankStatementConflictError(
            reason_code="bank_account_conflict",
            job_id="job_bank_conflict",
        )

    monkeypatch.setattr(
        "keeya_api.application.source_file_dispatch.submit_bank_statement_parse",
        reject_bank_account_conflict,
    )

    decision = DispatchDecision(
        dispatch_kind="bank_statement_parse",
        job_type="bank_statement_parse",
    )
    with pytest.raises(BankStatementConflictError):
        dispatch(decision, _auth_context(), source_file_id=new_upload_record.source_file_id)

    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            rows = (
                connection.execute(
                    select(notifications).where(
                        notifications.c.job_id == "job_bank_conflict",
                        notifications.c.dedupe_key.like(
                            "%ingestion_task_message_finalizer%"
                        ),
                    )
                )
                .mappings()
                .all()
            )
            job_row = (
                connection.execute(select(jobs).where(jobs.c.id == "job_bank_conflict"))
                .mappings()
                .one()
            )
    finally:
        engine.dispose()

    assert rows == []
    assert job_row["latest_message"] == "accepted"
