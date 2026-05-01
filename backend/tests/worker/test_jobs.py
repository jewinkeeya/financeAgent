from collections.abc import Callable

from keeya_api.infra.telemetry import (
    build_bank_statement_telemetry_events,
    build_ocr_action_protection_event,
    build_ocr_telemetry_events,
)
from keeya_domain.jobs import JobState
from keeya_domain.shared import Channel, VerificationStatus
from keeya_worker.pipelines.ingestion import build_ingestion_worker_events
from keeya_worker.pipelines.ocr import (
    build_ocr_pipeline_summary,
    build_ocr_verification_event_details,
    build_ocr_worker_events,
)
from keeya_worker.runtime.jobs import build_job_summary, build_worker_events


def test_build_job_summary_uses_state_value() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_job_summary_uses_state_value
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    summary = build_job_summary("job-123", "ocr", JobState.RUNNING)

    assert summary == "job:job-123 type:ocr state:running"


def test_build_worker_events_requires_tool_or_pipeline_name() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_worker_events_requires_tool_or_pipeline_name
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    try:
        build_worker_events(
            company_ref="company-123",
            role="finance",
            channel=Channel.DESKTOP,
            job_id="job-123",
            business_ref_type="source_file",
            business_ref_id="file-123",
            started_task_state=JobState.RUNNING,
            started_verification_status=VerificationStatus.PENDING,
            verification_task_state=JobState.RUNNING,
            verification_status=VerificationStatus.PASS,
            completed_task_state=JobState.SUCCEEDED,
            completed_verification_status=VerificationStatus.PASS,
        )
    except ValueError as exc:
        assert str(exc) == "tool_name or pipeline_name is required"
    else:
        raise AssertionError("expected build_worker_events to reject empty tool metadata")


def test_build_ocr_worker_events_include_required_fields_in_fixed_order() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_ocr_worker_events_include_required_fields_in_fixed_order
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    verification_details = build_ocr_verification_event_details(
        verification_status=VerificationStatus.WARN,
        reason_codes=["LEGAL_ELEMENT_RISK"],
    )

    events = build_ocr_worker_events(
        company_ref="company-123",
        role="finance",
        channel=Channel.DESKTOP,
        job_id="job-123",
        business_ref_type="source_file",
        business_ref_id="file-123",
        tool_name="ocr.extract",
        started_task_state=JobState.RUNNING,
        started_verification_status=VerificationStatus.PENDING,
        verification_task_state=JobState.RUNNING,
        verification_details=verification_details,
        completed_task_state=JobState.SUCCEEDED,
        occurred_at="2026-04-13T12:10:00Z",
    )

    assert [event["event_type"] for event in events] == [
        "task.started",
        "verification.completed",
        "task.completed",
    ]
    assert events[0] == {
        "event_id": events[0]["event_id"],
        "event_type": "task.started",
        "occurred_at": "2026-04-13T12:10:00Z",
        "company_ref": "company-123",
        "role": "finance",
        "channel": "desktop",
        "module": "ocr",
        "job_id": "job-123",
        "business_ref_type": "source_file",
        "business_ref_id": "file-123",
        "tool_name": "ocr.extract",
        "pipeline_name": "ocr",
        "task_state": "running",
        "verification_status": "pending",
    }
    assert events[1]["verification_status"] == "WARN"
    assert events[1]["reason_codes"] == ["LEGAL_ELEMENT_RISK"]
    assert events[1]["required_action_type"] == "confirm_fields"
    assert events[2]["task_state"] == "succeeded"
    assert "reason_codes" not in events[0]
    assert "required_action_type" not in events[0]
    assert "failure_type" not in events[0]
    assert "reason_codes" not in events[2]
    assert "required_action_type" not in events[2]
    assert "failure_type" not in events[2]


def test_build_ocr_worker_events_include_pass_reason_codes() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_ocr_worker_events_include_pass_reason_codes
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    events = build_ocr_worker_events(
        company_ref="company-123",
        role="finance",
        channel=Channel.DESKTOP,
        job_id="job-123",
        business_ref_type="source_file",
        business_ref_id="file-123",
        started_task_state=JobState.RUNNING,
        started_verification_status=VerificationStatus.PENDING,
        verification_task_state=JobState.RUNNING,
        verification_details=build_ocr_verification_event_details(
            verification_status=VerificationStatus.PASS,
            reason_codes=["OCR_AUTO_CONFIRMED"],
        ),
        completed_task_state=JobState.SUCCEEDED,
        tool_name="ocr.extract",
        occurred_at="2026-04-13T12:10:05Z",
    )

    assert events[1]["verification_status"] == "PASS"
    assert events[1]["reason_codes"] == ["OCR_AUTO_CONFIRMED"]
    assert "required_action_type" not in events[1]
    assert "failure_type" not in events[1]


