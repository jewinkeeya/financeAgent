from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from keeya_api.tool_runtime.dispatcher import dispatch_tool_call
from keeya_skills.context import SkillContext
from keeya_skills.ingestion import service as ingestion_service

from .excel_fixture_helpers import build_xlsx_workbook, read_biff8_xls_receipt_workbook

_REAL_INVOICE_XLS_DIRS = (
    Path("/Users/jewin/Desktop/FinanceAgent/testfiles/AiTestingFile/invoice2019"),
    Path("/Users/jewin/Desktop/FinanceAgent/testfiles/AiTestingFile/invoice2020"),
    Path("/Users/jewin/Desktop/FinanceAgent/testfiles/AiTestingFile/Invoices 2021"),
)
_LEGACY_INVOICE_XLS_SAMPLE_COUNT = 20


def _context() -> SkillContext:
    return SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )


def _install_provider_guard(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    provider_calls: list[object] = []

    def fail_if_provider_called(**kwargs: object) -> object:
        provider_calls.append(kwargs)
        raise AssertionError("Excel invoice parsing must not call visual OCR provider")

    monkeypatch.setattr(
        ingestion_service,
        "invoice_ocr_provider",
        SimpleNamespace(extract_invoice_fields=fail_if_provider_called),
        raising=False,
    )
    return provider_calls


def _parse_invoice_excel(
    *,
    source_file_path: Path,
    mime_type: str | None,
) -> Mapping[str, object]:
    arguments: dict[str, object] = {
        "source_file_id": source_file_path.stem,
        "source_file_path": str(source_file_path),
    }
    if mime_type is not None:
        arguments["mime_type"] = mime_type
    result = dispatch_tool_call("parse_invoice_document", _context(), arguments)
    return result.payload


def _assert_deterministic_excel_payload(payload: Mapping[str, object]) -> None:
    # Worker 会把 skill payload 作为 JSON 元数据写入任务收口表；测试必须覆盖
    # deterministic Excel raw_values 中的日期等 Python 对象不能逃逸到持久化边界。
    json.dumps(payload)
    trace = cast(Mapping[str, object], payload["ocr_provider_trace"])
    assert payload["confirmed_values"] == {}
    assert trace["trace_type"] == "deterministic_xlsx_parse"
    assert trace["provider_call_status"] == "skipped"
    assert trace["skip_reason"] == "deterministic_xlsx_parse"


@pytest.mark.parametrize("mime_type", [None, "application/octet-stream"])
def test_parse_invoice_document_infers_xls_mime_from_controlled_source_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    mime_type: str | None,
) -> None:
    """
    测试说明：
    上游同步工具或浏览器上传可能只给 `.xls` 持久化路径和通用二进制 MIME。
    凭证 Excel 分流只能基于服务端受控真实路径后缀补正 MIME，不能因此调用视觉
    provider，也不能把候选字段写入 confirmed_values。
    """
    workbook_path = tmp_path / "receipt.xls"
    workbook_path.write_bytes(read_biff8_xls_receipt_workbook())
    provider_calls = _install_provider_guard(monkeypatch)

    payload = _parse_invoice_excel(source_file_path=workbook_path, mime_type=mime_type)

    normalized_values = cast(Mapping[str, object], payload["normalized_values"])
    _assert_deterministic_excel_payload(payload)
    assert normalized_values["invoice_date"] == "2026-04-25"
    assert normalized_values["amount_ttc"] == 18.4
    assert normalized_values["document_kind"] == "receipt"
    assert provider_calls == []


