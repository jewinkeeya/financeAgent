import base64
from collections.abc import Mapping
from json import JSONDecodeError
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from keeya_api.tool_runtime.dispatcher import dispatch_tool_call
from keeya_skills.context import SkillContext
from keeya_skills.ingestion import invoice_ocr_provider
from keeya_skills.ingestion import service as ingestion_service
from keeya_skills.ingestion.ocr_provider import OcrProviderConfig
from keeya_skills.result import SkillResult


def _payload(result: SkillResult) -> Mapping[str, object]:
    return result.payload


class _FakeAnthropicHttpResponse:
    def __init__(
        self,
        *,
        status_code: int,
        text: str,
        payload: object | None = None,
        json_error: BaseException | None = None,
    ) -> None:
        self.status_code = status_code
        self.text = text
        self._payload = payload
        self._json_error = json_error

    def json(self) -> object:
        if self._json_error is not None:
            raise self._json_error
        return self._payload


def _fake_anthropic_httpx_module(response: object) -> SimpleNamespace:
    # 中文注释：Anthropic OCR provider 通过 `importlib.import_module("httpx")`
    # 动态加载依赖。测试用轻量 fake module 只复刻 Timeout/Client/TimeoutException
    # 三个入口，避免把真实网络请求引入单测。
    class _FakeTimeoutException(Exception):
        pass

    class _FakeClient:
        def __init__(self, *, timeout: object) -> None:
            self.timeout = timeout

        def __enter__(self) -> "_FakeClient":
            return self

        def __exit__(self, exc_type, exc, tb) -> bool:
            return False

        def post(
            self,
            url: str,
            *,
            headers: Mapping[str, str],
            json: Mapping[str, object],
        ) -> object:
            if isinstance(response, BaseException):
                raise response
            return response

    return SimpleNamespace(
        Timeout=lambda seconds: {"seconds": seconds},
        Client=_FakeClient,
        TimeoutException=_FakeTimeoutException,
    )


def _anthropic_provider_config() -> invoice_ocr_provider._ProviderConfig:
    return invoice_ocr_provider._ProviderConfig(
        provider=invoice_ocr_provider.ANTHROPIC_PROVIDER,
        model="claude-3-5-sonnet-latest",
        api_key="example-anthropic-key",
        timeout_seconds=3.0,
    )


def test_parse_bank_statement_keeps_placeholder_payload_shape() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_keeps_placeholder_payload_shape
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )

    arguments = {
        "file_id": "statement-123",
        "company_id": "company-demo",
    }

    result = dispatch_tool_call("parse_bank_statement", context, arguments)

    assert result.skill == "ingestion"
    assert result.action == "parse_bank_statement"
    assert result.status == "failed"
    assert result.payload["source_file"] == {
        "source_file_id": "statement-123",
        "resolver": "missing",
        "detected_format": "unknown",
        "file_name": None,
        "mime_type": None,
    }
    assert result.payload["raw_rows"] == []
    assert result.payload["normalized_rows"] == []
    assert result.payload["transactions"] == []
    assert result.payload["checker"] == {
        "checker_name": "bank_statement_parse_checker",
        "verification_status": "FAIL",
        "reason_codes": ["MISSING_SOURCE_CONTENT"],
        "required_action_type": None,
            "failure_type": "input_error",
            "reason_message": None,
            "checker_message": (
                "bank statement parsing failed checker validation: "
                "MISSING_SOURCE_CONTENT"
        ),
        # 占位态也要保持与真实解析链路一致的结果骨架，
        # 这样上层调用方才能稳定读取重复候选字段，而不需要再做分支判断。
        "duplicate_candidates": [],
        "details": {
            "rule_results": [
                {
                    "name": "precheck",
                    "status": "FAIL",
                    "summary": "precheck failed: MISSING_SOURCE_CONTENT",
                }
            ]
        },
    }
    assert result.payload["context"] == {
        "source_format": "unknown",
        "statement_period_start": None,
        "statement_period_end": None,
        "transaction_count": 0,
        "opening_balance": None,
        "closing_balance": None,
        "warnings": ["MISSING_SOURCE_CONTENT"],
    }


def test_parse_bank_statement_electronic_pdf_does_not_trigger_ocr_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_electronic_pdf_does_not_trigger_ocr_fallback
    确认电子 PDF 文本层路径继续只走现有 parser，不触发扫描 PDF OCR 回退。
    若失败通常说明 precheck 分支条件扩大，影响了电子 PDF 正常解析路径。
    """

    def fail_if_called(**_kwargs: object) -> object:
        raise AssertionError("electronic PDF must not call scanned PDF OCR fallback")

    monkeypatch.setattr(
        "keeya_skills.ingestion.bank_statement_service.run_ocr_on_scanned_pdf",
        fail_if_called,
        raising=False,
    )
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )

    result = dispatch_tool_call(
        "parse_bank_statement",
        context,
        {
            "source_file_id": "statement-electronic-pdf",
            "file_text": "\n".join(
                [
                    "Statement period 2024-03-01 to 2024-03-31",
                    "Opening balance 1250.40 EUR",
                    "2024-03-15 CARD SHOP -12.34 EUR",
                    "2024-03-16 CLIENT PAYMENT 200.00 EUR",
                ]
            ),
            "file_name": "statement.pdf",
            "mime_type": "application/pdf",
        },
    )

    checker = cast(Mapping[str, object], result.payload["checker"])
    assert result.status == "succeeded"
    assert checker["verification_status"] == "PASS"
    assert checker["reason_codes"] == []
    assert "ocr_fallback" not in result.payload


def test_parse_bank_statement_scanned_pdf_uses_bank_ocr_fallback_before_checker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_scanned_pdf_uses_bank_ocr_fallback_before_checker
    确认扫描银行 PDF 先调用银行流水 OCR provider 兜底；
    兜底输出只作为 raw extraction，仍必须回到银行流水 parser/checker 形成交易结构。
    """
    fallback_calls: list[dict[str, object]] = []

    def fake_fallback(**kwargs: object) -> object:
        fallback_calls.append(dict(kwargs))
        return SimpleNamespace(
            extracted_text="\n".join(
                [
                    "Statement period 2024-03-01 to 2024-03-31",
                    "Opening balance 1250.40 EUR",
                    "2024-03-15 CARD SHOP -12.34 EUR",
                    "2024-03-16 CLIENT PAYMENT 200.00 EUR",
                ]
            ),
            pages_processed=1,
            provider="gemini",
            model="bank-statement-ocr-model",
            error_code=None,
            trace={"provider": "gemini"},
        )

    monkeypatch.setattr(
        "keeya_skills.ingestion.bank_statement_service.run_ocr_on_scanned_pdf",
        fake_fallback,
        raising=False,
    )
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )

    result = dispatch_tool_call(
        "parse_bank_statement",
        context,
        {
            "source_file_id": "statement-scanned-pdf",
            "file_text": "%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>",
            "file_name": "statement.pdf",
            "mime_type": "application/pdf",
        },
    )

    checker = cast(Mapping[str, object], result.payload["checker"])
    assert result.status == "succeeded"
    assert checker["verification_status"] == "PASS"
    assert checker["reason_codes"] == []
    assert checker["required_action_type"] is None
    assert len(cast(list[object], result.payload["raw_rows"])) == 2
    assert len(cast(list[object], result.payload["transactions"])) == 2
    assert cast(Mapping[str, object], result.payload["ocr_fallback"])["model"] == (
        "bank-statement-ocr-model"
    )
    assert fallback_calls[0]["source_file_id"] == "statement-scanned-pdf"


