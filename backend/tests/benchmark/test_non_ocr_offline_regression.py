from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Mapping
from decimal import Decimal
from pathlib import Path
from typing import cast

from keeya_api.application.approval_telemetry import build_approval_pipeline_telemetry_events
from keeya_api.application.classification_telemetry import (
    build_classification_pipeline_telemetry_events,
)
from keeya_api.application.reconciliation_telemetry import (
    build_reconciliation_pipeline_telemetry_events,
)
from keeya_api.infra.module_pipeline_telemetry import MODULE_PIPELINE_FORMAL_EVENT_TYPES

FIXTURE_ROOT = Path(__file__).resolve().parent / "fixtures"
MODULE_BUILDERS: dict[str, Callable[..., list[dict[str, object]]]] = {
    "classification": build_classification_pipeline_telemetry_events,
    "reconciliation": build_reconciliation_pipeline_telemetry_events,
    "approval": build_approval_pipeline_telemetry_events,
}
COST_TOLERANCE = Decimal("0.0000000001")
FORBIDDEN_KEYS = {
    "amount",
    "amount_ttc",
    "bank_account_id",
    "chat_text",
    "customer_name",
    "file_text",
    "raw_content",
    "supplier_name",
}


def test_non_ocr_offline_regression_fixtures_emit_expected_telemetry_baseline() -> None:
    """离线 fixture 固定非 OCR 模块 telemetry 基线，不外呼也不执行业务 skill。"""

    runs = [_run_fixture(fixture) for fixture in _fixture_paths()]

    assert len(runs) == 6
    assert Counter(run["module"] for run in runs) == {
        "approval": 2,
        "classification": 2,
        "reconciliation": 2,
    }
    assert Counter((run["module"], run["verification_status"]) for run in runs) == {
        ("approval", "FAIL"): 1,
        ("approval", "PASS"): 1,
        ("classification", "FAIL"): 1,
        ("classification", "PASS"): 1,
        ("reconciliation", "FAIL"): 1,
        ("reconciliation", "PASS"): 1,
    }
    assert all(run["passed"] for run in runs)
    assert all(run["mismatches"] == [] for run in runs)


def test_non_ocr_offline_regression_reports_deterministic_mismatch_failure() -> None:
    """回归 gate 失败时报告必须带 sample_id、失败类型、原因码和影响层级。"""

    fixture = _load_fixture(FIXTURE_ROOT / "classification" / "classification_pass.json")
    expected = cast(dict[str, object], fixture["expected_telemetry"])
    expected["cost_usd"] = "0.9999999999"

    run = _run_fixture_payload(fixture)

    assert run["passed"] is False
    assert run["sample_id"] == "non_ocr_classification_pass_v1"
    assert run["mismatches"] == [
        'cost_usd(expected="0.9999999999" actual="0.0075000000")'
    ]
    assert run["failure_output"] == {
        "sample_id": "non_ocr_classification_pass_v1",
        "failure_type": "telemetry_baseline_mismatch",
        "reason_code": "cost_usd_mismatch",
        "impacted_layer": "telemetry",
        "blocks_release": True,
    }


def _fixture_paths() -> list[Path]:
    return sorted(
        path
        for module in MODULE_BUILDERS
        for path in (FIXTURE_ROOT / module).glob("*.json")
    )


def _load_fixture(path: Path) -> dict[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


def _run_fixture(path: Path) -> dict[str, object]:
    return _run_fixture_payload(_load_fixture(path))


def _run_fixture_payload(fixture: Mapping[str, object]) -> dict[str, object]:
    module = str(fixture["module"])
    builder = MODULE_BUILDERS[module]
    input_payload = _mapping(fixture["input"])
    expected = _mapping(fixture["expected_telemetry"])
    events = builder(**input_payload)
    prompt_completed = events[3]
    verification = events[4]

    mismatches: list[str] = []
    _append_mismatch(
        mismatches,
        "event_types",
        list(MODULE_PIPELINE_FORMAL_EVENT_TYPES),
        [event["event_type"] for event in events],
    )
    _append_mismatch(mismatches, "module", module, prompt_completed["module"])
    _append_mismatch(
        mismatches,
        "latency_ms",
        expected["latency_ms"],
        prompt_completed["latency_ms"],
    )
    _append_cost_mismatch(mismatches, expected["cost_usd"], prompt_completed["cost_usd"])
    _append_mismatch(
        mismatches,
        "verification_status",
        expected["verification_status"],
        verification["verification_status"],
    )
    _append_mismatch(
        mismatches,
        "reason_codes",
        expected["reason_codes"],
        verification.get("reason_codes", []),
    )
    _append_forbidden_field_mismatches(mismatches, events)

    failure_output = _failure_output(fixture, mismatches)
    return {
        "sample_id": fixture["sample_id"],
        "module": module,
        "verification_status": verification["verification_status"],
        "passed": not mismatches,
        "mismatches": mismatches,
        "failure_output": failure_output,
    }


def _mapping(value: object) -> dict[str, object]:
    assert isinstance(value, Mapping)
    return {str(key): item for key, item in value.items()}


def _append_mismatch(
    mismatches: list[str],
    field_name: str,
    expected: object,
    actual: object,
) -> None:
    if expected == actual:
        return
    mismatches.append(
        f"{field_name}(expected={json.dumps(expected, ensure_ascii=True, sort_keys=True)} "
        f"actual={json.dumps(actual, ensure_ascii=True, sort_keys=True)})"
    )


def _append_cost_mismatch(
    mismatches: list[str],
    expected: object,
    actual: object,
) -> None:
    expected_decimal = Decimal(str(expected))
    actual_decimal = Decimal(str(actual))
    if abs(expected_decimal - actual_decimal) <= COST_TOLERANCE:
        return
    _append_mismatch(mismatches, "cost_usd", str(expected), str(actual))


def _append_forbidden_field_mismatches(
    mismatches: list[str],
    events: list[dict[str, object]],
) -> None:
    leaked = sorted(
        field_name
        for event in events
        for field_name in FORBIDDEN_KEYS.intersection(event)
    )
    if leaked:
        mismatches.append(f"forbidden_fields={','.join(leaked)}")


def _failure_output(
    fixture: Mapping[str, object],
    mismatches: list[str],
) -> dict[str, object] | None:
    if not mismatches:
        return None
    first_mismatch = mismatches[0]
    reason_code = first_mismatch.split("(", 1)[0] + "_mismatch"
    return {
        "sample_id": fixture["sample_id"],
        "failure_type": "telemetry_baseline_mismatch",
        "reason_code": reason_code,
        "impacted_layer": "telemetry",
        "blocks_release": True,
    }
