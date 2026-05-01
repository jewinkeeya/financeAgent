from __future__ import annotations

from uuid import UUID

from keeya_api.infra.telemetry import build_verifier_telemetry_events


def test_build_verifier_telemetry_events_records_request_and_completion_metadata() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_verifier_telemetry_events_records_request_and_completion_metadata
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    events = build_verifier_telemetry_events(
        company_id="company_demo",
        role="finance",
        channel="desktop",
        tool_name="parse_invoice_document",
        job_id="job_ocr_1",
        business_ref_type="source_file",
        business_ref_id="file_ocr_1",
        occurred_at="2026-04-16T10:00:00Z",
        task_state="requires_user_action",
        verification_status="FAIL",
        provider="anthropic_messages",
        model_version="claude-opus-4-6",
        model_family="claude",
        prompt_id="verification.ocr_high_risk",
        prompt_version="2026-04-16.v1",
        schema_version="verifier_agent_result.v1",
        reason_code="verifier_amount_conflict_confirmed",
        trigger_reason_code="ocr_amount_ambiguity",
        latency_ms=1234,
        token_in=900,
        token_out=55,
        evidence_hash="evidence_hash_1",
        provider_error_code=None,
    )

    assert [event["event_type"] for event in events] == [
        "verifier.invoked",
        "verifier.requested",
        "verifier.failed",
        "verifier.completed",
    ]
    for event in events:
        UUID(str(event["event_id"]))
        assert event["company_ref"] == "company_demo"
        assert event["module"] == "ocr"
        assert event["job_id"] == "job_ocr_1"
        assert event["business_ref_type"] == "source_file"
        assert event["business_ref_id"] == "file_ocr_1"
        assert event["provider"] == "anthropic_messages"
        assert event["model_version"] == "claude-opus-4-6"
        assert event["prompt_version"] == "2026-04-16.v1"
        assert event["trigger_reason_code"] == "ocr_amount_ambiguity"

    assert events[1]["compat_alias_of"] == "verifier.invoked"
    assert events[3]["compat_alias_of"] == "verifier.failed"
    completed = events[2]
    assert completed["verification_status"] == "FAIL"
    assert completed["reason_code"] == "verifier_amount_conflict_confirmed"
    assert completed["degraded"] is False
    assert completed["latency_ms"] == 1234
    assert completed["token_in"] == 900
    assert completed["token_out"] == 55
    assert completed["evidence_hash"] == "evidence_hash_1"


def test_build_verifier_telemetry_events_records_failed_provider_attempt() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_verifier_telemetry_events_records_failed_provider_attempt
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    events = build_verifier_telemetry_events(
        company_id="company_demo",
        role="finance",
        channel="desktop",
        tool_name="parse_invoice_document",
        job_id="job_ocr_2",
        business_ref_type="source_file",
        business_ref_id="file_ocr_2",
        occurred_at="2026-04-16T10:00:00Z",
        task_state="requires_user_action",
        verification_status="WARN",
        provider="anthropic_messages",
        model_version="claude-opus-4-6",
        model_family="claude",
        prompt_id="verification.ocr_high_risk",
        prompt_version="2026-04-16.v1",
        schema_version="verifier_agent_result.v1",
        reason_code="verifier_provider_timeout",
        trigger_reason_code="ocr_amount_ambiguity",
        latency_ms=3000,
        token_in=None,
        token_out=None,
        evidence_hash="evidence_hash_2",
        provider_error_code="verifier_provider_timeout",
    )

    assert [event["event_type"] for event in events] == [
        "verifier.invoked",
        "verifier.requested",
        "verifier.degraded",
        "verifier.failed",
    ]
    failed = events[2]
    assert failed["verification_status"] == "WARN"
    assert failed["reason_code"] == "verifier_provider_timeout"
    assert failed["provider_error_code"] == "verifier_provider_timeout"
    assert failed["latency_ms"] == 3000
    assert failed["degraded"] is True
    assert events[1]["compat_alias_of"] == "verifier.invoked"
    assert events[3]["compat_alias_of"] == "verifier.degraded"