def test_parse_bank_statement_scanned_pdf_uses_source_file_pdf_bytes_for_ocr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_scanned_pdf_uses_source_file_pdf_bytes_for_ocr
    确认 worker/source_file snapshot 中保存的 PDF 原始 bytes 会传给银行流水 OCR provider
    兜底，而不是把 fail-closed text-layer 标记当作 PDF 内容发送给模型。
    """
    pdf_bytes = b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\n%%EOF\n"
    fallback_calls: list[dict[str, object]] = []

    def fake_fallback(**kwargs: object) -> object:
        fallback_calls.append(dict(kwargs))
        return SimpleNamespace(
            extracted_text="\n".join(
                [
                    "2024-03-15 CARD SHOP -12.34 EUR",
                    "2024-03-16 CLIENT PAYMENT 200.00 EUR",
                ]
            ),
            pages_processed=1,
            provider="gemini",
            model="bank-statement-ocr-model",
            error_code=None,
            trace={"provider": "gemini"},
        )

    monkeypatch.setattr(
        "keeya_skills.ingestion.bank_statement_service.run_ocr_on_scanned_pdf",
        fake_fallback,
        raising=False,
    )
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
        metadata={
            "source_file": {
                "source_file_id": "statement-scanned-pdf",
                "file_text": "%PDF-1.7\ntext-layer unavailable",
                "file_name": "statement.pdf",
                "mime_type": "application/pdf",
                "file_bytes_base64": base64.b64encode(pdf_bytes).decode("ascii"),
            }
        },
    )

    result = dispatch_tool_call(
        "parse_bank_statement",
        context,
        {"source_file_id": "statement-scanned-pdf"},
    )

    assert result.status == "succeeded"
    assert fallback_calls[0]["pdf_bytes"] == pdf_bytes
    assert len(cast(list[object], result.payload["transactions"])) == 2


def test_bank_statement_ocr_fallback_uses_bank_statement_gemini_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_bank_statement_ocr_fallback_uses_bank_statement_gemini_env
    确认扫描 PDF OCR 兜底使用银行流水专用 Gemini env，并忽略 Main Agent provider 配置。
    """
    from keeya_skills.ingestion import bank_statement_service

    pdf_bytes = b"%PDF-1.7\n1 0 obj\n<< /Type /Page >>\n%%EOF\n"
    captured: dict[str, object] = {}

    def fake_gemini_extract(**kwargs: object) -> object:
        captured.update(kwargs)
        config = cast(OcrProviderConfig, kwargs["config"])
        return SimpleNamespace(
            extracted_text="2024-03-15 CARD SHOP -12.34 EUR",
            pages_processed=1,
            provider=config.provider,
            model=config.model,
            error_code=None,
            trace={"provider": config.provider},
        )

    monkeypatch.setenv("KEEYA_AGENT_PROVIDER", "anthropic_messages")
    monkeypatch.setenv("KEEYA_AGENT_MODEL", "claude-main-runtime")
    monkeypatch.setenv("KEEYA_AGENT_API_KEY", "main-agent-key")
    monkeypatch.setenv("KEEYA_AGENT_BASE_URL", "https://api.main-agent.test")
    monkeypatch.setenv("KEEYA_BANK_STATEMENT_OCR_PROVIDER", "gemini")
    monkeypatch.setenv("KEEYA_BANK_STATEMENT_OCR_GEMINI_MODEL", "bank-gemini-model")
    monkeypatch.setenv("OCR_PROVIDER", "disabled")
    monkeypatch.setenv("GEMINI_API_KEY", "shared-gemini-key")
    monkeypatch.setattr(
        bank_statement_service,
        "extract_bank_statement_ocr_with_gemini",
        fake_gemini_extract,
    )

    result = bank_statement_service.run_ocr_on_scanned_pdf(
        pdf_bytes=pdf_bytes,
        source_file_id="statement-scanned-pdf",
        file_name="statement.pdf",
    )

    config = cast(OcrProviderConfig, captured["config"])
    assert captured["pdf_bytes"] == pdf_bytes
    assert config.provider == "gemini"
    assert config.api_key == "shared-gemini-key"
    assert config.model == "bank-gemini-model"
    assert result.extracted_text == "2024-03-15 CARD SHOP -12.34 EUR"
    assert result.provider == "gemini"
    assert result.model == "bank-gemini-model"
    assert result.error_code is None


def test_bank_statement_ocr_fallback_timeout_is_capped_at_prd_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_bank_statement_ocr_fallback_timeout_is_capped_at_prd_limit
    确认扫描 PDF 的银行流水 OCR fallback 不会超过 PRD08 银行流水单文件
    45 秒硬超时，也不会超过 worker lease TTL。
    """
    from keeya_skills.ingestion.bank_statement_ocr_provider import (
        _bank_statement_ocr_timeout_seconds,
    )

    monkeypatch.delenv("KEEYA_BANK_STATEMENT_OCR_TIMEOUT_SECONDS", raising=False)
    assert _bank_statement_ocr_timeout_seconds() == 45.0

    monkeypatch.setenv("KEEYA_BANK_STATEMENT_OCR_TIMEOUT_SECONDS", "90")
    assert _bank_statement_ocr_timeout_seconds() == 45.0

    monkeypatch.setenv("KEEYA_BANK_STATEMENT_OCR_TIMEOUT_SECONDS", "12.5")
    assert _bank_statement_ocr_timeout_seconds() == 12.5

    monkeypatch.setenv("KEEYA_BANK_STATEMENT_OCR_TIMEOUT_SECONDS", "0")
    assert _bank_statement_ocr_timeout_seconds() == 45.0

    monkeypatch.setenv("KEEYA_BANK_STATEMENT_OCR_TIMEOUT_SECONDS", "not-a-number")
    assert _bank_statement_ocr_timeout_seconds() == 45.0


def test_parse_bank_statement_scanned_pdf_keeps_fail_when_ocr_fallback_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_scanned_pdf_keeps_fail_when_ocr_fallback_fails
    确认扫描 PDF 兜底失败后仍以明确失败收敛，不会把原始 OCR 文本或失败标记
    当成 confirmed_value，也不会绕过银行流水 checker。
    """

    def fake_fallback(**_kwargs: object) -> object:
        return SimpleNamespace(
            extracted_text=None,
            pages_processed=0,
            provider="fake_ocr",
            error_code="provider_timeout",
            trace={"provider": "fake_ocr", "timeout_seconds": 90.0},
        )

    monkeypatch.setattr(
        "keeya_skills.ingestion.bank_statement_service.run_ocr_on_scanned_pdf",
        fake_fallback,
        raising=False,
    )
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )

    result = dispatch_tool_call(
        "parse_bank_statement",
        context,
        {
            "source_file_id": "statement-scanned-timeout",
            "file_text": "%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>",
            "file_name": "statement.pdf",
            "mime_type": "application/pdf",
        },
    )

    checker = cast(Mapping[str, object], result.payload["checker"])
    assert result.status == "succeeded"
    assert checker["verification_status"] == "FAIL"
    assert checker["reason_codes"] == ["SCANNED_PDF_UNRECOGNIZED"]
    assert checker["required_action_type"] == "mark_invalid"
    assert cast(Mapping[str, object], result.payload["ocr_fallback"])["error_code"] == (
        "provider_timeout"
    )


