from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast

import pytest

from keeya_api.tool_runtime.dispatcher import dispatch_tool_call
from keeya_skills.context import SkillContext
from keeya_skills.ingestion import gemini_ocr_provider, invoice_ocr_provider
from keeya_skills.ingestion import service as ingestion_service
from keeya_skills.ingestion.gemini_ocr_provider import extract_invoice_ocr_with_gemini
from keeya_skills.ingestion.ocr_provider import (
    ANTHROPIC_PROVIDER,
    DISABLED_PROVIDER,
    ERROR_PROVIDER,
    FAKE_SUCCESS_PROVIDER,
    GEMINI_DEFAULT_MODEL,
    GEMINI_PROVIDER,
    PROMPT_REF,
    PROVIDER_DISABLED,
    PROVIDER_ENV,
    PROVIDER_TIMEOUT,
    PROVIDER_UNAVAILABLE,
    TIMEOUT_PROVIDER,
    OcrProviderConfig,
    OcrProviderError,
    extract_invoice_ocr_if_enabled,
)


class _FakeGeminiResponse:
    def __init__(self, *, text: str | None = None, parsed: Mapping[str, object] | None = None):
        self.text = text
        self.parsed = parsed


class _FakeGeminiFiles:
    def __init__(self, upload_error: BaseException | None = None) -> None:
        self.uploaded_files: list[str] = []
        self._upload_error = upload_error

    def upload(self, *, file: str) -> dict[str, str]:
        self.uploaded_files.append(file)
        if self._upload_error is not None:
            raise self._upload_error
        return {"uploaded_file": file}


class _FakeGeminiModels:
    def __init__(self, responses: Sequence[object]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, object]] = []

    def generate_content(
        self,
        *,
        model: str,
        contents: Sequence[object],
        config: object,
    ) -> object:
        self.calls.append(
            {
                "model": model,
                "contents": list(contents),
                "config": config,
            }
        )
        response = self._responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response


class _FakeGeminiClient:
    def __init__(
        self,
        responses: Sequence[object],
        *,
        upload_error: BaseException | None = None,
    ) -> None:
        self.files = _FakeGeminiFiles(upload_error=upload_error)
        self.models = _FakeGeminiModels(responses)


class _HttpError(Exception):
    def __init__(self, status_code: int, message: str = "upstream failed") -> None:
        self.status_code = status_code
        super().__init__(message)


class _ReadTimeout(Exception):
    pass


def _context() -> SkillContext:
    return SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )


def _provider_config(api_key: str = "fake-api-token") -> OcrProviderConfig:
    return OcrProviderConfig(
        provider="gemini",
        api_key=api_key,
        model=GEMINI_DEFAULT_MODEL,
    )