def test_parse_invoice_document_infers_xls_mime_from_controlled_header_when_path_has_no_suffix(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """
    测试说明：
    旧上传幂等记录或对象存储迁移可能只保留无扩展名的服务端 storage path。
    这种路径不能再依赖用户展示文件名，但可以基于受控文件内容头识别 BIFF8 XLS，
    继续进入 deterministic Excel parser，避免同一凭证在 Main Chat 审批卡里全字段缺失。
    """
    workbook_path = tmp_path / "stored-source-file"
    workbook_path.write_bytes(read_biff8_xls_receipt_workbook())
    provider_calls = _install_provider_guard(monkeypatch)

    payload = _parse_invoice_excel(
        source_file_path=workbook_path,
        mime_type="application/octet-stream",
    )

    normalized_values = cast(Mapping[str, object], payload["normalized_values"])
    trace = cast(Mapping[str, object], payload["ocr_provider_trace"])
    _assert_deterministic_excel_payload(payload)
    assert trace["excel_format"] == "xls"
    assert normalized_values["invoice_date"] == "2026-04-25"
    assert normalized_values["amount_ttc"] == 18.4
    assert normalized_values["document_kind"] == "receipt"
    assert provider_calls == []


def test_parse_invoice_document_infers_xlsx_mime_from_octet_stream_source_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    workbook_path = tmp_path / "invoice.xlsx"
    workbook_path.write_bytes(
        build_xlsx_workbook(
            [
                (
                    "Invoice",
                    [
                        ["Document", "Invoice"],
                        ["Vendor", "Acme SAS"],
                        ["Invoice number", "INV-2026-OCTET"],
                        ["Invoice date", "2026-04-25"],
                        ["Total TTC", "120.00"],
                        ["Currency", "EUR"],
                    ],
                )
            ]
        )
    )
    provider_calls = _install_provider_guard(monkeypatch)

    payload = _parse_invoice_excel(
        source_file_path=workbook_path,
        mime_type="application/octet-stream",
    )

    normalized_values = cast(Mapping[str, object], payload["normalized_values"])
    trace = cast(Mapping[str, object], payload["ocr_provider_trace"])
    _assert_deterministic_excel_payload(payload)
    assert normalized_values["invoice_number"] == "INV-2026-OCTET"
    assert normalized_values["amount_ttc"] == 120.0
    assert trace["excel_format"] == "xlsx"
    assert provider_calls == []


def test_build_parse_invoice_payload_infers_xls_mime_when_dispatcher_is_bypassed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """
    测试说明：
    部分内部调用会直接进入 ingestion service，而不是先走 tool dispatcher 的
    runtime args 整理。service/provider trace 侧也必须基于受控 `.xls` 路径补正
    通用二进制 MIME，避免重新落入视觉 provider。
    """
    workbook_path = tmp_path / "service-bypass.xls"
    workbook_path.write_bytes(read_biff8_xls_receipt_workbook())
    provider_calls = _install_provider_guard(monkeypatch)

    payload = ingestion_service.build_parse_invoice_payload(
        _context(),
        {
            "source_file_id": "service-bypass-xls",
            "source_file_path": str(workbook_path),
            "mime_type": "application/octet-stream",
        },
    )

    normalized_values = cast(Mapping[str, object], payload["normalized_values"])
    _assert_deterministic_excel_payload(payload)
    assert normalized_values["invoice_date"] == "2026-04-25"
    assert normalized_values["amount_ttc"] == 18.4
    assert provider_calls == []


def test_parse_invoice_document_keeps_damaged_xls_fail_closed_without_provider(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    workbook_path = tmp_path / "damaged.xls"
    workbook_path.write_bytes(b"not a readable excel workbook")
    provider_calls = _install_provider_guard(monkeypatch)

    payload = _parse_invoice_excel(
        source_file_path=workbook_path,
        mime_type="application/octet-stream",
    )

    trace = cast(Mapping[str, object], payload["ocr_provider_trace"])
    checker = cast(Mapping[str, object], payload["checker"])
    assert provider_calls == []
    assert trace["trace_type"] == "deterministic_xlsx_parse"
    assert trace["reason_code"] == "EXCEL_PARSE_FAIL"
    assert checker["verification_status"] == "FAIL"
    reason_codes = cast(Sequence[str], checker["reason_codes"])
    assert reason_codes[0] == "EXCEL_PARSE_FAIL"


def test_parse_invoice_document_uses_excel_parser_without_visual_provider(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    workbook_path = tmp_path / "invoice.xlsx"
    workbook_path.write_bytes(
        build_xlsx_workbook(
            [
                (
                    "Invoice",
                    [
                        ["Document", "Invoice"],
                        ["Vendor", "Acme SAS"],
                        ["Invoice number", "INV-2026-EXCEL"],
                        ["Invoice date", "2026-04-25"],
                        ["Amount HT", "100.00"],
                        ["VAT amount", "20.00"],
                        ["Total TTC", "120.00"],
                        ["Currency", "EUR"],
                    ],
                )
            ]
        )
    )

    def fail_if_provider_called(**_kwargs: object) -> object:
        raise AssertionError("Excel invoice parsing must not call visual OCR provider")

    monkeypatch.setattr(
        ingestion_service,
        "invoice_ocr_provider",
        SimpleNamespace(extract_invoice_fields=fail_if_provider_called),
        raising=False,
    )

    result = dispatch_tool_call(
        "parse_invoice_document",
        SkillContext(
            company_id="company-demo",
            role="finance",
            channel="desktop",
            locale="fr-FR",
        ),
        {
            "source_file_id": "source-file-invoice-xlsx",
            "source_file_path": str(workbook_path),
            "mime_type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        },
    )

    raw_values = cast(Mapping[str, object], result.payload["raw_values"])
    normalized_values = cast(Mapping[str, object], result.payload["normalized_values"])
    trace = cast(Mapping[str, object], result.payload["ocr_provider_trace"])

    assert raw_values["invoice_number"] == "INV-2026-EXCEL"
    assert normalized_values["invoice_date"] == "2026-04-25"
    assert normalized_values["amount_ht"] == 100.0
    assert normalized_values["tva_amount"] == 20.0
    assert normalized_values["amount_ttc"] == 120.0
    assert normalized_values["document_kind"] == "facture"
    # 中文注释：parse 阶段禁止把结构化 Excel 候选值直接写成 confirmed_values；
    # checker PASS 后的 deterministic promotion 属于后续 runtime 权限边界。
    assert result.payload["confirmed_values"] == {}
    assert trace["trace_type"] == "deterministic_xlsx_parse"
    assert trace["provider_call_status"] == "skipped"
    assert trace["skip_reason"] == "deterministic_xlsx_parse"
    assert trace["selected_sheet_name"] == "Invoice"
    matched_field_count = trace["matched_field_count"]
    assert isinstance(matched_field_count, int)
    assert matched_field_count >= 7
    assert trace["excel_format"] == "xlsx"


def test_parse_invoice_document_excel_parse_fail_is_fail_closed_without_provider(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    workbook_path = tmp_path / "broken.xlsx"
    workbook_path.write_bytes(b"not an excel workbook")

    provider_calls: list[object] = []

    def fail_if_provider_called(**kwargs: object) -> object:
        provider_calls.append(kwargs)
        raise AssertionError("Excel parse failure must not fall back to visual OCR provider")

    monkeypatch.setattr(
        ingestion_service,
        "invoice_ocr_provider",
        SimpleNamespace(extract_invoice_fields=fail_if_provider_called),
        raising=False,
    )

    result = dispatch_tool_call(
        "parse_invoice_document",
        SkillContext(
            company_id="company-demo",
            role="finance",
            channel="desktop",
            locale="fr-FR",
        ),
        {
            "source_file_id": "source-file-broken-xlsx",
            "source_file_path": str(workbook_path),
            "mime_type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        },
    )

    trace = cast(Mapping[str, object], result.payload["ocr_provider_trace"])
    checker = cast(Mapping[str, object], result.payload["checker"])

    assert provider_calls == []
    assert trace["trace_type"] == "deterministic_xlsx_parse"
    assert trace["reason_code"] == "EXCEL_PARSE_FAIL"
    assert trace["provider_call_status"] == "skipped"
    assert checker["verification_status"] == "FAIL"
    reason_codes = cast(Sequence[str], checker["reason_codes"])
    assert reason_codes[0] == "EXCEL_PARSE_FAIL"
    assert checker["required_action_type"] == "upload_missing_file"
    assert checker["failure_type"] == "file_quality"


@pytest.mark.parametrize(
    ("rows", "expected_reason_code"),
    [
        (
            [
                ("Inventory", [["SKU", "Quantity"], ["A-1", 2]]),
            ],
            "INVOICE_XLSX_NO_INVOICE_FIELDS",
        ),
        (
            [
                (
                    "Invoice A",
                    [
                        ["Vendor", "Vendor A"],
                        ["Invoice date", "2026-04-25"],
                        ["Total TTC", "12.00"],
                    ],
                ),
                (
                    "Invoice B",
                    [
                        ["Vendor", "Vendor B"],
                        ["Invoice date", "2026-04-25"],
                        ["Total TTC", "12.00"],
                    ],
                ),
            ],
            "INVOICE_XLSX_AMBIGUOUS_LAYOUT",
        ),
    ],
)
def test_parse_invoice_document_excel_layout_failures_are_primary_checker_reasons(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    rows: Sequence[tuple[str, Sequence[Sequence[object]]]],
    expected_reason_code: str,
) -> None:
    workbook_path = tmp_path / "layout_failure.xlsx"
    workbook_path.write_bytes(build_xlsx_workbook(rows))

    def fail_if_provider_called(**_kwargs: object) -> object:
        raise AssertionError("Excel layout failures must not call visual OCR provider")

    monkeypatch.setattr(
        ingestion_service,
        "invoice_ocr_provider",
        SimpleNamespace(extract_invoice_fields=fail_if_provider_called),
        raising=False,
    )

    result = dispatch_tool_call(
        "parse_invoice_document",
        SkillContext(
            company_id="company-demo",
            role="finance",
            channel="desktop",
            locale="fr-FR",
        ),
        {
            "source_file_id": f"source-file-{expected_reason_code.lower()}",
            "source_file_path": str(workbook_path),
            "mime_type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        },
    )

    trace = cast(Mapping[str, object], result.payload["ocr_provider_trace"])
    checker = cast(Mapping[str, object], result.payload["checker"])

    assert trace["reason_code"] == expected_reason_code
    assert checker["verification_status"] == "FAIL"
    reason_codes = cast(Sequence[str], checker["reason_codes"])
    assert reason_codes[0] == expected_reason_code
    assert checker["required_action_type"] == "upload_missing_file"
    assert checker["failure_type"] == "file_quality"


@pytest.mark.parametrize("mime_type", [None, "application/octet-stream"])
def test_parse_invoice_document_reads_real_legacy_invoice_xls_samples(
    monkeypatch: pytest.MonkeyPatch,
    mime_type: str | None,
) -> None:
    """用户指定 Desktop 目录中的历史 `.xls` 发票样本都应形成结构化凭证候选。"""

    sample_paths = sorted(
        path
        for directory in _REAL_INVOICE_XLS_DIRS
        if directory.exists()
        for path in directory.glob("*.xls")
    )
    if not sample_paths:
        pytest.skip("real AiTestingFile invoice .xls samples are not available")
    assert len(sample_paths) == _LEGACY_INVOICE_XLS_SAMPLE_COUNT

    def fail_if_provider_called(**_kwargs: object) -> object:
        raise AssertionError("Excel invoice parsing must not call visual OCR provider")

    monkeypatch.setattr(
        ingestion_service,
        "invoice_ocr_provider",
        SimpleNamespace(extract_invoice_fields=fail_if_provider_called),
        raising=False,
    )

    failures: list[str] = []
    for sample_path in sample_paths:
        result = dispatch_tool_call(
            "parse_invoice_document",
            SkillContext(
                company_id="company-demo",
                role="finance",
                channel="desktop",
                locale="en-US",
            ),
            {
                key: value
                for key, value in {
                    "source_file_id": sample_path.stem,
                    "source_file_path": str(sample_path),
                    "mime_type": mime_type,
                }.items()
                if value is not None
            },
        )

        # Worker 会把 skill payload 作为 JSON 元数据写入任务收口表；真实样本的
        # Excel 日期单元格不能以 Python date 对象形式逃逸到持久化边界。
        json.dumps(result.payload)
        normalized_values = cast(Mapping[str, object], result.payload["normalized_values"])
        trace = cast(Mapping[str, object], result.payload["ocr_provider_trace"])
        missing_fields = [
            field_name
            for field_name in ("invoice_date", "amount_ttc", "invoice_number", "document_kind")
            if normalized_values.get(field_name) in (None, "", [], {})
        ]
        line_items = normalized_values.get("line_items")
        if not isinstance(line_items, Sequence) or isinstance(line_items, (str, bytes)):
            missing_fields.append("line_items")
        elif not line_items:
            missing_fields.append("line_items")

        if trace.get("reason_code") is not None or missing_fields:
            failures.append(
                f"{sample_path}: reason_code={trace.get('reason_code')} "
                f"missing={missing_fields}"
            )
        checker = cast(Mapping[str, object], result.payload["checker"])
        if checker["verification_status"] == "FAIL":
            failures.append(
                f"{sample_path}: checker_status=FAIL "
                f"reason_codes={checker['reason_codes']}"
            )
        assert trace["trace_type"] == "deterministic_xlsx_parse"
        assert trace["provider_call_status"] == "skipped"
        # 中文注释：真实 Excel 样本也只能产出 raw/normalized 候选值。
        # 即使字段完整，parse 阶段不得绕过 checker/确认链路写 confirmed_values。
        assert result.payload["confirmed_values"] == {}

    assert failures == []


def test_parse_invoice_document_reads_real_legacy_invoice_xls_samples_from_suffixless_storage(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """用户指定 Desktop 目录中的历史 `.xls` 样本在无扩展名 storage path 下也应可解析。"""

    sample_paths = sorted(
        path
        for directory in _REAL_INVOICE_XLS_DIRS
        if directory.exists()
        for path in directory.glob("*.xls")
    )
    if not sample_paths:
        pytest.skip("real AiTestingFile invoice .xls samples are not available")
    assert len(sample_paths) == _LEGACY_INVOICE_XLS_SAMPLE_COUNT
    provider_calls = _install_provider_guard(monkeypatch)

    failures: list[str] = []
    for index, sample_path in enumerate(sample_paths):
        # 中文注释：这里刻意复制成无扩展名文件，模拟历史 source_file 记录或对象存储迁移
        # 只保留 opaque storage key 的情况；识别依据只能来自服务端真实文件内容头。
        storage_path = tmp_path / f"source-file-{index}"
        storage_path.write_bytes(sample_path.read_bytes())
        payload = _parse_invoice_excel(
            source_file_path=storage_path,
            mime_type="application/octet-stream",
        )

        # Worker 会把 skill payload 作为 JSON 元数据写入任务收口表；无扩展名
        # storage path 触发的 Excel 日期单元格同样必须先转成 JSON-safe 值。
        json.dumps(payload)
        normalized_values = cast(Mapping[str, object], payload["normalized_values"])
        trace = cast(Mapping[str, object], payload["ocr_provider_trace"])
        missing_fields = [
            field_name
            for field_name in ("invoice_date", "amount_ttc", "invoice_number", "document_kind")
            if normalized_values.get(field_name) in (None, "", [], {})
        ]
        if trace.get("reason_code") is not None or missing_fields:
            failures.append(
                f"{sample_path}: reason_code={trace.get('reason_code')} "
                f"missing={missing_fields}"
            )
        checker = cast(Mapping[str, object], payload["checker"])
        if checker["verification_status"] == "FAIL":
            failures.append(
                f"{sample_path}: checker_status=FAIL "
                f"reason_codes={checker['reason_codes']}"
            )
        assert trace["trace_type"] == "deterministic_xlsx_parse"
        assert trace["excel_format"] == "xls"
        assert trace["provider_call_status"] == "skipped"
        assert payload["confirmed_values"] == {}

    assert provider_calls == []
    assert failures == []