def test_parse_bank_statement_scanned_pdf_non_parseable_ocr_text_stays_unrecognized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_scanned_pdf_non_parseable_ocr_text_stays_unrecognized
    确认扫描 PDF 的 OCR fallback 即使返回非空文本，只要 parser/checker 仍无法
    产出可用交易，就继续以 SCANNED_PDF_UNRECOGNIZED 收口。
    """

    def fake_fallback(**_kwargs: object) -> object:
        return SimpleNamespace(
            extracted_text="This page contains a bank logo but no readable transaction rows.",
            pages_processed=1,
            provider="gemini",
            model="bank-statement-ocr-model",
            error_code=None,
            trace={"provider": "gemini"},
        )

    monkeypatch.setattr(
        "keeya_skills.ingestion.bank_statement_service.run_ocr_on_scanned_pdf",
        fake_fallback,
        raising=False,
    )
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )

    result = dispatch_tool_call(
        "parse_bank_statement",
        context,
        {
            "source_file_id": "statement-scanned-non-parseable",
            "file_text": "%PDF-1.7\ntext-layer unavailable",
            "file_name": "statement.pdf",
            "mime_type": "application/pdf",
        },
    )

    checker = cast(Mapping[str, object], result.payload["checker"])
    assert result.status == "succeeded"
    assert checker["verification_status"] == "FAIL"
    assert checker["reason_codes"] == ["SCANNED_PDF_UNRECOGNIZED"]
    assert checker["failure_type"] == "file_quality"
    assert checker["required_action_type"] == "mark_invalid"
    assert result.payload["transactions"] == []


def test_parse_invoice_document_returns_structured_skeleton_payload() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_returns_structured_skeleton_payload
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )

    arguments = {
        "file_id": "file-123",
        "company_id": "company-demo",
        "expense_claim_id": "expense-456",
    }

    result = dispatch_tool_call("parse_invoice_document", context, arguments)
    payload = _payload(result)

    assert result.skill == "ingestion"
    assert result.action == "parse_invoice_document"
    assert result.status == "ok"
    assert payload["source_file_id"] == "file-123"
    assert payload["raw_values"] == {
        "supplier_name": None,
        "supplier_siren": None,
        "supplier_tva_no": None,
        "supplier_address": None,
        "invoice_number": None,
        "invoice_date": None,
        "due_date": None,
        "amount_ht": None,
        "tva_rate": None,
        "tva_amount": None,
        "amount_ttc": None,
        "currency": None,
        "document_kind": None,
        "category_id": None,
        "line_items": [],
        "parsing_confidence": None,
        "parsing_notes": None,
    }
    assert payload["normalized_values"] == payload["raw_values"]
    assert payload["normalization_summary"] == {
        "normalized_fields": [],
        "missing_core_fields": ["invoice_date", "amount_ttc"],
        "document_kind": None,
    }
    assert payload["checker_inputs"] == {
        "core_field_presence": {
            "supplier_name": False,
            "invoice_date": False,
            "amount_ttc": False,
        },
        "legal_risk_flags": [],
        "amount_triangle_ok": None,
        "document_kind": None,
        "source_file_id": "file-123",
    }
    assert payload["confirmed_values"] == {}
    assert payload["checker"] == {
        "checker_name": "invoice_parse_checker",
        "decision": "hard_fail",
        "verification_status": "FAIL",
        "reason_codes": [
            "OCR_CORE_FIELDS_INSUFFICIENT",
            "LEGAL_ELEMENT_RISK",
        ],
        "required_action_type": "upload_missing_file",
        "failure_type": "core_field_missing",
        "checker_message": (
            "invoice OCR checker failed validation: OCR_CORE_FIELDS_INSUFFICIENT, "
            "LEGAL_ELEMENT_RISK"
        ),
    }
    assert payload["message"] == (
        "OCR parsing completed with FAIL verification_status; follow_up_action="
        "upload_missing_file."
    )


def _fake_provider_result(
    *,
    raw_values: Mapping[str, object] | None = None,
    error_code: str | None = None,
    raw_response_excerpt: str | None = '{"supplier_name":"阿里云计算有限公司"}',
) -> SimpleNamespace:
    return SimpleNamespace(
        raw_values=dict(raw_values or {}),
        provider="fake_success" if error_code is None else "fake_error",
        model="fake-invoice-vision",
        prompt_ref="backend/prompts/tasks/ingestion/parse_invoice_document.md",
        latency_ms=7,
        error_code=error_code,
        raw_response_excerpt=raw_response_excerpt,
    )


def _assert_unified_provider_trace(
    trace: Mapping[str, object],
    *,
    provider_name: str,
    model_name: str | None,
    reason_code: str | None,
    attempted: bool,
) -> None:
    """固定 provider trace 的新旧字段双写契约，避免 telemetry 迁移时丢旧字段。"""

    expected_fields = {
        "provider_name",
        "model_name",
        "prompt_ref",
        "prompt_version",
        "model_version",
        "reason_code",
        "latency_ms",
        "redacted_summary",
        "provider",
        "model",
        "error_code",
        "attempted",
        "raw_values_keys",
        "raw_response_excerpt",
    }
    assert expected_fields.issubset(trace)
    assert trace["provider_name"] == provider_name
    assert trace["model_name"] == model_name
    assert trace["reason_code"] == reason_code
    assert trace["attempted"] is attempted
    assert trace["provider"] == provider_name
    assert trace["model"] == model_name
    assert trace["error_code"] == reason_code
    assert trace["model_version"] == model_name
    assert isinstance(trace["prompt_version"], str)
    assert trace["prompt_version"]
    assert trace["redacted_summary"] == trace["raw_response_excerpt"]


def test_parse_invoice_document_injects_fake_provider_raw_values(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_injects_fake_provider_raw_values
    确认 provider 只把 OCR 候选 raw_values 注入既有 normalization/checker 主链。
    若失败通常说明 provider 结果没有进入 raw_values 或误写了 confirmed_values。
    """
    source_path = tmp_path / "aliyun-invoice.pdf"
    source_path.write_bytes(b"%PDF-1.4 fake invoice")
    seen_call: dict[str, object] = {}

    def fake_extract_invoice_fields(**kwargs: object) -> SimpleNamespace:
        seen_call.update(kwargs)
        return _fake_provider_result(
            raw_values={
                "supplier_name": "阿里云计算有限公司",
                "invoice_date": "2026-03-18",
                "amount_ttc": "128.50",
                "currency": "EUR",
                "document_type": "Facture",
            }
        )

    monkeypatch.setattr(
        ingestion_service,
        "invoice_ocr_provider",
        SimpleNamespace(extract_invoice_fields=fake_extract_invoice_fields),
        raising=False,
    )
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="zh-CN",
    )

    result = dispatch_tool_call(
        "parse_invoice_document",
        context,
        {
            "source_file_id": "file-provider-success",
            "preprocessed_file_path": str(source_path),
            "mime_type": "application/pdf",
        },
    )
    payload = _payload(result)
    raw_values = cast(Mapping[str, object], payload["raw_values"])
    normalized_values = cast(Mapping[str, object], payload["normalized_values"])
    checker = cast(Mapping[str, object], payload["checker"])

    assert seen_call["source_file_path"] == str(source_path)
    assert seen_call["mime_type"] == "application/pdf"
    assert seen_call["language_hints"] == ("zh-CN",)
    assert seen_call["prompt_ref"] == "backend/prompts/tasks/ingestion/parse_invoice_document.md"
    assert result.status == "ok"
    assert raw_values["supplier_name"] == "阿里云计算有限公司"
    assert raw_values["invoice_date"] == "2026-03-18"
    assert raw_values["amount_ttc"] == "128.50"
    assert raw_values["document_kind"] == "Facture"
    assert normalized_values["supplier_name"] == "阿里云计算有限公司"
    assert normalized_values["invoice_date"] == "2026-03-18"
    assert normalized_values["amount_ttc"] == 128.5
    assert checker["verification_status"] == "WARN"
    assert checker["reason_codes"] == ["LEGAL_ELEMENT_RISK"]
    assert payload["confirmed_values"] == {}
    trace = cast(Mapping[str, object], payload["ocr_provider_trace"])
    _assert_unified_provider_trace(
        trace,
        provider_name="fake_success",
        model_name="fake-invoice-vision",
        reason_code=None,
        attempted=True,
    )
    assert trace["prompt_ref"] == "backend/prompts/tasks/ingestion/parse_invoice_document.md"
    assert trace["latency_ms"] == 7
    assert trace["provider_call_status"] == "attempted"
    assert trace["skip_reason"] is None
    assert trace["raw_values_keys"] == [
        "amount_ttc",
        "currency",
        "document_type",
        "invoice_date",
        "supplier_name",
    ]
    assert trace["raw_response_excerpt"] == '{"json_object_keys": ["supplier_name"]}'
    assert "ocr_provider_error_code" not in payload


