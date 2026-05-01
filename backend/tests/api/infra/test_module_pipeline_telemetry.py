from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import Any, cast

import pytest

from keeya_api.application.approval_telemetry import build_approval_pipeline_telemetry_events
from keeya_api.application.classification_telemetry import (
    build_classification_pipeline_telemetry_events,
)
from keeya_api.application.reconciliation_telemetry import (
    build_reconciliation_pipeline_telemetry_events,
)
from keeya_api.config import MODEL_TOKEN_COST_USD_PER_1M
from keeya_api.infra.module_pipeline_telemetry import (
    MODULE_PIPELINE_FORMAL_EVENT_TYPES,
    ModulePipelineTelemetryConfig,
    ModuleTelemetryCostManifestError,
    build_module_pipeline_telemetry_events,
    compute_cost_usd,
)
from keeya_api.infra.telemetry import build_ocr_telemetry_events

OCCURRED_AT = "2026-04-18T08:30:00Z"


def test_compute_cost_usd_uses_manifest_prices_and_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """成本价格只来自 manifest/config，未知模型或缺价格字段必须 fail closed。"""

    price = MODEL_TOKEN_COST_USD_PER_1M["claude-opus-4-6"]

    cost = compute_cost_usd("claude-opus-4-6", 1_000, 100)

    assert cost == (
        (Decimal(1_000) * price.input_usd + Decimal(100) * price.output_usd)
        / Decimal(1_000_000)
    ).quantize(Decimal("0.0000000001"))
    with pytest.raises(
        ModuleTelemetryCostManifestError,
        match=r"MODEL_TOKEN_COST_USD_PER_1M\[future-model-x\]\.input_usd/output_usd",
    ):
        compute_cost_usd("future-model-x", 100, 50)

    class BrokenModelPrice:
        input_usd = Decimal("1.00")

    monkeypatch.setitem(
        cast(dict[str, Any], MODEL_TOKEN_COST_USD_PER_1M),
        "broken-model",
        BrokenModelPrice(),
    )

    with pytest.raises(
        ModuleTelemetryCostManifestError,
        match=r"MODEL_TOKEN_COST_USD_PER_1M\[broken-model\]\.input_usd/output_usd",
    ):
        compute_cost_usd("broken-model", 100, 50)


def test_module_pipeline_builder_emits_unified_schema_and_cost_usd() -> None:
    """共用 builder 固定所有模块共享的 cost/latency/verification 字段。"""

    events = build_module_pipeline_telemetry_events(
        config=ModulePipelineTelemetryConfig(
            module="classification",
            job_type="classification",
            result_ref_type="classification_batch",
        ),
        company_id="company_demo",
        role="finance",
        channel="desktop",
        task_state="succeeded",
        verification_status="PASS",
        tool_name="classify_transactions",
        job_id="job_classification_pass",
        business_ref_type="classification_batch",
        business_ref_id="classification_batch_pass",
        occurred_at=OCCURRED_AT,
        prompt_id="classification.classify_transactions",
        prompt_version="2026-04-18.v1",
        prompt_path="backend/prompts/tasks/reconciliation/classify_transactions.md",
        module_hint="classification",
        prompt_status="completed",
        reason_codes=[],
        latency_ms=-25,
        model_version="claude-opus-4-6",
        token_in=1_000,
        token_out=100,
        result_ref_id="classification_result_pass",
    )

    assert [event["event_type"] for event in events] == list(
        MODULE_PIPELINE_FORMAL_EVENT_TYPES
    )
    assert {event["module"] for event in events} == {"classification"}
    assert all(event["job_id"] == "job_classification_pass" for event in events)
    assert all("task_id" not in event for event in events)
    created = events[0]
    prompt_completed = events[3]
    verification = events[4]
    result_persisted = events[5]

    assert created["job_type"] == "classification"
    assert prompt_completed["latency_ms"] == 0
    assert prompt_completed["model_version"] == "claude-opus-4-6"
    assert prompt_completed["token_in"] == 1_000
    assert prompt_completed["token_out"] == 100
    assert prompt_completed["cost_usd"] == "0.0075000000"
    assert verification["verification_status"] == "PASS"
    assert verification["reason_codes"] == []
    assert result_persisted["result_ref_type"] == "classification_batch"
    assert result_persisted["result_ref_id"] == "classification_result_pass"


