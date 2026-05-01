from __future__ import annotations

from collections.abc import Mapping, Sequence

from keeya_skills.ingestion.bank_statement_ocr_provider import (
    extract_bank_statement_ocr_with_gemini,
    fake_bank_statement_ocr_result,
    resolve_bank_statement_ocr_provider_config,
)


class _FakeGeminiResponse:
    def __init__(self, *, parsed: Mapping[str, object] | None = None) -> None:
        self.parsed = parsed


class _FakeGeminiFiles:
    def __init__(self) -> None:
        self.uploaded_bytes: bytes | None = None

    def upload(self, *, file: str) -> dict[str, str]:
        with open(file, "rb") as handle:
            self.uploaded_bytes = handle.read()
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
        self.calls.append({"model": model, "contents": list(contents), "config": config})
        return self._responses.pop(0)


class _FakeGeminiClient:
    def __init__(self, responses: Sequence[object]) -> None:
        self.files = _FakeGeminiFiles()
        self.models = _FakeGeminiModels(responses)


def test_bank_statement_ocr_config_uses_bank_specific_env_first() -> None:
    config = resolve_bank_statement_ocr_provider_config(
        {
            "KEEYA_BANK_STATEMENT_OCR_PROVIDER": "gemini",
            "KEEYA_BANK_STATEMENT_OCR_GEMINI_MODEL": "bank-gemini-model",
            "OCR_PROVIDER": "disabled",
            "OCR_GEMINI_MODEL": "invoice-gemini-model",
            "GEMINI_API_KEY": "shared-gemini-key",
        }
    )

    assert config is not None
    assert config.provider == "gemini"
    assert config.api_key == "shared-gemini-key"
    assert config.model == "bank-gemini-model"


def test_bank_statement_ocr_config_falls_back_to_invoice_ocr_env() -> None:
    config = resolve_bank_statement_ocr_provider_config(
        {
            "OCR_PROVIDER": "gemini",
            "OCR_GEMINI_MODEL": "invoice-gemini-model",
            "GEMINI_API_KEY": "shared-gemini-key",
            "KEEYA_AGENT_PROVIDER": "anthropic_messages",
            "KEEYA_AGENT_API_KEY": "main-agent-key",
            "KEEYA_AGENT_MODEL": "claude-main-agent",
        }
    )

    assert config is not None
    assert config.provider == "gemini"
    assert config.api_key == "shared-gemini-key"
    assert config.model == "invoice-gemini-model"


def test_bank_statement_ocr_disabled_provider_reports_disabled() -> None:
    config = resolve_bank_statement_ocr_provider_config(
        {
            "KEEYA_BANK_STATEMENT_OCR_PROVIDER": "disabled",
            "OCR_PROVIDER": "gemini",
            "OCR_GEMINI_MODEL": "invoice-gemini-model",
            "GEMINI_API_KEY": "shared-gemini-key",
        }
    )
    assert config is not None

    result = fake_bank_statement_ocr_result(
        config=config,
        pdf_bytes=b"%PDF-1.7\n%%EOF",
        source_file_id="statement-disabled",
        file_name="statement.pdf",
    )

    assert result.extracted_text is None
    assert result.provider == "disabled"
    assert result.error_code == "provider_disabled"


def test_gemini_bank_statement_ocr_extracts_raw_text_from_pdf_bytes() -> None:
    client = _FakeGeminiClient(
        [
            _FakeGeminiResponse(
                parsed={
                    "text": "2024-03-15 CARD SHOP -12.34 EUR",
                    "confidence": 0.97,
                }
            )
        ]
    )
    config = resolve_bank_statement_ocr_provider_config(
        {
            "KEEYA_BANK_STATEMENT_OCR_PROVIDER": "gemini",
            "KEEYA_BANK_STATEMENT_OCR_GEMINI_MODEL": "bank-gemini-model",
            "GEMINI_API_KEY": "shared-gemini-key",
        }
    )
    assert config is not None

    result = extract_bank_statement_ocr_with_gemini(
        pdf_bytes=b"%PDF-1.7\nbank statement bytes\n%%EOF",
        source_file_id="statement-scan-1",
        file_name="statement.pdf",
        config=config,
        client=client,
        sleep=lambda _seconds: None,
    )

    assert result.extracted_text == "2024-03-15 CARD SHOP -12.34 EUR"
    assert result.provider == "gemini"
    assert result.model == "bank-gemini-model"
    assert result.error_code is None
    assert result.pages_processed == 1
    assert result.trace["confidence"] == 0.97
    assert client.files.uploaded_bytes == b"%PDF-1.7\nbank statement bytes\n%%EOF"
    assert client.models.calls[0]["model"] == "bank-gemini-model"