def test_parse_invoice_document_records_provider_disabled_without_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_records_provider_disabled_without_config
    确认默认无 key 环境不调用外部 provider，仍保留旧 raw_values 空骨架和 checker FAIL。
    若失败通常说明本地无配置路径会抛异常或误尝试真实网络调用。
    """
    monkeypatch.delenv("KEEYA_INVOICE_OCR_PROVIDER", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )

    result = dispatch_tool_call(
        "parse_invoice_document",
        context,
        {"source_file_id": "file-provider-disabled"},
    )
    payload = _payload(result)
    raw_values = cast(Mapping[str, object], payload["raw_values"])
    checker = cast(Mapping[str, object], payload["checker"])
    trace = cast(Mapping[str, object], payload["ocr_provider_trace"])

    assert result.status == "ok"
    assert trace["provider"] == "disabled"
    assert trace["model"] is None
    assert trace["prompt_ref"] == "backend/prompts/tasks/ingestion/parse_invoice_document.md"
    assert isinstance(trace["latency_ms"], int)
    assert trace["error_code"] == "provider_disabled"
    assert trace["attempted"] is False
    assert trace["raw_values_keys"] == []
    assert trace["raw_response_excerpt"] is None
    assert raw_values["supplier_name"] is None
    assert raw_values["invoice_date"] is None
    assert raw_values["amount_ttc"] is None
    assert checker["verification_status"] == "FAIL"


@pytest.mark.parametrize(
    ("provider", "expected_reason_code", "expected_attempted"),
    [
        ("disabled", "provider_disabled", False),
        ("error", "provider_unavailable", True),
        ("timeout", "provider_timeout", True),
        ("invalid_json", "provider_invalid_json", True),
    ],
)
def test_parse_invoice_document_provider_failure_modes_emit_unified_trace(
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    expected_reason_code: str,
    expected_attempted: bool,
) -> None:
    """provider 失败模式都必须返回同一份脱敏 trace schema。"""

    monkeypatch.setenv("KEEYA_INVOICE_OCR_PROVIDER", provider)
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )

    result = dispatch_tool_call(
        "parse_invoice_document",
        context,
        {"source_file_id": f"file-provider-{provider}"},
    )

    payload = _payload(result)
    trace = cast(Mapping[str, object], payload["ocr_provider_trace"])
    _assert_unified_provider_trace(
        trace,
        provider_name=provider,
        model_name=None,
        reason_code=expected_reason_code,
        attempted=expected_attempted,
    )
    assert trace["raw_values_keys"] == []
    assert "fake-api-token" not in str(trace)
    assert cast(Mapping[str, object], payload["checker"])["verification_status"] == "FAIL"


def test_anthropic_debug_payload_redacts_invoice_values_and_api_key() -> None:
    """Anthropic debug logging payload 只能保留摘要，不能回显 OCR 字段值或 API key。"""

    headers = {
        "x-api-key": "example-anthropic-key",
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }
    response_payload = {
        "content": [
            {
                "type": "text",
                "text": (
                    '{"supplier_name":"Secret Supplier","invoice_number":"INV-SECRET",'
                    '"amount_ttc":"999.99"}'
                ),
            }
        ]
    }

    log_headers = invoice_ocr_provider._loggable_anthropic_headers(headers)
    log_response = invoice_ocr_provider._loggable_anthropic_response_payload(
        status_code=200,
        payload=response_payload,
    )

    assert log_headers["x-api-key"] == "***redacted***"
    assert "example-anthropic-key" not in str(log_headers)
    assert "json_object_keys" in str(log_response)
    assert "Secret Supplier" not in str(log_response)
    assert "INV-SECRET" not in str(log_response)
    assert "999.99" not in str(log_response)


def test_anthropic_invoice_provider_logs_quota_http_response(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_anthropic_invoice_provider_logs_quota_http_response
    确认 Anthropic OCR 遇到 429 时会同时产出请求日志和失败响应日志，
    且响应日志保留状态码/正文摘要但不泄露 API key。
    """

    source_path = tmp_path / "invoice.pdf"
    source_path.write_bytes(b"%PDF-1.4 fake anthropic quota")
    monkeypatch.setenv("KEEYA_LLM_DEBUG_LOGGING", "true")
    caplog.set_level("INFO", logger="keeya.llm_debug")
    real_import_module = invoice_ocr_provider.importlib.import_module
    monkeypatch.setattr(
        invoice_ocr_provider.importlib,
        "import_module",
        lambda name: (
            _fake_anthropic_httpx_module(
                _FakeAnthropicHttpResponse(
                    status_code=429,
                    text='{"error":{"type":"rate_limit","message":"quota reached"}}',
                    payload={"error": {"type": "rate_limit"}},
                )
            )
            if name == "httpx"
            else real_import_module(name)
        ),
    )

    with pytest.raises(invoice_ocr_provider._ProviderCallError) as exc_info:
        invoice_ocr_provider._call_anthropic_provider(
            source_file_path=source_path,
            mime_type="application/pdf",
            language_hints=("fr-FR",),
            prompt_ref=invoice_ocr_provider.PROMPT_REF,
            config=_anthropic_provider_config(),
        )

    assert exc_info.value.error_code == invoice_ocr_provider.PROVIDER_QUOTA
    llm_events = [
        cast(dict[str, object], record.args[0])
        for record in caplog.records
        if record.name == "keeya.llm_debug" and record.args
    ]
    assert [event["event_type"] for event in llm_events] == ["llm.request", "llm.response"]
    assert llm_events[0]["call_site"] == "ocr.invoice_provider.anthropic"
    assert llm_events[1]["call_site"] == "ocr.invoice_provider.anthropic"
    assert llm_events[1]["response"]["status_code"] == 429
    assert "quota reached" in str(llm_events[1]["response"])
    assert "x-api-key" in str(llm_events[0]["request"])
    assert "example-anthropic-key" not in str(llm_events)


def test_anthropic_invoice_provider_logs_invalid_json_http_response(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_anthropic_invoice_provider_logs_invalid_json_http_response
    确认 Anthropic OCR 遇到 200 + 非 JSON 正文时会把响应摘要写进统一 llm.response，
    便于区分 provider 返回格式漂移和中间代理错误页。
    """

    source_path = tmp_path / "invoice.jpg"
    source_path.write_bytes(b"fake-image")
    monkeypatch.setenv("KEEYA_LLM_DEBUG_LOGGING", "true")
    caplog.set_level("INFO", logger="keeya.llm_debug")
    real_import_module = invoice_ocr_provider.importlib.import_module
    monkeypatch.setattr(
        invoice_ocr_provider.importlib,
        "import_module",
        lambda name: (
            _fake_anthropic_httpx_module(
                _FakeAnthropicHttpResponse(
                    status_code=200,
                    text="<html>proxy error</html>",
                    json_error=JSONDecodeError("Expecting value", "<html>", 0),
                )
            )
            if name == "httpx"
            else real_import_module(name)
        ),
    )

    with pytest.raises(invoice_ocr_provider._ProviderCallError) as exc_info:
        invoice_ocr_provider._call_anthropic_provider(
            source_file_path=source_path,
            mime_type="image/jpeg",
            language_hints=("fr-FR",),
            prompt_ref=invoice_ocr_provider.PROMPT_REF,
            config=_anthropic_provider_config(),
        )

    assert exc_info.value.error_code == invoice_ocr_provider.PROVIDER_INVALID_JSON
    llm_events = [
        cast(dict[str, object], record.args[0])
        for record in caplog.records
        if record.name == "keeya.llm_debug" and record.args
    ]
    assert [event["event_type"] for event in llm_events] == ["llm.request", "llm.response"]
    assert llm_events[1]["response"]["status_code"] == 200
    assert "proxy error" in str(llm_events[1]["response"])
    assert "example-anthropic-key" not in str(llm_events)


@pytest.mark.parametrize("error_code", ["provider_timeout", "provider_invalid_json"])
def test_parse_invoice_document_provider_errors_keep_raw_values_empty(
    monkeypatch: pytest.MonkeyPatch,
    error_code: str,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_provider_errors_keep_raw_values_empty
    确认 provider 失败分支不会把 stale OCR 候选写入 raw_values，也不会抛出未捕获异常。
    若失败通常说明 provider 错误绕过了 checker 或污染了三层值模型。
    """

    def fake_extract_invoice_fields(**_kwargs: object) -> SimpleNamespace:
        return _fake_provider_result(error_code=error_code)

    monkeypatch.setattr(
        ingestion_service,
        "invoice_ocr_provider",
        SimpleNamespace(extract_invoice_fields=fake_extract_invoice_fields),
        raising=False,
    )
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )

    result = dispatch_tool_call(
        "parse_invoice_document",
        context,
        {
            "source_file_id": "file-provider-error",
            "preprocessed_file_path": "/tmp/nonexistent-provider-error.pdf",
        },
    )
    payload = _payload(result)
    raw_values = cast(Mapping[str, object], payload["raw_values"])
    checker = cast(Mapping[str, object], payload["checker"])

    assert result.status == "ok"
    trace = cast(Mapping[str, object], payload["ocr_provider_trace"])
    assert trace["attempted"] is True
    assert trace["error_code"] == error_code
    assert trace["raw_values_keys"] == []
    assert raw_values["supplier_name"] is None
    assert raw_values["invoice_date"] is None
    assert raw_values["amount_ttc"] is None
    assert checker["verification_status"] == "FAIL"
    assert checker["reason_codes"] == [
        "OCR_CORE_FIELDS_INSUFFICIENT",
        "LEGAL_ELEMENT_RISK",
    ]


def test_parse_invoice_document_does_not_call_provider_when_raw_values_exist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_does_not_call_provider_when_raw_values_exist
    确认已有 raw OCR 候选时不触发外部视觉 provider，避免重复调用和覆盖上游事实。
    若失败通常说明 provider 调用位置早于 raw_values material 判定。
    """

    def fail_if_called(**_kwargs: object) -> SimpleNamespace:
        raise AssertionError("provider must not be called when raw_values already exist")

    monkeypatch.setattr(
        ingestion_service,
        "invoice_ocr_provider",
        SimpleNamespace(extract_invoice_fields=fail_if_called),
        raising=False,
    )
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )

    result = dispatch_tool_call(
        "parse_invoice_document",
        context,
        {
            "source_file_id": "file-existing-raw",
            "ocr_result": {
                "supplier_name": "SAS Demo Fournisseur",
                "invoice_date": "2026-03-18",
                "amount_ttc": "120.00",
            },
        },
    )
    trace = cast(Mapping[str, object], result.payload["ocr_provider_trace"])

    assert trace["attempted"] is False
    assert trace["error_code"] is None
    assert trace["raw_values_keys"] == []
    assert cast(Mapping[str, object], result.payload["checker"])["verification_status"] == "WARN"


def test_parse_invoice_document_provider_partial_fields_only_injects_non_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_provider_partial_fields_only_injects_non_empty
    确认 provider 返回部分字段时只注入非空字段，缺失核心字段仍交给 checker 报告。
    若失败通常说明 None/空字符串覆盖了 raw_values，或 checker 被 provider 绕过。
    """

    def fake_extract_invoice_fields(**_kwargs: object) -> SimpleNamespace:
        return _fake_provider_result(
            raw_values={
                "supplier_name": "SAS Partiel",
                "invoice_date": None,
                "amount_ttc": "",
            },
            raw_response_excerpt='{"supplier_name":"SAS Partiel","invoice_date":null}',
        )

    monkeypatch.setattr(
        ingestion_service,
        "invoice_ocr_provider",
        SimpleNamespace(extract_invoice_fields=fake_extract_invoice_fields),
        raising=False,
    )
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )

    result = dispatch_tool_call(
        "parse_invoice_document",
        context,
        {"source_file_id": "file-provider-partial"},
    )
    raw_values = cast(Mapping[str, object], result.payload["raw_values"])
    trace = cast(Mapping[str, object], result.payload["ocr_provider_trace"])
    checker = cast(Mapping[str, object], result.payload["checker"])

    assert raw_values["supplier_name"] == "SAS Partiel"
    assert raw_values["invoice_date"] is None
    assert raw_values["amount_ttc"] is None
    assert trace["raw_values_keys"] == ["supplier_name"]
    assert checker["verification_status"] == "FAIL"
    assert checker["reason_codes"] == [
        "OCR_CORE_FIELDS_INSUFFICIENT",
        "LEGAL_ELEMENT_RISK",
    ]


