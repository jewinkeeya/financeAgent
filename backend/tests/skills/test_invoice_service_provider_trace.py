from __future__ import annotations

from types import SimpleNamespace

from keeya_skills.ingestion import invoice_ocr_provider
from keeya_skills.ingestion.invoice_service_provider_trace import (
    DETERMINISTIC_XLSX_PARSE_TRACE_TYPE,
    PROVIDER_FAILURE_TRACE_TYPE,
    _deterministic_xlsx_parse_trace,
    _provider_trace,
    build_provider_failure_trace,
)


def test_build_provider_failure_trace_contains_required_failure_fields() -> None:
    """provider failure trace 必须用结构化字段描述失败边界，不能只给文本摘要。"""

    trace = build_provider_failure_trace(
        reason_code="PROVIDER_TIMEOUT",
        http_status=None,
        retry_count=3,
        last_attempt_at_iso="2026-04-26T12:00:00Z",
        provider_name="gemini",
    )

    assert trace["trace_type"] == PROVIDER_FAILURE_TRACE_TYPE
    assert trace["reason_code"] == "PROVIDER_TIMEOUT"
    assert trace["error_code"] == "PROVIDER_TIMEOUT"
    assert trace["http_status"] is None
    assert trace["retry_count"] == 3
    assert trace["last_attempt_at"] == "2026-04-26T12:00:00Z"
    assert trace["provider_name"] == "gemini"


def test_provider_trace_normalizes_legacy_lowercase_failure_input() -> None:
    """旧 lowercase 只允许作为输入被归一化，trace 输出必须是四个大写码。"""

    provider_result = SimpleNamespace(
        raw_values={},
        provider="fake_provider",
        model="fake-model",
        prompt_ref=invoice_ocr_provider.PROMPT_REF,
        latency_ms=9,
        error_code="provider_quota",
        raw_response_excerpt="quota reached",
        trace=None,
        http_status=429,
        retry_count=2,
        last_attempt_at_iso="2026-04-26T12:00:00Z",
    )

    trace = _provider_trace(provider_result, {})

    assert trace["trace_type"] == PROVIDER_FAILURE_TRACE_TYPE
    assert trace["reason_code"] == "PROVIDER_QUOTA_EXCEEDED"
    assert trace["error_code"] == "PROVIDER_QUOTA_EXCEEDED"
    assert trace["http_status"] == 429
    assert trace["retry_count"] == 2
    assert trace["last_attempt_at"] == "2026-04-26T12:00:00Z"
    assert trace["provider_name"] == "fake_provider"


def test_provider_success_and_deterministic_xlsx_trace_shapes_stay_unchanged() -> None:
    """新增 failure trace 不能污染 provider success 或 deterministic xlsx trace 形态。"""

    provider_success = SimpleNamespace(
        raw_values={"invoice_date": "2026-04-26"},
        provider="fake_success",
        model="fake-model",
        prompt_ref=invoice_ocr_provider.PROMPT_REF,
        latency_ms=9,
        error_code=None,
        raw_response_excerpt='{"json_object_keys":["invoice_date"]}',
        trace=None,
        trace_id=None,
    )

    success_trace = _provider_trace(provider_success, provider_success.raw_values)
    xlsx_trace = _deterministic_xlsx_parse_trace(
        candidate_sheet_names=("Sheet1",),
        excel_format="xlsx",
        matched_field_count=3,
        parser_version="test",
        reason_code=None,
        selected_sheet_name="Sheet1",
    )

    assert success_trace["provider_name"] == "fake_success"
    assert success_trace["reason_code"] is None
    assert success_trace.get("trace_type") != PROVIDER_FAILURE_TRACE_TYPE
    assert success_trace["raw_values_keys"] == ["invoice_date"]
    assert xlsx_trace["trace_type"] == DETERMINISTIC_XLSX_PARSE_TRACE_TYPE
    assert xlsx_trace["provider_name"] == "deterministic_xlsx_parse"
