from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from keeya_skills.ingestion import invoice_ocr_provider, invoice_ocr_provider_config
from keeya_skills.ingestion.ocr_provider import PROMPT_REF, PROVIDER_ENV

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "ocr" / "invoice_provider_failures"

PROVIDER_FAILURE_CODES = {
    "PROVIDER_QUOTA_EXCEEDED",
    "PROVIDER_EMPTY_RESPONSE",
    "PROVIDER_TIMEOUT",
    "PROVIDER_NETWORK_ERROR",
}


class _ProviderHttpError(RuntimeError):
    """测试专用 provider HTTP 异常，模拟 SDK 在异常对象上暴露 status_code。"""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


def _fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8"))


def _source_file(tmp_path: Path) -> Path:
    source_path = tmp_path / "invoice.pdf"
    source_path.write_bytes(b"%PDF-1.4 provider failure fixture")
    return source_path


def _extract_with_fake_provider(
    *,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    response_or_error: object,
):
    # 中文注释：这些单测只验证 invoice OCR provider 的失败收口，
    # 不访问真实 Gemini/Anthropic，也不触碰 worker、checker 或 confirmed_values。
    monkeypatch.setenv(PROVIDER_ENV, "gemini")
    monkeypatch.setenv("GOOGLE_API_KEY", "fake-api-key")

    def fake_call_gemini_provider(**_kwargs: object) -> object:
        if isinstance(response_or_error, BaseException):
            raise response_or_error
        return response_or_error

    monkeypatch.setattr(invoice_ocr_provider, "_call_gemini_provider", fake_call_gemini_provider)
    return invoice_ocr_provider.extract_invoice_fields(
        source_file_path=_source_file(tmp_path),
        mime_type="application/pdf",
        language_hints=("fr-FR",),
        prompt_ref=PROMPT_REF,
        prompt_version="provider-failure-test",
    )


def test_invoice_provider_config_exposes_provider_failure_thresholds() -> None:
    """配置常量只约束 invoice OCR provider，不改变 provider profile/model/prompt。"""

    assert invoice_ocr_provider_config.MAX_PROVIDER_TIMEOUT_SECONDS == 45.0
    assert invoice_ocr_provider_config.MAX_PROVIDER_RETRY_ATTEMPTS == 3
    assert invoice_ocr_provider_config.QUOTA_BACKOFF_SECONDS == (2.0, 4.0, 8.0)
    assert (
        invoice_ocr_provider_config.timeout_seconds(
            {"KEEYA_INVOICE_OCR_TIMEOUT_SECONDS": "120"}
        )
        == 45.0
    )


@pytest.mark.parametrize("status_code", [429, 403])
def test_provider_quota_http_statuses_emit_provider_quota_exceeded(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    status_code: int,
) -> None:
    fixture = _fixture("provider_429.json")

    result = _extract_with_fake_provider(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        response_or_error=_ProviderHttpError(status_code, str(fixture["message"])),
    )

    assert result.error_code == "PROVIDER_QUOTA_EXCEEDED"
    assert result.trace is not None
    assert result.trace.reason_code == "PROVIDER_QUOTA_EXCEEDED"
    assert result.raw_values["invoice_date"] is None
    assert result.raw_values["amount_ttc"] is None