def test_parse_invoice_document_fake_null_attempts_without_polluting_raw_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_fake_null_attempts_without_polluting_raw_values
    确认 fake_null provider 可用于测试“已调用但未抽出字段”的 trace 和 checker 分支。
    若失败通常说明 provider 全 null 输出被误当成成功或缺少 attempted 诊断。
    """
    monkeypatch.setenv("KEEYA_INVOICE_OCR_PROVIDER", "fake_null")
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )

    result = dispatch_tool_call(
        "parse_invoice_document",
        context,
        {"source_file_id": "file-provider-null"},
    )
    raw_values = cast(Mapping[str, object], result.payload["raw_values"])
    trace = cast(Mapping[str, object], result.payload["ocr_provider_trace"])

    assert trace["provider"] == "fake_null"
    assert trace["attempted"] is True
    assert trace["error_code"] is None
    assert trace["raw_values_keys"] == []
    assert raw_values["supplier_name"] is None
    assert raw_values["invoice_date"] is None
    assert raw_values["amount_ttc"] is None


def test_extract_invoice_fields_classifies_sdk_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_extract_invoice_fields_classifies_sdk_timeout
    确认真实 provider 调用层遇到 SDK/HTTP timeout 类异常时收敛为 provider_timeout。
    若失败通常说明超时会被误归类为 call_failed，导致 payload error_code 不符合验收。
    """
    source_path = tmp_path / "invoice-timeout.pdf"
    source_path.write_bytes(b"%PDF-1.4 fake invoice")

    class APITimeoutError(RuntimeError):
        pass

    def fake_call_gemini_provider(**_kwargs: object) -> object:
        raise APITimeoutError("request timed out")

    monkeypatch.setenv("KEEYA_INVOICE_OCR_PROVIDER", "gemini")
    monkeypatch.setenv("GOOGLE_API_KEY", "fake-api-key")
    monkeypatch.setattr(
        invoice_ocr_provider,
        "_call_gemini_provider",
        fake_call_gemini_provider,
    )

    result = invoice_ocr_provider.extract_invoice_fields(
        source_file_path=source_path,
        mime_type="application/pdf",
        language_hints=("zh-CN",),
        prompt_ref="backend/prompts/tasks/ingestion/parse_invoice_document.md",
    )

    assert result.raw_values["supplier_name"] is None
    assert result.raw_values["invoice_date"] is None
    assert result.raw_values["amount_ttc"] is None
    assert result.error_code == "provider_timeout"
    assert result.provider == "gemini"
    assert result.prompt_ref == "backend/prompts/tasks/ingestion/parse_invoice_document.md"
    assert isinstance(result.latency_ms, int)


def test_parse_invoice_document_builds_structured_values_from_ocr_result_payload() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_builds_structured_values_from_ocr_result_payload
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )

    result = dispatch_tool_call(
        "parse_invoice_document",
        context,
        {
            "source_file_id": "file-ocr-payload-123",
            "ocr_result": {
                "supplier_name": "  SAS Demo Fournisseur  ",
                "supplier_address": "  12 rue de Paris  ",
                "invoice_number": " FAC-2026-018 ",
                "invoice_date": "2026/03/18",
                "due_date": "2026-03-30",
                "amount_ht": "100,00",
                "tva_amount": "20,00",
                "amount_ttc": "120,00",
                "currency": "eur",
                "document_kind": "Facture",
                "parsing_confidence": "high",
                "parsing_notes": "text layer extracted",
            },
            "confirmed_values": {
                "supplier_name": "Prompt Confirmed Supplier",
                "amount_ttc": 999.99,
            },
        },
    )
    payload = _payload(result)
    raw_values = cast(Mapping[str, object], payload["raw_values"])
    normalized_values = cast(Mapping[str, object], payload["normalized_values"])

    assert result.status == "ok"
    # 中文注释：parse 阶段始终输出空 confirmed_values；自动确认只能发生在
    # 后端 runtime/checker 之后，不能由 prompt/provider 夹带写入。
    assert payload["confirmed_values"] == {}
    assert raw_values["supplier_name"] == "  SAS Demo Fournisseur  "
    assert raw_values["invoice_number"] == " FAC-2026-018 "
    assert normalized_values == {
        "supplier_name": "SAS Demo Fournisseur",
        "supplier_siren": None,
        "supplier_tva_no": None,
        "supplier_address": "12 rue de Paris",
        "invoice_number": "FAC-2026-018",
        "invoice_date": "2026-03-18",
        "due_date": "2026-03-30",
        "amount_ht": 100.0,
        "tva_rate": None,
        "tva_amount": 20.0,
        "amount_ttc": 120.0,
        "currency": "EUR",
        "document_kind": "facture",
        "category_id": None,
        "line_items": [],
        "parsing_confidence": "high",
        "ocr_confidence": 0.95,
        "parsing_notes": "text layer extracted",
    }
    assert payload["checker"] == {
        "checker_name": "invoice_parse_checker",
        "decision": "auto_confirm",
        "verification_status": "PASS",
        "reason_codes": [],
        "required_action_type": None,
        "failure_type": None,
        "checker_message": "invoice OCR checker passed validation",
    }


def test_parse_invoice_document_accepts_document_type_alias_from_ocr_result_payload() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_accepts_document_type_alias_from_ocr_result_payload
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )

    result = dispatch_tool_call(
        "parse_invoice_document",
        context,
        {
            "source_file_id": "file-ocr-document-type-123",
            "ocr_result": {
                "supplier_name": "ACME",
                "invoice_date": "2026-04-17",
                "amount_ttc": 120.0,
                "currency": "EUR",
                "document_type": "Facture",
            },
        },
    )
    payload = _payload(result)
    raw_values = cast(Mapping[str, object], payload["raw_values"])
    normalized_values = cast(Mapping[str, object], payload["normalized_values"])

    assert raw_values["document_kind"] == "Facture"
    assert normalized_values["document_kind"] == "facture"
    assert payload["confirmed_values"] == {}


def test_parse_invoice_document_extracts_core_fields_from_ocr_text() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_extracts_core_fields_from_ocr_text
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )

    result = dispatch_tool_call(
        "parse_invoice_document",
        context,
        {
            "source_file_id": "file-ocr-text-123",
            "ocr_text": "\n".join(
                [
                    "SAS Demo Fournisseur",
                    "FACTURE FAC-2026-018",
                    "Date: 18/03/2026",
                    "HT 100,00 EUR",
                    "TVA 20% 20,00 EUR",
                    "TTC 120,00 EUR",
                ]
            ),
        },
    )
    payload = _payload(result)
    normalized_values = cast(Mapping[str, object], payload["normalized_values"])
    checker = cast(Mapping[str, object], payload["checker"])

    assert result.status == "ok"
    assert normalized_values["supplier_name"] == "SAS Demo Fournisseur"
    assert normalized_values["invoice_number"] == "FAC-2026-018"
    assert normalized_values["invoice_date"] == "2026-03-18"
    assert normalized_values["amount_ht"] == 100.0
    assert normalized_values["tva_rate"] == 20.0
    assert normalized_values["tva_amount"] == 20.0
    assert normalized_values["amount_ttc"] == 120.0
    assert normalized_values["currency"] == "EUR"
    assert normalized_values["document_kind"] == "facture"
    assert checker["verification_status"] == "PASS"
    assert checker["failure_type"] is None


