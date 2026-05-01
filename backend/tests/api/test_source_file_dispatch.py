from __future__ import annotations

import base64
from dataclasses import dataclass

import pytest

from keeya_api.application import source_file_dispatch
from keeya_api.application.source_file import SourceFileDownload
from keeya_api.auth.policy import parse_session_identifier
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


@dataclass(frozen=True, slots=True)
class _DispatchRecord:
    source_file_id: str = "source-file-excel-1"
    company_id: str = "company-demo"
    storage_key: str = "source_files/company-demo/statement.xlsx"
    original_filename: str | None = "statement.xlsx"
    mime_type: str = "application/octet-stream"
    file_size: int = 128
    checksum: str = "0" * 64
    source_channel: str = "desktop"


def _auth_context(role: AppRole = AppRole.FINANCE) -> AuthContext:
    return AuthContext(
        user_id="user-finance-1",
        actor_id="user-finance-1",
        actor_type=ActorType.USER,
        company_id="company-demo",
        role=role,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=["ocr.confirm", "task.view_self"],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.NONE,
        channel=Channel.DESKTOP,
        session_id=parse_session_identifier("local:desktop:user-finance-1", Channel.DESKTOP),
        request_source=RequestSource.PAGE_ACTION,
        share_scope=None,
    )


@pytest.mark.parametrize(
    ("storage_key", "mime_type"),
    [
        ("source_files/company-demo/statement.xls", "application/octet-stream"),
        ("source_files/company-demo/statement.xlsx", "application/octet-stream"),
        ("source_files/company-demo/statement.bin", "application/vnd.ms-excel"),
        (
            "source_files/company-demo/statement.bin",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ),
        ("source_files/company-demo/statement", "application/vnd.ms-excel"),
        (
            "source_files/company-demo/statement",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ),
    ],
)
def test_decide_dispatch_routes_excel_bank_statement_inputs_with_bank_hint(
    storage_key: str,
    mime_type: str,
) -> None:
    """Excel 上传带 bank_statement hint 时仍进入既有银行流水派单。"""

    decision = source_file_dispatch.decide_dispatch(
        _DispatchRecord(storage_key=storage_key, mime_type=mime_type),
        "bank_statement",
    )

    assert decision.dispatch_kind == source_file_dispatch.BANK_STATEMENT_JOB_TYPE
    assert decision.job_type == source_file_dispatch.BANK_STATEMENT_JOB_TYPE
    assert decision.reason_code is None


@pytest.mark.parametrize(
    ("storage_key", "mime_type", "task_kind_hint"),
    [
        ("source_files/company-demo/voucher.xls", "application/octet-stream", "voucher"),
        (
            "source_files/company-demo/voucher.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "voucher",
        ),
        ("source_files/company-demo/voucher.xls", "application/vnd.ms-excel", None),
        (
            "source_files/company-demo/voucher.bin",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "invoice",
        ),
        ("source_files/company-demo/voucher.xlsx", "application/octet-stream", "receipt"),
        ("source_files/company-demo/voucher.xlsx", "application/octet-stream", "unexpected"),
    ],
)
def test_decide_dispatch_routes_non_bank_excel_to_invoice_ocr(
    storage_key: str,
    mime_type: str,
    task_kind_hint: str | None,
) -> None:
    """Excel 不是银行流水上下文时，应按 invoice/receipt 结构化解析入口派单。"""

    decision = source_file_dispatch.decide_dispatch(
        _DispatchRecord(storage_key=storage_key, mime_type=mime_type),
        task_kind_hint,
    )

    assert decision.dispatch_kind == source_file_dispatch.INVOICE_OCR_JOB_TYPE
    assert decision.job_type == source_file_dispatch.INVOICE_OCR_JOB_TYPE
    assert decision.reason_code is None


def test_dispatch_forbids_employee_excel_bank_statement_without_invoice_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """员工上传 Excel 银行流水时在 dispatch 权限边界失败，不允许改派 invoice_ocr。"""

    def fail_submit(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("forbidden bank statement must not reach submitters")

    monkeypatch.setattr(source_file_dispatch, "submit_bank_statement_parse", fail_submit)
    monkeypatch.setattr(source_file_dispatch, "submit_invoice_ocr", fail_submit)
    decision = source_file_dispatch.decide_dispatch(
        _DispatchRecord(storage_key="source_files/company-demo/statement.xlsx"),
        "bank_statement",
    )

    result = source_file_dispatch.dispatch(
        decision,
        auth_context=_auth_context(AppRole.EMPLOYEE),
        source_file_id="source-file-excel-1",
    )

    assert result.skipped_reason_code == source_file_dispatch.BANK_STATEMENT_FORBIDDEN
    assert result.job_id is None


def test_excel_bank_statement_snapshot_passes_only_bytes_and_controlled_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """既有 Excel source_file 只透传原始 bytes，不在 dispatch snapshot 合成业务行。"""

    excel_bytes = b"PK\x03\x04workbook-bytes"

    def fake_download_source_file(*_args: object, **_kwargs: object) -> SourceFileDownload:
        return SourceFileDownload(
            content=excel_bytes,
            mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            file_name="statement.xlsx",
        )

    monkeypatch.setattr(source_file_dispatch, "download_source_file", fake_download_source_file)
    monkeypatch.setattr(
        source_file_dispatch,
        "_source_file_storage_leaf_name",
        lambda **_kwargs: "statement.xlsx",
    )

    snapshot = source_file_dispatch._derive_bank_statement_snapshot(
        source_file_id="source-file-excel-1",
        auth_context=_auth_context(),
    )

    assert snapshot.file_name == "statement.xlsx"
    assert snapshot.mime_type == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    assert snapshot.file_bytes_base64 == base64.b64encode(excel_bytes).decode("ascii")
    assert "excel" in snapshot.file_text.casefold()
    assert "amount" not in snapshot.file_text.casefold()
    assert "transaction" not in snapshot.file_text.casefold()