@pytest.mark.parametrize(
    ("builder", "module", "job_type", "result_ref_type", "tool_name", "prompt_id"),
    [
        (
            build_classification_pipeline_telemetry_events,
            "classification",
            "classification",
            "classification_batch",
            "classify_transactions",
            "classification.classify_transactions",
        ),
        (
            build_reconciliation_pipeline_telemetry_events,
            "reconciliation",
            "reconciliation",
            "reconciliation_match",
            "match_invoice",
            "reconciliation.match_invoice",
        ),
        (
            build_approval_pipeline_telemetry_events,
            "approval",
            "approval",
            "approval_ticket",
            "approval_precheck_checker",
            "approval.precheck",
        ),
    ],
)
def test_application_wrappers_bind_module_identity_without_computing_outcome(
    builder: Callable[..., list[dict[str, object]]],
    module: str,
    job_type: str,
    result_ref_type: str,
    tool_name: str,
    prompt_id: str,
) -> None:
    """模块 wrapper 只封装 telemetry 口径，verification outcome 完全透传。"""

    events = builder(
        company_id="company_demo",
        role="finance",
        channel="desktop",
        task_state="failed",
        verification_status="FAIL",
        tool_name=tool_name,
        job_id=f"job_{module}_fail",
        business_ref_type=result_ref_type,
        business_ref_id=f"{result_ref_type}_fail",
        occurred_at=OCCURRED_AT,
        prompt_id=prompt_id,
        prompt_version="2026-04-18.v1",
        prompt_path=f"backend/prompts/tasks/{module}/fixture.md",
        prompt_status="completed",
        reason_codes=[f"{module}.fixture_fail"],
        reason_code=f"{module}.fixture_fail",
        latency_ms=450,
        model_version="claude-opus-4-6",
        token_in=200,
        token_out=20,
        result_ref_id=f"{result_ref_type}_result_fail",
    )

    assert events[0]["job_type"] == job_type
    assert {event["module"] for event in events} == {module}
    assert events[3]["cost_usd"] == "0.0015000000"
    assert events[4]["verification_status"] == "FAIL"
    assert events[4]["reason_codes"] == [f"{module}.fixture_fail"]
    assert events[4]["reason_code"] == f"{module}.fixture_fail"
    assert events[5]["result_ref_type"] == result_ref_type


def test_ocr_telemetry_wrapper_keeps_existing_event_order_and_cost_fields() -> None:
    """OCR wrapper 继续产出原有正式事件序列，只把共用逻辑委托出去。"""

    events = build_ocr_telemetry_events(
        company_id="company_demo",
        role="finance",
        channel="desktop",
        task_state="succeeded",
        verification_status="PASS",
        tool_name="parse_invoice_document",
        job_id="job_ocr_pass",
        business_ref_type="source_file",
        business_ref_id="source_file_ocr_pass",
        occurred_at=OCCURRED_AT,
        prompt_id="ocr.parse_invoice_document",
        prompt_version="2026-04-14.v2",
        prompt_path="backend/prompts/tasks/ingestion/parse_invoice_document.md",
        module_hint="ocr",
        prompt_status="completed",
        latency_ms=420,
        model_version="claude-opus-4-6",
        token_in=1_000,
        token_out=100,
        result_ref_id="invoice_ocr_pass",
    )

    assert [event["event_type"] for event in events] == list(
        MODULE_PIPELINE_FORMAL_EVENT_TYPES
    )
    assert {event["module"] for event in events} == {"ocr"}
    assert events[3]["cost_usd"] == "0.0075000000"
    assert events[4]["verification_status"] == "PASS"