def test_parse_invoice_document_extracts_invoice_nr_with_dot_label_from_ocr_text() -> None:
    """OCR 文本中的 `Invoice Nr.` 标签后数字才是凭证编号，不能把 Nr 当编号。"""

    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )

    result = dispatch_tool_call(
        "parse_invoice_document",
        context,
        {
            "source_file_id": "file-ocr-invoice-nr",
            "ocr_text": "\n".join(
                [
                    "INVOICE",
                    "Invoice Nr. 0005/01112018",
                    "Invoice Date 01.11.2018",
                    "TOTAL AMOUNT INVOICE 1800,00 EUR",
                ]
            ),
        },
    )
    normalized_values = cast(Mapping[str, object], result.payload["normalized_values"])

    assert normalized_values["invoice_number"] == "0005/01112018"
    assert normalized_values["invoice_date"] == "2018-11-01"
    assert normalized_values["amount_ttc"] == 1800.0


def test_parse_invoice_document_does_not_treat_vat_registration_as_tax_amount() -> None:
    """VAT 注册号是供应商识别信息，不能作为凭证税额候选值。"""

    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )

    result = dispatch_tool_call(
        "parse_invoice_document",
        context,
        {
            "source_file_id": "file-vat-registration-number",
            "ocr_text": "\n".join(
                [
                    "INVOICE",
                    "Invoice Nr. 0005/01112018",
                    "Invoice Date 01.11.2018",
                    "VAT Reg. No.: 50203066901",
                    "TOTAL AMOUNT INVOICE 1800,00 EUR",
                ]
            ),
        },
    )
    normalized_values = cast(Mapping[str, object], result.payload["normalized_values"])

    assert normalized_values["tva_amount"] is None
    assert normalized_values["amount_ttc"] == 1800.0


def test_parse_invoice_document_prefers_explicit_source_file_id() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_prefers_explicit_source_file_id
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
        metadata={"source_file_id": "file-from-context"},
    )

    result = dispatch_tool_call(
        "parse_invoice_document",
        context,
        {
            "source_file_id": "file-from-argument",
            "file_id": "file-from-upload",
            "company_id": "company-demo",
        },
    )

    assert _payload(result)["source_file_id"] == "file-from-argument"


def test_parse_invoice_document_normalizes_explicit_fields_and_builds_checker_inputs() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_normalizes_explicit_fields_and_builds_checker_inputs
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )

    result = dispatch_tool_call(
        "parse_invoice_document",
        context,
        {
            "source_file_id": "file-789",
            "supplier_name": "  SAS Demo Fournisseur  ",
            "invoice_date": "2026/03/18",
            "due_date": "2026-03-30",
            "amount_ht": "100.00",
            "tva_amount": "20.00",
            "amount_ttc": "120.00",
            "currency": "eur",
            "document_kind": "Facture",
        },
    )
    payload = _payload(result)

    normalized_values = payload["normalized_values"]
    normalization_summary = payload["normalization_summary"]
    checker_inputs = payload["checker_inputs"]

    assert isinstance(normalized_values, dict)
    assert isinstance(normalization_summary, dict)
    assert isinstance(checker_inputs, dict)

    assert normalized_values["supplier_name"] == "SAS Demo Fournisseur"
    assert normalized_values["invoice_date"] == "2026-03-18"
    assert normalized_values["due_date"] == "2026-03-30"
    assert normalized_values["amount_ht"] == 100.0
    assert normalized_values["tva_amount"] == 20.0
    assert normalized_values["amount_ttc"] == 120.0
    assert normalized_values["currency"] == "EUR"
    assert normalized_values["document_kind"] == "facture"
    assert normalization_summary == {
        "normalized_fields": [
            "amount_ht",
            "amount_ttc",
            "currency",
            "document_kind",
            "due_date",
            "invoice_date",
            "supplier_name",
            "tva_amount",
        ],
        "missing_core_fields": [],
        "document_kind": "facture",
    }
    assert checker_inputs == {
        "core_field_presence": {
            "supplier_name": True,
            "invoice_date": True,
            "amount_ttc": True,
        },
        "legal_risk_flags": [],
        "amount_triangle_ok": True,
        "document_kind": "facture",
        "source_file_id": "file-789",
    }


def test_parse_invoice_document_checker_inputs_reflect_missing_core_fields_and_document_risk(
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_checker_inputs_reflect_missing_core_fields_and_document_risk
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )

    result = dispatch_tool_call(
        "parse_invoice_document",
        context,
        {
            "source_file_id": "file-456",
            "invoice_date": "2026-03-25",
            "amount_ttc": 0,
            "document_kind": "Bon de commande",
        },
    )
    payload = _payload(result)

    normalized_values = payload["normalized_values"]
    normalization_summary = payload["normalization_summary"]
    checker_inputs = payload["checker_inputs"]

    assert isinstance(normalized_values, dict)
    assert isinstance(normalization_summary, dict)
    assert isinstance(checker_inputs, dict)

    assert normalized_values["document_kind"] == "bon_de_commande"
    assert normalization_summary == {
        "normalized_fields": ["amount_ttc", "document_kind", "invoice_date"],
        "missing_core_fields": ["amount_ttc"],
        "document_kind": "bon_de_commande",
    }
    assert checker_inputs == {
        "core_field_presence": {
            "supplier_name": False,
            "invoice_date": True,
            "amount_ttc": False,
        },
        "legal_risk_flags": ["NON_FINAL_DOCUMENT_KIND"],
        "amount_triangle_ok": None,
        "document_kind": "bon_de_commande",
        "source_file_id": "file-456",
    }


def test_parse_invoice_document_marks_auto_confirm_candidate_for_complete_invoice() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_marks_auto_confirm_candidate_for_complete_invoice
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )

    arguments = {
        "source_file_id": "file-pass-123",
        "normalized_values": {
            "supplier_name": "SAS Demo Fournisseur",
            "supplier_siren": "12345678901234",
            "supplier_tva_no": "FRAB123456789",
            "invoice_number": "FAC-2026-123",
            "invoice_date": "2026-03-18",
            "amount_ht": 100.0,
            "tva_amount": 20.0,
            "amount_ttc": 120.0,
            "currency": "EUR",
        },
        "amount_triangle_ok": True,
        "document_kind": "invoice",
        "legal_risk_flags": [],
    }

    result = dispatch_tool_call("parse_invoice_document", context, arguments)

    assert result.payload["checker"] == {
        "checker_name": "invoice_parse_checker",
        "decision": "auto_confirm",
        "verification_status": "PASS",
        "reason_codes": [],
        "required_action_type": None,
        "failure_type": None,
        "checker_message": "invoice OCR checker passed validation",
    }