def test_provider_empty_json_and_all_null_fields_emit_provider_empty_response(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    fixture = _fixture("provider_empty.json")

    for response in ({}, fixture["response"]):
        result = _extract_with_fake_provider(
            monkeypatch=monkeypatch,
            tmp_path=tmp_path,
            response_or_error=response,
        )

        assert result.error_code == "PROVIDER_EMPTY_RESPONSE"
        assert result.trace is not None
        assert result.trace.reason_code == "PROVIDER_EMPTY_RESPONSE"
        assert result.raw_values["invoice_date"] is None
        assert result.raw_values["amount_ttc"] is None


def test_provider_timeout_exception_emits_provider_timeout(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    fixture = _fixture("provider_timeout.json")

    result = _extract_with_fake_provider(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        response_or_error=TimeoutError(str(fixture["message"])),
    )

    assert result.error_code == "PROVIDER_TIMEOUT"
    assert result.trace is not None
    assert result.trace.reason_code == "PROVIDER_TIMEOUT"


@pytest.mark.parametrize(
    "response_or_error",
    [
        _ProviderHttpError(500, "provider gateway failed"),
        ConnectionError("connection reset by peer"),
    ],
)
def test_provider_5xx_and_connection_errors_emit_provider_network_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    response_or_error: object,
) -> None:
    _fixture("provider_5xx.json")

    result = _extract_with_fake_provider(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        response_or_error=response_or_error,
    )

    assert result.error_code == "PROVIDER_NETWORK_ERROR"
    assert result.trace is not None
    assert result.trace.reason_code == "PROVIDER_NETWORK_ERROR"


def test_invalid_json_response_stays_outside_new_provider_failure_codes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    for response in ("{not-json", {"unexpected": "value"}, {"raw_values": {"unexpected": "value"}}):
        result = _extract_with_fake_provider(
            monkeypatch=monkeypatch,
            tmp_path=tmp_path,
            response_or_error=response,
        )

        assert result.error_code not in PROVIDER_FAILURE_CODES


# ---------------------------------------------------------------------------
# collection mode tests（task 20260428-02）
# ---------------------------------------------------------------------------


def test_extract_invoice_fields_collection_mode_fake_success_returns_payment_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FAKE_SUCCESS_PROVIDER 在 collection 模式下返回到账字段，不含发票要素。"""
    from keeya_skills.ingestion.ocr_provider import PROVIDER_ENV

    monkeypatch.setenv(PROVIDER_ENV, "fake_success")
    result = invoice_ocr_provider.extract_invoice_fields(
        source_file_path=None,
        mime_type=None,
        language_hints=None,
        prompt_ref="test-collection",
        document_intent="collection",
    )
    assert result.error_code is None
    raw = result.raw_values
    assert "payment_date" in raw
    assert "received_amount" in raw
    assert "sender_name" in raw
    # collection 模式不应包含 invoice_date 或 amount_ttc
    assert "invoice_date" not in raw or raw.get("invoice_date") is None
    assert "amount_ttc" not in raw or raw.get("amount_ttc") is None


def test_extract_invoice_fields_invoice_mode_fake_success_zero_regression(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """invoice 模式（默认）的 FAKE_SUCCESS_PROVIDER 行为零回归。"""
    from keeya_skills.ingestion.ocr_provider import PROVIDER_ENV

    monkeypatch.setenv(PROVIDER_ENV, "fake_success")
    result = invoice_ocr_provider.extract_invoice_fields(
        source_file_path=None,
        mime_type=None,
        language_hints=None,
        prompt_ref="test-invoice",
    )
    assert result.error_code is None
    raw = result.raw_values
    assert "invoice_date" in raw
    assert "amount_ttc" in raw


def test_provider_prompt_collection_mode_contains_payment_fields() -> None:
    """collection 模式 prompt 包含 payment_date / received_amount 关键词。"""
    # 中文注释：直接测试 _provider_prompt 内容，不走网络调用；
    # 集成层通过 document_intent 参数将 mode 传递到 prompt 生成函数。
    from keeya_skills.ingestion.invoice_ocr_provider import _provider_prompt

    prompt_text = _provider_prompt(
        mime_type="application/pdf",
        language_hints=("fr-FR",),
        prompt_ref="test-collection-prompt",
        document_intent="collection",
    )
    assert "payment_date" in prompt_text
    assert "received_amount" in prompt_text
    assert "invoice_date" not in prompt_text


def test_provider_prompt_invoice_mode_zero_regression() -> None:
    """invoice 模式（默认）prompt 包含 invoice_date / amount_ttc，不含 payment_date。"""
    # 中文注释：直接测试 _provider_prompt 内容，验证默认 invoice 模式零回归。
    from keeya_skills.ingestion.invoice_ocr_provider import _provider_prompt

    prompt_text = _provider_prompt(
        mime_type="application/pdf",
        language_hints=("fr-FR",),
        prompt_ref="test-invoice-prompt",
        document_intent="invoice",
    )
    assert "invoice_date" in prompt_text
    assert "amount_ttc" in prompt_text
    assert "payment_date" not in prompt_text