def test_build_ocr_worker_events_include_fail_upload_missing_file_fields() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_ocr_worker_events_include_fail_upload_missing_file_fields
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    events = build_ocr_worker_events(
        company_ref="company-123",
        role="finance",
        channel=Channel.DESKTOP,
        job_id="job-123",
        business_ref_type="source_file",
        business_ref_id="file-123",
        started_task_state=JobState.RUNNING,
        started_verification_status=VerificationStatus.PENDING,
        verification_task_state=JobState.RUNNING,
        verification_details=build_ocr_verification_event_details(
            verification_status=VerificationStatus.FAIL,
            reason_codes=["OCR_CORE_FIELD_PARTIAL_MISSING"],
            failure_type="core_field_missing",
        ),
        completed_task_state=JobState.SUCCEEDED,
        tool_name="ocr.extract",
        occurred_at="2026-04-13T12:10:10Z",
    )

    assert events[1]["verification_status"] == "FAIL"
    assert events[1]["reason_codes"] == ["OCR_CORE_FIELD_PARTIAL_MISSING"]
    assert events[1]["required_action_type"] == "upload_missing_file"
    assert events[1]["failure_type"] == "core_field_missing"


def test_build_ocr_verification_event_details_preserve_explicit_required_action_type() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_ocr_verification_event_details_preserve_explicit_required_action_type
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    details = build_ocr_verification_event_details(
        verification_status=VerificationStatus.WARN,
        reason_codes=["OCR_FILE_NEEDS_REUPLOAD"],
        required_action_type="upload_missing_file",
    )

    assert details["verification_status"] == VerificationStatus.WARN
    assert details["reason_codes"] == ["OCR_FILE_NEEDS_REUPLOAD"]
    assert details["required_action_type"] == "upload_missing_file"


def test_build_ocr_worker_verification_fields_match_api_telemetry_contract() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_ocr_worker_verification_fields_match_api_telemetry_contract
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    verification_details = build_ocr_verification_event_details(
        verification_status=VerificationStatus.FAIL,
        reason_codes=["missing_supplier_name", "invalid_amount_ttc"],
        failure_type="core_field_missing",
    )
    worker_events = build_ocr_worker_events(
        company_ref="company-123",
        role="finance",
        channel=Channel.DESKTOP,
        job_id="job-123",
        business_ref_type="source_file",
        business_ref_id="file-123",
        started_task_state=JobState.RUNNING,
        started_verification_status=VerificationStatus.PENDING,
        verification_task_state=JobState.REQUIRES_USER_ACTION,
        verification_details=verification_details,
        completed_task_state=JobState.REQUIRES_USER_ACTION,
        completed_verification_status=VerificationStatus.FAIL,
        tool_name="ocr.extract",
        occurred_at="2026-04-13T12:10:12Z",
    )
    api_events = build_ocr_telemetry_events(
        company_id="company-123",
        role="finance",
        channel="desktop",
        task_state="requires_user_action",
        verification_status="FAIL",
        tool_name="ocr.extract",
        job_id="job-123",
        business_ref_type="source_file",
        business_ref_id="file-123",
        occurred_at="2026-04-13T12:10:12Z",
        reason_codes=["missing_supplier_name", "invalid_amount_ttc"],
        required_action_type="upload_missing_file",
        failure_type="core_field_missing",
    )

    worker_verification_event = worker_events[1]
    api_verification_event = next(
        event for event in api_events if event["event_type"] == "verification.completed"
    )

    assert worker_verification_event["job_id"] == api_verification_event["job_id"]
    assert (
        worker_verification_event["business_ref_type"]
        == api_verification_event["business_ref_type"]
    )
    assert (
        worker_verification_event["business_ref_id"]
        == api_verification_event["business_ref_id"]
    )
    assert worker_verification_event["verification_status"] == api_verification_event[
        "verification_status"
    ]
    assert worker_verification_event["reason_codes"] == api_verification_event["reason_codes"]
    assert (
        worker_verification_event["required_action_type"]
        == api_verification_event["required_action_type"]
    )
    assert worker_verification_event["failure_type"] == api_verification_event["failure_type"]


def test_build_bank_statement_telemetry_events_use_statement_defaults() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_bank_statement_telemetry_events_use_statement_defaults
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    events = build_bank_statement_telemetry_events(
        company_id="company-123",
        role="finance",
        channel="desktop",
        task_state="succeeded",
        verification_status="PASS",
        tool_name="parse_bank_statement",
        job_id="job-statement-123",
        business_ref_type="source_file",
        business_ref_id="statement-file-123",
        occurred_at="2026-04-14T10:10:10Z",
        prompt_id="ocr.parse_bank_statement",
        prompt_version="2026-04-14.v1",
        prompt_path="backend/prompts/tasks/ingestion/parse_bank_statement.md",
        module_hint="ocr",
        prompt_status="completed",
        latency_ms=512,
        model_version="claude-opus-4.6",
        token_in=888,
        token_out=444,
        result_ref_id="statement-123",
    )

    assert [event["event_type"] for event in events] == [
        "task.created",
        "task.state_changed",
        "prompt.requested",
        "prompt.completed",
        "verification.completed",
        "business.result_persisted",
        "task.state_changed",
    ]
    assert all(event["job_id"] == "job-statement-123" for event in events)
    assert all("task_id" not in event for event in events)
    assert events[0]["job_type"] == "bank_statement_parse"
    assert events[0]["module"] == "ocr"

    verification_event = next(
        event for event in events if event["event_type"] == "verification.completed"
    )
    assert verification_event["verification_status"] == "PASS"
    assert verification_event["business_ref_id"] == "statement-file-123"

    persisted_event = next(
        event for event in events if event["event_type"] == "business.result_persisted"
    )
    assert persisted_event["result_ref_type"] == "bank_statement"
    assert persisted_event["result_ref_id"] == "statement-123"