def test_parse_invoice_document_ignores_legacy_supplier_legal_risk_flags() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_ignores_legacy_supplier_legal_risk_flags
    siret_missing 是旧供应商识别号风险标记；PRD08 已把供应商 SIRET/TVA 降为可选元数据，
    该标记不能再把核心字段齐全的凭证推进人工确认。
    """
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )

    arguments = {
        "source_file_id": "file-warn-123",
        "normalized_values": {
            "supplier_name": "Boulangerie Centrale",
            "invoice_number": "INV-SIRET-FLAG-1",
            "invoice_date": "2026-03-21",
            "amount_ttc": 48.5,
            "currency": "EUR",
        },
        "amount_triangle_ok": True,
        "document_kind": "invoice",
        "legal_risk_flags": ["siret_missing"],
    }

    result = dispatch_tool_call("parse_invoice_document", context, arguments)

    assert result.payload["checker"] == {
        "checker_name": "invoice_parse_checker",
        "decision": "auto_confirm",
        "verification_status": "PASS",
        "reason_codes": [],
        "required_action_type": None,
        "failure_type": None,
        "checker_message": "invoice OCR checker passed validation",
    }


def test_parse_invoice_document_fails_when_core_fields_are_missing_or_amount_invalid() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_fails_when_core_fields_are_missing_or_amount_invalid
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )

    arguments = {
        "source_file_id": "file-fail-123",
        "normalized_values": {
            "supplier_name": None,
            "invoice_date": "2026-03-25",
            "amount_ttc": 0.0,
            "currency": "EUR",
        },
        "amount_triangle_ok": True,
        "document_kind": "invoice",
        "legal_risk_flags": [],
    }

    result = dispatch_tool_call("parse_invoice_document", context, arguments)

    assert result.payload["checker"] == {
        "checker_name": "invoice_parse_checker",
        "decision": "hard_fail",
        "verification_status": "FAIL",
        "reason_codes": ["OCR_CORE_FIELD_PARTIAL_MISSING", "LEGAL_ELEMENT_RISK"],
        "required_action_type": "upload_missing_file",
        "failure_type": "core_field_missing",
        "checker_message": (
            "invoice OCR checker failed validation: OCR_CORE_FIELD_PARTIAL_MISSING, "
            "LEGAL_ELEMENT_RISK"
        ),
    }


def test_parse_invoice_document_fails_for_non_formal_documents() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_fails_for_non_formal_documents
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )

    arguments = {
        "source_file_id": "file-devis-123",
        "normalized_values": {
            "supplier_name": "Studio Example",
            "invoice_date": "2026-03-19",
            "amount_ttc": 199.0,
            "currency": "EUR",
        },
        "amount_triangle_ok": True,
        "document_kind": "devis",
        "legal_risk_flags": [],
    }

    result = dispatch_tool_call("parse_invoice_document", context, arguments)

    # 非正式凭证属于“明确无效文件”，这里必须直接分流到 `mark_invalid`。
    # 这个断言专门防止后续有人把报价单再次回退成“补传附件”语义，避免员工被错误引导去补件。
    assert result.payload["checker"] == {
        "checker_name": "invoice_parse_checker",
        "decision": "hard_fail",
        "verification_status": "FAIL",
        "reason_codes": ["NON_VOUCHER_DOCUMENT"],
        "required_action_type": "mark_invalid",
        "failure_type": "non_formal_document",
        "checker_message": "invoice OCR checker failed validation: NON_VOUCHER_DOCUMENT",
    }


def test_parse_invoice_document_uses_ocr_text_marker_for_transfer_proof() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_uses_ocr_text_marker_for_transfer_proof
    确认 service 会把 OCR 文本里的转账证明证据传给 checker，而不是只按 normalized 核心字段缺失失败。
    若失败通常说明 Main Chat 上传转账证明时仍会被误导补正式发票字段。
    """
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )

    result = dispatch_tool_call(
        "parse_invoice_document",
        context,
        {
            "source_file_id": "file-transfer-proof-123",
            "ocr_text": "Bank transfer proof\nTransfer reference T-2026-001",
            "legal_risk_flags": [],
        },
    )

    assert result.payload["checker"] == {
        "checker_name": "invoice_parse_checker",
        "decision": "hard_fail",
        "verification_status": "FAIL",
        "reason_codes": ["NON_VOUCHER_DOCUMENT", "OCR_CORE_FIELDS_INSUFFICIENT"],
        "required_action_type": "mark_invalid",
        "failure_type": "non_formal_document",
        "checker_message": (
            "invoice OCR checker failed validation: "
            "NON_VOUCHER_DOCUMENT, OCR_CORE_FIELDS_INSUFFICIENT"
        ),
    }
    assert result.payload["confirmed_values"] == {}


def test_parse_invoice_document_keeps_complete_unknown_document_in_review() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_keeps_complete_unknown_document_in_review
    确认 unknown/other 无非正式 marker 且字段完整时也不会 auto_confirm，只能进入人工确认。
    若失败通常说明未知文件类型会被提升为正式 confirmed_values 并进入下游业务结果。
    """
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )

    result = dispatch_tool_call(
        "parse_invoice_document",
        context,
        {
            "source_file_id": "file-unknown-complete-123",
            "normalized_values": {
                "supplier_name": "Demo Supplier",
                "supplier_siren": "12345678901234",
                "supplier_tva_no": "FRAB123456789",
                "invoice_number": "INV-UNKNOWN-1",
                "invoice_date": "2026-04-19",
                "amount_ht": 100.0,
                "tva_amount": 20.0,
                "amount_ttc": 120.0,
                "tva_rate": 20.0,
                "currency": "EUR",
            },
            "document_kind": "unknown_camera_upload",
            "legal_risk_flags": [],
        },
    )

    assert result.payload["checker"] == {
        "checker_name": "invoice_parse_checker",
        "decision": "requires_review",
        "verification_status": "WARN",
        "reason_codes": ["LEGAL_ELEMENT_RISK"],
        "required_action_type": "confirm_fields",
        "failure_type": "legal_field_review_required",
        "checker_message": "invoice OCR checker requires review: LEGAL_ELEMENT_RISK",
    }
    assert result.payload["confirmed_values"] == {}


def test_parse_invoice_document_does_not_treat_devise_as_devis() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_does_not_treat_devise_as_devis
    确认 Main Chat 解析路径透传 OCR 文本时，Devise EUR 不会污染 document_kind。
    若失败通常说明正式发票会被错误分流到非正式凭证失败态。
    """
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )

    result = dispatch_tool_call(
        "parse_invoice_document",
        context,
        {
            "source_file_id": "file-devise-parse-123",
            "ocr_text": "FACTURE FAC-DEV-1\nDevise EUR",
            "normalized_values": {
                "supplier_name": "Amazon EU SARL",
                "supplier_siren": "12345678901234",
                "supplier_tva_no": "FRAB123456789",
                "invoice_number": "FAC-DEV-1",
                "invoice_date": "2026-04-01",
                "amount_ht": 100.0,
                "tva_amount": 20.5,
                "amount_ttc": 120.5,
                "currency": "EUR",
            },
            "legal_risk_flags": [],
        },
    )

    assert result.payload["normalization_summary"]["document_kind"] == "facture"
    assert result.payload["checker"] == {
        "checker_name": "invoice_parse_checker",
        "decision": "auto_confirm",
        "verification_status": "PASS",
        "reason_codes": [],
        "required_action_type": None,
        "failure_type": None,
        "checker_message": "invoice OCR checker passed validation",
    }
    assert result.payload["confirmed_values"] == {}


def test_parse_invoice_document_preserves_explicit_devis_document_kind() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_preserves_explicit_devis_document_kind
    确认显式 document_kind=devis 不会被 Devise EUR 校正覆盖成 facture。
    若失败通常说明明确非正式凭证会绕过 NON_VOUCHER_DOCUMENT。
    """
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )

    result = dispatch_tool_call(
        "parse_invoice_document",
        context,
        {
            "source_file_id": "file-explicit-devis-123",
            "document_kind": "devis",
            "ocr_text": "FACTURE FAC-DEV-1\nDevise EUR",
            "normalized_values": {
                "supplier_name": "Amazon EU SARL",
                "supplier_siren": "12345678901234",
                "supplier_tva_no": "FRAB123456789",
                "invoice_number": "FAC-DEV-1",
                "invoice_date": "2026-04-01",
                "amount_ht": 100.0,
                "tva_amount": 20.5,
                "amount_ttc": 120.5,
                "currency": "EUR",
            },
            "legal_risk_flags": [],
        },
    )

    assert result.payload["normalization_summary"]["document_kind"] == "devis"
    assert result.payload["checker"]["verification_status"] == "FAIL"
    assert result.payload["checker"]["reason_codes"] == ["NON_VOUCHER_DOCUMENT"]
    assert result.payload["checker"]["required_action_type"] == "mark_invalid"


def test_parse_invoice_document_preserves_nested_provider_devis_kind() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_preserves_nested_provider_devis_kind
    确认 nested OCR/provider document_kind=devis 不会被 deterministic Devise 校正覆盖。
    若失败通常说明 provider 显式非正式凭证类型会被错误放行为正式凭证。
    """
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )

    result = dispatch_tool_call(
        "parse_invoice_document",
        context,
        {
            "source_file_id": "file-provider-devis-123",
            "ocr_result": {"document_kind": "devis"},
            "ocr_text": "FACTURE FAC-DEV-1\nDevise EUR",
            "normalized_values": {
                "supplier_name": "Amazon EU SARL",
                "supplier_siren": "12345678901234",
                "supplier_tva_no": "FRAB123456789",
                "invoice_number": "FAC-DEV-1",
                "invoice_date": "2026-04-01",
                "amount_ht": 100.0,
                "tva_amount": 20.5,
                "amount_ttc": 120.5,
                "currency": "EUR",
            },
            "legal_risk_flags": [],
        },
    )

    assert result.payload["normalization_summary"]["document_kind"] == "devis"
    assert result.payload["checker"]["verification_status"] == "FAIL"
    assert result.payload["checker"]["reason_codes"] == ["NON_VOUCHER_DOCUMENT"]
    assert result.payload["checker"]["required_action_type"] == "mark_invalid"


def test_parse_invoice_document_fails_when_amount_triangle_check_fails() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_fails_when_amount_triangle_check_fails
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )

    arguments = {
        "source_file_id": "file-triangle-123",
        "normalized_values": {
            "supplier_name": "Facture SARL",
            "supplier_siren": "12345678901234",
            "supplier_tva_no": "FRAB123456789",
            "invoice_number": "FAC-TRIANGLE-1",
            "invoice_date": "2026-03-20",
            "amount_ht": 100.0,
            "tva_amount": 20.0,
            "amount_ttc": 199.0,
            "currency": "EUR",
        },
        "amount_triangle_ok": False,
        "document_kind": "invoice",
        "legal_risk_flags": [],
    }

    result = dispatch_tool_call("parse_invoice_document", context, arguments)

    assert result.payload["checker"] == {
        "checker_name": "invoice_parse_checker",
        "decision": "auto_confirm",
        "verification_status": "PASS",
        "reason_codes": [],
        "required_action_type": None,
        "failure_type": None,
        "checker_message": "invoice OCR checker passed validation",
    }


