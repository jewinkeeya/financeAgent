from __future__ import annotations

from collections.abc import Mapping
from typing import cast

import httpx
import pytest

from keeya_api.application.verifier.models import (
    VerifierAgentProfile,
    VerifierEvidenceBundle,
)
from keeya_api.application.verifier.providers.base import VerifierProviderError
from keeya_api.application.verifier.providers.gemini_chat import (
    GeminiChatModelVerifierProvider,
)
from keeya_domain import VerificationStatus


def _profile() -> VerifierAgentProfile:
    return VerifierAgentProfile(
        profile_name="ocr_high_risk",
        provider_name="gemini_chat",
        model="gemini-2.5-pro-verifier",
        model_family="gemini",
        prompt_id="verifier.ocr.high_risk",
        prompt_version="2026-04-22.debug-logging",
        output_schema_version="verifier.schema.v1",
    )


def _evidence() -> VerifierEvidenceBundle:
    return VerifierEvidenceBundle(
        job_id="job_verifier_gemini_1",
        job_version=1,
        job_type="ocr.invoice_confirmed_value_promotion",
        company_id="company_demo",
        business_ref_type="source_file",
        business_ref_id="src_demo_1",
        source_channel="desktop",
        primary_model_provider="gemini",
        primary_model_family="gemini",
        primary_model="gemini-2.5-flash",
        primary_prompt_version="2026-04-22.primary",
        checker_name="invoice_amount_triangle",
        checker_status=VerificationStatus.FAIL,
        checker_reason_codes=("amount_triangle_failed",),
        checker_summary="OCR amount triangle failed.",
        checker_failure_type="amount_conflict",
        checker_required_action_type="finance_review",
        extracted_fields={"amount_ttc": "120.00"},
        source_evidence={"voucher_id": "voucher_demo_1"},
        verification_question="Does the OCR candidate remain trustworthy?",
    )


def test_gemini_chat_provider_logs_invalid_json_http_response(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_gemini_chat_provider_logs_invalid_json_http_response
    固定 Gemini verifier 在 HTTP 200 但返回体不是 JSON 时，仍然保留 request/response
    调试日志，方便定位 provider 网关或代理返回异常页面的问题。
    """

    monkeypatch.setenv("KEEYA_LLM_DEBUG_LOGGING", "true")
    caplog.set_level("INFO", logger="keeya.llm_debug")
    transport = httpx.MockTransport(
        lambda _request: httpx.Response(
            200,
            text="{not-json",
            headers={"content-type": "application/json"},
        )
    )
    provider = GeminiChatModelVerifierProvider(
        api_key="gemini-test-key",
        base_url="https://gemini.test",
        timeout_seconds=3.5,
        max_tokens=512,
        http_client_factory=lambda timeout_seconds: httpx.Client(
            transport=transport,
            timeout=timeout_seconds,
        ),
    )

    with pytest.raises(VerifierProviderError) as exc_info:
        provider.run_agent(profile=_profile(), evidence=_evidence())

    assert exc_info.value.error_code == "verifier_provider_response_invalid"
    llm_events = [
        cast(dict[str, object], record.args[0])
        for record in caplog.records
        if record.name == "keeya.llm_debug" and record.args
    ]
    assert [event["event_type"] for event in llm_events] == ["llm.request", "llm.response"]
    assert llm_events[0]["call_site"] == "verifier.ocr_high_risk"
    assert llm_events[0]["provider"] == "gemini_chat"
    assert llm_events[0]["model"] == "gemini-2.5-pro-verifier"
    assert ":generateContent" in str(llm_events[0]["request"])
    assert "ingestion write decision" in str(llm_events[0]["request"])
    assert "Do not claim OCR extraction" in str(llm_events[0]["request"])
    response_payload = cast(Mapping[str, object], llm_events[1]["response"])
    assert response_payload["status_code"] == 200
    assert "{not-json" in str(response_payload)
    assert "gemini-test-key" not in str(llm_events)