def test_build_ocr_action_protection_event_marks_job_expired_without_task_id() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_ocr_action_protection_event_marks_job_expired_without_task_id
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    event = build_ocr_action_protection_event(
        company_id="company-123",
        role="finance",
        channel="desktop",
        job_id="job-123",
        business_ref_type="source_file",
        business_ref_id="file-123",
        occurred_at="2026-04-14T11:00:00Z",
        verification_status="WARN",
    )

    assert event == {
        "event_id": event["event_id"],
        "event_type": "task.state_changed",
        "occurred_at": "2026-04-14T11:00:00Z",
        "company_ref": "company-123",
        "role": "finance",
        "channel": "desktop",
        "module": "ocr",
        "job_id": "job-123",
        "business_ref_type": "source_file",
        "business_ref_id": "file-123",
        "task_state": "expired",
        "verification_status": "WARN",
        "reason_code": "action_protection:superseded_by_newer_version",
        "previous_task_state": "requires_user_action",
        "next_task_state": "expired",
    }
    assert "task_id" not in event


def test_build_ocr_verification_event_details_reject_invalid_payloads() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_ocr_verification_event_details_reject_invalid_payloads
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    invalid_calls: tuple[Callable[[], object], ...] = (
        lambda: build_ocr_verification_event_details(
            verification_status=VerificationStatus.PASS,
            failure_type="core_field_missing",
        ),
        lambda: build_ocr_verification_event_details(
            verification_status=VerificationStatus.WARN,
            reason_codes=[],
        ),
        lambda: build_ocr_verification_event_details(
            verification_status=VerificationStatus.FAIL,
            reason_codes=[],
        ),
    )

    for invalid_call in invalid_calls:
        try:
            invalid_call()
        except ValueError:
            continue
        raise AssertionError("expected invalid OCR verification payload to be rejected")


def test_build_ocr_pipeline_summary_includes_task_and_verification_status() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_ocr_pipeline_summary_includes_task_and_verification_status
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    summary = build_ocr_pipeline_summary(
        "job-123",
        task_state=JobState.RUNNING,
        verification_status=VerificationStatus.WARN,
    )

    assert (
        summary
        == "job:job-123 type:ocr state:pending task_state:running verification_status:WARN"
    )


def test_build_ocr_pipeline_summary_includes_required_action_type_when_present() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_ocr_pipeline_summary_includes_required_action_type_when_present
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    summary = build_ocr_pipeline_summary(
        "job-123",
        task_state=JobState.REQUIRES_USER_ACTION,
        verification_status=VerificationStatus.FAIL,
        required_action_type="upload_missing_file",
    )

    assert (
        summary == "job:job-123 type:ocr state:pending task_state:requires_user_action "
        "verification_status:FAIL required_action_type:upload_missing_file"
    )


def test_build_ocr_pipeline_summary_is_backwards_compatible() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_ocr_pipeline_summary_is_backwards_compatible
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    assert build_ocr_pipeline_summary("job-123") == "job:job-123 type:ocr state:pending"


def test_build_ingestion_worker_events_use_ingestion_pipeline_name() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_ingestion_worker_events_use_ingestion_pipeline_name
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    events = build_ingestion_worker_events(
        company_ref="company-123",
        role="finance",
        channel=Channel.DESKTOP,
        job_id="job-123",
        business_ref_type="source_file",
        business_ref_id="file-123",
        started_task_state=JobState.RUNNING,
        started_verification_status=VerificationStatus.PENDING,
        verification_task_state=JobState.RUNNING,
        verification_status=VerificationStatus.PASS,
        completed_task_state=JobState.SUCCEEDED,
        completed_verification_status=VerificationStatus.PASS,
        occurred_at="2026-04-13T12:10:15Z",
    )

    assert [event["pipeline_name"] for event in events] == [
        "ingestion",
        "ingestion",
        "ingestion",
    ]
    assert [event["module"] for event in events] == ["ocr", "ocr", "ocr"]
    for event in events:
        assert "reason_codes" not in event
        assert "required_action_type" not in event
        assert "failure_type" not in event