def test_extract_invoice_ocr_if_disabled_does_not_require_gemini(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_extract_invoice_ocr_if_disabled_does_not_require_gemini
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.delenv("OCR_PROVIDER", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    source_path = tmp_path / "invoice.jpg"
    source_path.write_bytes(b"image")

    result = extract_invoice_ocr_if_enabled(
        _context(),
        {"preprocessed_file_path": str(source_path)},
    )

    assert result is None


@pytest.mark.parametrize(
    ("provider", "expected_reason_code", "expected_attempted"),
    [
        (DISABLED_PROVIDER, PROVIDER_DISABLED, False),
        (GEMINI_PROVIDER, PROVIDER_UNAVAILABLE, True),
        (ANTHROPIC_PROVIDER, PROVIDER_UNAVAILABLE, True),
        (FAKE_SUCCESS_PROVIDER, None, True),
        (ERROR_PROVIDER, PROVIDER_UNAVAILABLE, True),
        (TIMEOUT_PROVIDER, PROVIDER_TIMEOUT, True),
    ],
)
def test_invoice_ocr_provider_paths_share_trace_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    expected_reason_code: str | None,
    expected_attempted: bool,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_invoice_ocr_provider_paths_share_trace_contract
    固定 disabled/gemini/anthropic/fake/error/timeout 六类 provider 路径的统一 trace 字段。
    若失败通常说明 provider smoke 无法用同一份契约解释模型、prompt、错误码和脱敏摘要。
    """
    monkeypatch.setenv(PROVIDER_ENV, provider)
    monkeypatch.delenv("OCR_PROVIDER", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    source_path = tmp_path / "invoice.jpg"
    source_path.write_bytes(b"image")

    result = invoice_ocr_provider.extract_invoice_fields(
        source_file_path=source_path,
        mime_type="image/jpeg",
        language_hints=("fr-FR",),
        prompt_ref=PROMPT_REF,
        prompt_version="trace-contract",
    )

    assert result.trace is not None
    trace = result.trace.to_payload(raw_values_keys=result.raw_values.keys())
    assert result.prompt_ref == PROMPT_REF
    assert result.error_code == expected_reason_code
    assert trace["provider_name"] == provider
    assert trace["provider"] == provider
    assert trace["prompt_ref"] == PROMPT_REF
    assert trace["prompt_version"] == "trace-contract"
    assert trace["reason_code"] == expected_reason_code
    assert trace["error_code"] == expected_reason_code
    assert trace["attempted"] is expected_attempted
    assert "model_version" in trace
    assert trace["structured_fields"] == trace["raw_values_keys"]
    assert "raw_text" in trace
    assert result.raw_values.get("confirmed_values") is None
    assert "fake-api-token" not in str(trace)


def test_gemini_provider_uploads_preprocessed_file_and_returns_candidate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_gemini_provider_uploads_preprocessed_file_and_returns_candidate
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    source_path = tmp_path / "invoice.jpg"
    source_path.write_bytes(b"image")
    monkeypatch.setenv("KEEYA_LLM_DEBUG_LOGGING", "true")
    caplog.set_level("INFO", logger="keeya.llm_debug")
    client = _FakeGeminiClient(
        [
            _FakeGeminiResponse(
                text=json.dumps(
                    {
                        "supplier_name": "SAS Demo Fournisseur",
                        "invoice_date": "2026-04-17",
                        "amount_ht": "100.00",
                        "tva_amount": "20.00",
                        "amount_ttc": "120.00",
                        "currency": "EUR",
                        "document_type": "Facture",
                    }
                )
            )
        ]
    )

    result = extract_invoice_ocr_with_gemini(
        file_path=source_path,
        config=_provider_config(),
        client=client,
        sleep=lambda _seconds: None,
    )

    assert client.files.uploaded_files == [str(source_path)]
    assert client.models.calls[0]["model"] == GEMINI_DEFAULT_MODEL
    assert result.raw_values["supplier_name"] == "SAS Demo Fournisseur"
    assert result.raw_values["document_kind"] == "Facture"
    assert result.metadata["provider"] == "gemini"
    assert result.metadata["model"] == GEMINI_DEFAULT_MODEL
    assert "fake-api-token" not in str(result.metadata)
    llm_events = [
        cast(dict[str, object], record.args[0])
        for record in caplog.records
        if record.name == "keeya.llm_debug" and record.args
    ]
    assert [event["event_type"] for event in llm_events] == [
        "llm.request",
        "llm.response",
        "llm.request",
        "llm.response",
    ]
    assert llm_events[0]["call_site"] == "ocr.gemini_invoice.upload"
    assert llm_events[1]["call_site"] == "ocr.gemini_invoice.upload"
    assert str(source_path) in str(llm_events[0]["request"])
    assert "uploaded_file" in str(llm_events[1]["response"])
    assert llm_events[2]["call_site"] == "ocr.gemini_invoice"
    assert llm_events[0]["provider"] == "gemini"
    assert llm_events[2]["model"] == GEMINI_DEFAULT_MODEL
    assert "Extract invoice OCR fields" in str(llm_events[2]["request"])
    assert "json_object_keys" in str(llm_events[3]["response"])
    assert "SAS Demo Fournisseur" not in str(llm_events[1]["response"])
    assert "fake-api-token" not in str(llm_events)


def test_gemini_provider_uses_inline_bytes_after_upload_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_gemini_provider_uses_inline_bytes_after_upload_timeout
    固定 Gemini files.upload 超时后的同次调用恢复路径，避免扫描 PDF 因上传阶段超时
    直接落成“核心字段缺失”而没有任何 OCR 候选字段。
    """
    source_path = tmp_path / "InterGaz 05.pdf"
    source_path.write_bytes(b"%PDF-1.4\ninvoice bytes\n%%EOF")
    monkeypatch.setenv("KEEYA_LLM_DEBUG_LOGGING", "true")
    caplog.set_level("INFO", logger="keeya.llm_debug")
    client = _FakeGeminiClient(
        [
            _FakeGeminiResponse(
                text=json.dumps(
                    {
                        "supplier_name": "Intergaz SIA",
                        "invoice_date": "2021-05-20",
                        "amount_ht": "88.97",
                        "tva_amount": "18.68",
                        "amount_ttc": "107.65",
                        "currency": "EUR",
                        "document_type": "Facture",
                    }
                )
            )
        ],
        upload_error=_ReadTimeout("upload timed out"),
    )

    result = extract_invoice_ocr_with_gemini(
        file_path=source_path,
        config=_provider_config(),
        client=client,
        sleep=lambda _seconds: None,
    )

    assert client.files.uploaded_files == [str(source_path)]
    assert result.raw_values["supplier_name"] == "Intergaz SIA"
    assert result.raw_values["invoice_date"] == "2021-05-20"
    assert result.raw_values["amount_ttc"] == "107.65"
    assert client.models.calls
    inline_part = client.models.calls[0]["contents"][0]
    assert getattr(inline_part, "inline_data", None) is not None
    assert "uploaded_file" not in str(inline_part)
    llm_events = [
        cast(dict[str, object], record.args[0])
        for record in caplog.records
        if record.name == "keeya.llm_debug" and record.args
    ]
    assert [event["call_site"] for event in llm_events] == [
        "ocr.gemini_invoice.upload",
        "ocr.gemini_invoice.upload",
        "ocr.gemini_invoice.inline_fallback",
        "ocr.gemini_invoice",
        "ocr.gemini_invoice",
    ]
    assert "invoice bytes" not in str(llm_events)


def test_gemini_provider_uses_rendered_pdf_image_after_generation_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_gemini_provider_uses_rendered_pdf_image_after_generation_timeout
    固定扫描 PDF 在 Gemini PDF 输入超时后渲染成图片继续识别的 provider 兜底。
    """
    source_path = tmp_path / "InterGaz 05.pdf"
    source_path.write_bytes(b"%PDF-1.4\nscan pdf placeholder\n%%EOF")
    monkeypatch.setenv("KEEYA_LLM_DEBUG_LOGGING", "true")
    monkeypatch.setattr(
        gemini_ocr_provider,
        "_render_pdf_pages_to_jpeg_bytes",
        lambda _file_path: (
            gemini_ocr_provider._RenderedPdfPage(
                page_number=1,
                data=b"rendered invoice image",
                mime_type="image/jpeg",
            ),
        ),
    )
    caplog.set_level("INFO", logger="keeya.llm_debug")
    client = _FakeGeminiClient(
        [
            _ReadTimeout("generation timed out"),
            _FakeGeminiResponse(
                text=json.dumps(
                    {
                        "supplier_name": "INTERGAZ SIA",
                        "invoice_date": "2021-05-20",
                        "amount_ht": "88.97",
                        "tva_amount": "18.68",
                        "amount_ttc": "107.65",
                        "currency": "EUR",
                        "document_type": "invoice",
                    }
                )
            ),
        ]
    )

    result = extract_invoice_ocr_with_gemini(
        file_path=source_path,
        config=_provider_config(),
        client=client,
        sleep=lambda _seconds: None,
    )

    assert result.raw_values["supplier_name"] == "INTERGAZ SIA"
    assert result.raw_values["invoice_date"] == "2021-05-20"
    assert result.raw_values["amount_ttc"] == "107.65"
    assert result.metadata["pdf_image_fallback_used"] is True
    assert len(client.models.calls) == 2
    assert client.models.calls[0]["contents"][0] == {"uploaded_file": str(source_path)}
    rendered_part = client.models.calls[1]["contents"][0]
    assert getattr(rendered_part, "inline_data", None) is not None
    llm_events = [
        cast(dict[str, object], record.args[0])
        for record in caplog.records
        if record.name == "keeya.llm_debug" and record.args
    ]
    assert [event["call_site"] for event in llm_events] == [
        "ocr.gemini_invoice.upload",
        "ocr.gemini_invoice.upload",
        "ocr.gemini_invoice",
        "ocr.gemini_invoice",
        "ocr.gemini_invoice.pdf_image_fallback",
        "ocr.gemini_invoice",
        "ocr.gemini_invoice",
    ]
    assert "rendered invoice image" not in str(llm_events)


def test_gemini_provider_retries_invalid_json_once_with_same_input(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_gemini_provider_retries_invalid_json_once_with_same_input
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    source_path = tmp_path / "invoice.jpg"
    source_path.write_bytes(b"image")
    client = _FakeGeminiClient(
        [
            _FakeGeminiResponse(text="{not-json"),
            _FakeGeminiResponse(
                text=json.dumps(
                    {
                        "supplier_name": "ACME",
                        "invoice_date": "2026-04-17",
                        "amount_ttc": 42.0,
                        "currency": "EUR",
                        "document_kind": "facture",
                    }
                )
            ),
        ]
    )

    result = extract_invoice_ocr_with_gemini(
        file_path=source_path,
        config=_provider_config(),
        client=client,
        sleep=lambda _seconds: None,
    )

    assert result.raw_values["supplier_name"] == "ACME"
    assert len(client.models.calls) == 2
    assert client.models.calls[0]["contents"] == client.models.calls[1]["contents"]
    assert result.metadata["invalid_json_retry_count"] == 1


@pytest.mark.parametrize(
    "invalid_payload",
    [
        {
            "supplier_name": ["ACME"],
            "invoice_date": "2026-04-17",
            "amount_ttc": "120.00",
            "currency": "EUR",
            "document_type": "Facture",
        },
        {
            "supplier_name": "ACME",
            "invoice_date": ["2026-04-17"],
            "amount_ttc": "120.00",
            "currency": "EUR",
            "document_type": "Facture",
        },
        {
            "supplier_name": "ACME",
            "invoice_date": "2026-04-17",
            "amount_ttc": ["120.00"],
            "currency": "EUR",
            "document_type": "Facture",
        },
        {
            "supplier_name": "ACME",
            "invoice_date": "2026-04-17",
            "amount_ttc": "120.00",
            "currency": "EUR",
            "document_type": "Facture",
            "line_items": ["not-a-line-item"],
        },
        {
            "raw_values": {
                "supplier_name": ["ACME"],
                "invoice_date": "2026-04-17",
                "amount_ttc": "120.00",
                "currency": "EUR",
                "document_type": "Facture",
            }
        },
    ],
)
def test_gemini_provider_retries_schema_type_errors_to_limit_then_fails(
    tmp_path: Path,
    invalid_payload: Mapping[str, object],
) -> None:
    """
    测试说明：
    测试场景标识：
    test_gemini_provider_retries_schema_type_errors_to_limit_then_fails
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    source_path = tmp_path / "invoice.jpg"
    source_path.write_bytes(b"image")
    client = _FakeGeminiClient(
        [_FakeGeminiResponse(text=json.dumps(invalid_payload)) for _ in range(4)]
    )

    with pytest.raises(OcrProviderError) as exc_info:
        extract_invoice_ocr_with_gemini(
            file_path=source_path,
            config=_provider_config(),
            client=client,
            sleep=lambda _seconds: None,
        )

    assert exc_info.value.error_code == "invalid_schema"
    assert len(client.models.calls) == 4
    assert client.models.calls[0]["contents"] == client.models.calls[1]["contents"]
    assert "fake-api-token" not in str(exc_info.value)
    assert "ACME" not in str(exc_info.value)


def test_gemini_provider_classifies_transient_http_errors_without_key_leak(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_gemini_provider_classifies_transient_http_errors_without_key_leak
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    source_path = tmp_path / "invoice.jpg"
    source_path.write_bytes(b"image")
    client = _FakeGeminiClient(
        [
            _HttpError(502, "upstream saw token fake-api-token"),
            _HttpError(502, "upstream saw token fake-api-token"),
            _HttpError(502, "upstream saw token fake-api-token"),
            _HttpError(502, "upstream saw token fake-api-token"),
        ]
    )
    sleeps: list[float] = []

    with pytest.raises(OcrProviderError) as exc_info:
        extract_invoice_ocr_with_gemini(
            file_path=source_path,
            config=_provider_config(),
            client=client,
            sleep=sleeps.append,
        )

    assert exc_info.value.error_code == "transient_provider_error"
    assert exc_info.value.transient is True
    assert exc_info.value.status_code == 502
    assert sleeps == [2.0, 4.0, 8.0]
    assert "fake-api-token" not in str(exc_info.value)


def test_parse_invoice_document_returns_fail_payload_when_gemini_key_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_returns_fail_payload_when_gemini_key_missing
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("OCR_PROVIDER", "gemini")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    source_path = tmp_path / "invoice.jpg"
    source_path.write_bytes(b"image")

    result = dispatch_tool_call(
        "parse_invoice_document",
        _context(),
        {
            "source_file_id": "file-gemini-missing-key",
            "preprocessed_file_path": str(source_path),
        },
    )
    payload = result.payload
    provider_metadata = cast(Mapping[str, object], payload["ocr_provider_trace"])
    checker = cast(Mapping[str, object], payload["checker"])

    assert result.status == "ok"
    assert provider_metadata["provider"] == "gemini"
    assert provider_metadata["error_code"] == "provider_unavailable"
    assert checker["verification_status"] == "FAIL"
    assert payload["confirmed_values"] == {}
    assert "fake-api-token" not in str(payload)


def test_parse_invoice_document_returns_fail_payload_when_provider_schema_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_returns_fail_payload_when_provider_schema_fails
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """

    def fake_extract_invoice_fields(**_kwargs: object) -> invoice_ocr_provider.InvoiceOcrResult:
        return invoice_ocr_provider.InvoiceOcrResult(
            raw_values={},
            provider="gemini",
            model=GEMINI_DEFAULT_MODEL,
            prompt_ref="backend/prompts/tasks/ingestion/parse_invoice_document.md",
            latency_ms=1,
            error_code="provider_invalid_json",
            raw_response_excerpt='{"json_object_keys": ["supplier_name"]}',
        )

    monkeypatch.setattr(
        ingestion_service,
        "invoice_ocr_provider",
        type(
            "FakeInvoiceProvider",
            (),
            {"extract_invoice_fields": staticmethod(fake_extract_invoice_fields)},
        ),
    )

    result = dispatch_tool_call(
        "parse_invoice_document",
        _context(),
        {"source_file_id": "file-gemini-schema-error"},
    )
    payload = result.payload
    provider_metadata = cast(Mapping[str, object], payload["ocr_provider_trace"])
    checker = cast(Mapping[str, object], payload["checker"])

    assert result.status == "ok"
    assert provider_metadata["error_code"] == "provider_invalid_json"
    assert checker["verification_status"] == "FAIL"
    assert payload["confirmed_values"] == {}


@pytest.mark.parametrize(
    "candidate_arguments",
    [
        {
            "ocr_result": {
                "supplier_name": "ACME",
                "invoice_date": "2026-04-17",
                "amount_ttc": 120.0,
                "currency": "EUR",
                "document_kind": "Facture",
            }
        },
        {
            "raw_values": {
                "supplier_name": "ACME",
                "invoice_date": "2026-04-17",
                "amount_ttc": 120.0,
                "currency": "EUR",
                "document_kind": "Facture",
            }
        },
        {
            "normalized_values": {
                "supplier_name": "ACME",
                "invoice_date": "2026-04-17",
                "amount_ttc": 120.0,
                "currency": "EUR",
                "document_kind": "Facture",
            }
        },
        {
            "supplier_name": "ACME",
            "invoice_date": "2026-04-17",
            "amount_ttc": 120.0,
            "currency": "EUR",
            "document_kind": "Facture",
        },
    ],
)
def test_parse_invoice_document_provider_error_strips_stale_candidates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    candidate_arguments: Mapping[str, object],
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_provider_error_strips_stale_candidates
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("OCR_PROVIDER", "gemini")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    source_path = tmp_path / "invoice.jpg"
    source_path.write_bytes(b"image")

    result = dispatch_tool_call(
        "parse_invoice_document",
        _context(),
        {
            "source_file_id": "file-gemini-stale-candidate",
            "preprocessed_file_path": str(source_path),
            **candidate_arguments,
        },
    )
    payload = result.payload
    checker = cast(Mapping[str, object], payload["checker"])
    raw_values = cast(Mapping[str, object], payload["raw_values"])
    normalized_values = cast(Mapping[str, object], payload["normalized_values"])

    assert result.status == "ok"
    assert cast(Mapping[str, object], payload["ocr_provider_trace"])["attempted"] is False
    assert checker["verification_status"] in {"PASS", "WARN"}
    assert raw_values["supplier_name"] == "ACME"
    assert normalized_values["supplier_name"] == "ACME"
    assert payload["confirmed_values"] == {}


def test_parse_invoice_document_uses_provider_candidate_without_confirming(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_uses_provider_candidate_without_confirming
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    source_path = tmp_path / "invoice.jpg"
    source_path.write_bytes(b"image")
    seen_arguments: dict[str, object] = {}

    def fake_extract_invoice_fields(**kwargs: object) -> invoice_ocr_provider.InvoiceOcrResult:
        seen_arguments.update(kwargs)
        return invoice_ocr_provider.InvoiceOcrResult(
            raw_values={
                "supplier_name": "ACME",
                "invoice_date": "2026-04-17",
                "amount_ht": "100.00",
                "tva_amount": "20.00",
                "amount_ttc": "120.00",
                "currency": "EUR",
                "document_type": "Facture",
            },
            provider="gemini",
            model=GEMINI_DEFAULT_MODEL,
            prompt_ref="backend/prompts/tasks/ingestion/parse_invoice_document.md",
            latency_ms=3,
            error_code=None,
            raw_response_excerpt=(
                '{"json_object_keys": '
                '["amount_ttc", "document_type", "invoice_date", "supplier_name"]}'
            ),
        )

    monkeypatch.setattr(
        ingestion_service,
        "invoice_ocr_provider",
        type(
            "FakeInvoiceProvider",
            (),
            {"extract_invoice_fields": staticmethod(fake_extract_invoice_fields)},
        ),
    )

    result = dispatch_tool_call(
        "parse_invoice_document",
        _context(),
        {
            "source_file_id": "file-gemini-success",
            "preprocessed_file_path": str(source_path),
        },
    )
    payload = result.payload
    raw_values = cast(Mapping[str, Any], payload["raw_values"])
    normalized_values = cast(Mapping[str, Any], payload["normalized_values"])
    checker = cast(Mapping[str, object], payload["checker"])

    assert seen_arguments["source_file_path"] == str(source_path)
    assert result.status == "ok"
    assert raw_values["document_kind"] == "Facture"
    assert normalized_values["document_kind"] == "facture"
    assert payload["confirmed_values"] == {}
    assert checker["verification_status"] == "WARN"
    assert cast(Mapping[str, object], payload["ocr_provider_trace"])["provider"] == "gemini"