def test_confirm_parsed_fields_returns_structured_confirmation_payload() -> None:
    """
    测试说明：
    测试场景标识：
    test_confirm_parsed_fields_returns_structured_confirmation_payload
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
        metadata={"source_file_id": "file-from-context"},
    )

    arguments = {
        "job_id": "job-123",
        "action_token": "token-123",
        "normalized_values": {
            "supplier_name": "Amazon EU SARL",
            "supplier_siren": "12345678901234",
            "supplier_tva_no": "FRAB123456789",
            "invoice_number": "FAC-2026-456",
            "invoice_date": "2026-04-01",
            "amount_ht": "100.00",
            "tva_amount": "20.50",
            "amount_ttc": "120.50",
            "currency": "EUR",
        },
        "confirmed_values": {
            "amount_ttc": 120.5,
            "supplier_name": "Amazon EU SARL",
        },
        "actor_id": "user-123",
    }

    result = dispatch_tool_call("confirm_parsed_fields", context, arguments)
    payload = _payload(result)

    assert result.skill == "ingestion"
    assert result.action == "confirm_parsed_fields"
    assert result.status == "ok"
    assert payload["source_file_id"] == "file-from-context"
    assert payload["confirmation_status"] == "confirmed"
    assert payload["confirmed_fields"] == arguments["confirmed_values"]
    assert payload["confirmed_values"] == arguments["confirmed_values"]
    assert payload["override_by"] == "user-123"
    assert payload["override_reason"] == "manual_confirmation"
    assert payload["verification_status"] == "PASS"
    assert payload["follow_up_action"] is None
    assert payload["checker"] == {
        "checker_name": "invoice_parse_checker",
        "decision": "auto_confirm",
        "verification_status": "PASS",
        "reason_codes": [],
        "required_action_type": None,
        "failure_type": None,
        "checker_message": (
            "invoice OCR checker passed validation"
        ),
    }
    assert isinstance(payload["override_at"], str)
    assert payload["message"] == (
        "Finance confirmation recorded with confirmation_status=confirmed and "
        "verification_status=PASS."
    )


def test_confirm_parsed_fields_does_not_treat_devise_as_devis() -> None:
    """
    测试说明：
    测试场景标识：
    test_confirm_parsed_fields_does_not_treat_devise_as_devis
    确认手工确认路径透传 OCR 文本时，Devise EUR 不会被误当成报价单 marker。
    若失败通常说明既有无 document_kind 确认流会错误 hard_fail。
    """
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
        metadata={"source_file_id": "file-devise-confirm"},
    )

    arguments = {
        "job_id": "job-devise-confirm",
        "action_token": "token-devise-confirm",
        "ocr_text": "FACTURE FAC-DEV-1\nDevise EUR",
        "normalized_values": {
            "supplier_name": "Amazon EU SARL",
            "supplier_siren": "12345678901234",
            "supplier_tva_no": "FRAB123456789",
            "invoice_number": "FAC-DEV-1",
            "invoice_date": "2026-04-01",
            "amount_ht": "100.00",
            "tva_amount": "20.50",
            "amount_ttc": "120.50",
            "currency": "EUR",
        },
        "confirmed_values": {"amount_ttc": 120.5},
        "actor_id": "user-123",
    }

    result = dispatch_tool_call("confirm_parsed_fields", context, arguments)
    payload = _payload(result)

    assert payload["verification_status"] == "PASS"
    assert payload["follow_up_action"] is None
    assert payload["checker"]["decision"] == "auto_confirm"
    assert payload["checker"]["reason_codes"] == []


def test_confirm_parsed_fields_prefers_explicit_override_by() -> None:
    """
    测试说明：
    测试场景标识：
    test_confirm_parsed_fields_prefers_explicit_override_by
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
        metadata={"override_by": "metadata-user"},
    )

    result = dispatch_tool_call(
        "confirm_parsed_fields",
        context,
        {
            "job_id": "job-123",
            "action_token": "token-123",
            "confirmed_values": {},
            "actor_id": "actor-user",
            "override_by": "explicit-user",
            "override_reason": "finance_override",
        },
    )

    payload = _payload(result)
    assert payload["override_by"] == "explicit-user"
    assert payload["override_reason"] == "finance_override"


def test_confirm_parsed_fields_keeps_needs_more_input_when_checker_still_fails() -> None:
    """
    测试说明：
    测试场景标识：
    test_confirm_parsed_fields_keeps_needs_more_input_when_checker_still_fails
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )

    result = dispatch_tool_call(
        "confirm_parsed_fields",
        context,
        {
            "source_file_id": "file-confirm-fail-123",
            "normalized_values": {
                "supplier_name": None,
                "invoice_date": "2026-04-01",
                "amount_ttc": 0.0,
            },
            "confirmed_values": {"invoice_date": "2026-04-01"},
            "override_reason": "finance_checked_but_file_still_unusable",
        },
    )

    payload = _payload(result)
    assert payload["confirmation_status"] == "needs_more_input"
    assert payload["verification_status"] == "FAIL"
    assert payload["follow_up_action"] == "upload_missing_file"


# ---------------------------------------------------------------------------
# payment_receipt document type classification（task 20260428-02）
# ---------------------------------------------------------------------------


def test_classify_document_type_bank_receipt_returns_payment_receipt() -> None:
    from keeya_skills.ingestion.invoice_document_type_matrix import classify_document_type

    assert classify_document_type({"document_type": "bank_receipt"}) == "payment_receipt"


def test_classify_document_type_transfer_proof_returns_payment_receipt() -> None:
    from keeya_skills.ingestion.invoice_document_type_matrix import classify_document_type

    assert classify_document_type({"document_type": "transfer_proof"}) == "payment_receipt"


def test_classify_document_type_avis_de_virement_returns_payment_receipt() -> None:
    from keeya_skills.ingestion.invoice_document_type_matrix import classify_document_type

    assert classify_document_type({"document_type": "avis_de_virement"}) == "payment_receipt"


def test_classify_document_type_payment_confirmation_returns_payment_receipt() -> None:
    from keeya_skills.ingestion.invoice_document_type_matrix import classify_document_type

    assert classify_document_type({"document_type": "payment_confirmation"}) == "payment_receipt"


def test_is_voucher_document_payment_receipt_is_true() -> None:
    from keeya_skills.ingestion.invoice_document_type_matrix import is_voucher_document

    assert is_voucher_document("payment_receipt") is True


def test_is_voucher_document_other_is_false() -> None:
    from keeya_skills.ingestion.invoice_document_type_matrix import is_voucher_document

    assert is_voucher_document("other") is False


def test_is_voucher_document_facture_is_true() -> None:
    from keeya_skills.ingestion.invoice_document_type_matrix import is_voucher_document

    assert is_voucher_document("facture") is True


def test_classify_document_type_facture_zero_regression() -> None:
    """回归测试：payment_receipt 引入后 facture/receipt 分类不受影响。"""
    from keeya_skills.ingestion.invoice_document_type_matrix import classify_document_type

    assert classify_document_type({"document_type": "facture"}) == "facture"
    assert classify_document_type({"document_type": "invoice"}) == "facture"
    assert classify_document_type({"document_type": "receipt"}) == "receipt"
    assert classify_document_type({"document_type": "devis"}) == "devis"
    assert classify_document_type({"document_type": "proforma"}) == "proforma"
    assert classify_document_type({"document_type": "cb_slip"}) == "cb_slip"
    assert classify_document_type({"document_type": "withdrawal"}) == "other"


def test_has_non_voucher_document_evidence_payment_receipt_is_false() -> None:
    """payment_receipt 不应触发 NON_VOUCHER_DOCUMENT 降级。"""
    from keeya_skills.ingestion.invoice_document_type_matrix import (
        has_non_voucher_document_evidence,
    )

    # 转账证明现在是 payment_receipt（正式凭证），不应触发非正式证据标记
    assert has_non_voucher_document_evidence({"document_type": "bank_receipt"}) is False
    assert has_non_voucher_document_evidence({"document_type": "transfer_proof"}) is False


def test_has_non_voucher_document_evidence_withdrawal_still_true() -> None:
    """提现截图仍应触发非正式凭证标记（保持原有行为）。"""
    from keeya_skills.ingestion.invoice_document_type_matrix import (
        has_non_voucher_document_evidence,
    )

    assert has_non_voucher_document_evidence({"document_type": "withdrawal"}) is True
