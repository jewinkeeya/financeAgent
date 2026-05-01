from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TypedDict, cast

from keeya_api.infra.telemetry import (
    build_bank_statement_telemetry_events,
    build_ocr_telemetry_events,
)
from keeya_api.tool_runtime.dispatcher import dispatch_tool_call
from keeya_domain.jobs import JobState
from keeya_domain.shared import Channel, VerificationStatus
from keeya_skills.context import SkillContext
from keeya_skills.result import SkillResult
from keeya_worker.pipelines.ocr import (
    OcrFailureType,
    OcrRequiredActionType,
    build_ocr_verification_event_details,
    build_ocr_worker_events,
)
from keeya_worker.runtime.jobs import WorkerEvent

OCR_OFFLINE_REGRESSION_SUITE = "ocr_subdomain_offline_regression"
_INVOICE_CHAIN = "invoice"
_STATEMENT_CHAIN = "statement"
_CHAIN_CORE_FIELDS: dict[str, tuple[str, ...]] = {
    _INVOICE_CHAIN: ("supplier_name", "invoice_date", "amount_ttc"),
    _STATEMENT_CHAIN: (
        "statement_period_start",
        "statement_period_end",
        "transaction_count",
        "closing_balance",
    ),
}
_INVOICE_PROMPT_REF = "backend/prompts/tasks/ingestion/parse_invoice_document.md"
_STATEMENT_PROMPT_REF = "backend/prompts/tasks/ingestion/parse_bank_statement.md"


class OcrOfflineRegressionSample(TypedDict):
    chain: str
    sample_id: str
    owner: str
    trigger_tags: list[str]
    sample_type: str
    verification_status: str
    required_action_type: str | None
    failure_type: str | None
    reason_codes: list[str]
    prompt_ref: str
    passed: bool
    mismatches: list[str]


class OcrOfflineRegressionReport(TypedDict):
    suite: str
    total_samples: int
    passed_samples: int
    failed_samples: int
    batch_ocr_cr: float
    single_ocr_cr: float
    blocks_release: bool
    release_blocking_reasons: list[str]
    chain_counts: dict[str, int]
    verification_status_counts: dict[str, int]
    sample_type_counts: dict[str, int]
    failing_sample_ids: list[str]
    samples: list[OcrOfflineRegressionSample]


class OcrOfflineRegressionRun(TypedDict):
    fixture: dict[str, object]
    checker: dict[str, object]
    normalized_values: dict[str, object]
    worker_events: list[WorkerEvent]
    api_events: list[dict[str, object]]
    api_verification_event: dict[str, object]
    worker_verification_event: WorkerEvent
    report_sample: OcrOfflineRegressionSample


class OcrOfflineRegressionSuiteResult(TypedDict):
    report: OcrOfflineRegressionReport
    samples: list[OcrOfflineRegressionSample]
    runs: list[OcrOfflineRegressionRun]


class OcrOfflineRegressionRunnerResult(TypedDict):
    exit_code: int
    fixture_dir: str
    output_dir: str
    summary_path: str
    text_report_path: str
    report: OcrOfflineRegressionReport
    samples: list[OcrOfflineRegressionSample]
    runs: list[OcrOfflineRegressionRun]


OcrBenchmarkDispatch = Callable[[str, SkillContext, Mapping[str, object]], SkillResult]


def build_ocr_benchmark_context() -> SkillContext:
    return SkillContext(
        company_id="benchmark-company",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )


def run_ocr_offline_regression_sample(
    sample: Mapping[str, object],
    *,
    dispatch: OcrBenchmarkDispatch = dispatch_tool_call,
    context: SkillContext | None = None,
) -> OcrOfflineRegressionRun:
    fixture = _normalize_fixture(sample)
    chain = _fixture_chain(fixture)
    input_payload = _mapping_value(fixture, "input_payload")
    benchmark_context = context or build_ocr_benchmark_context()
    result = _dispatch_for_fixture(
        fixture=fixture,
        chain=chain,
        dispatch=dispatch,
        context=benchmark_context,
        input_payload=input_payload,
    )

    checker = _checker_with_offline_action_matrix(
        chain=chain,
        payload=result.payload,
        checker=_mapping_value(result.payload, "checker"),
    )
    normalized_values = (
        _extract_statement_normalized_values(result.payload)
        if chain == _STATEMENT_CHAIN
        else _mapping_value(result.payload, "normalized_values")
    )
    checker_reason_codes = _string_list(checker.get("reason_codes"))
    checker_required_action_type = _string_or_none(checker.get("required_action_type"))
    checker_failure_type = _string_or_none(checker.get("failure_type"))
    verification_status = VerificationStatus(str(checker["verification_status"]))
    task_state = _task_state_for_checker(checker_required_action_type)
    occurred_at = "2026-04-13T12:00:05Z"
    verification_details = build_ocr_verification_event_details(
        verification_status=verification_status,
        reason_codes=checker_reason_codes,
        required_action_type=cast(OcrRequiredActionType | None, checker_required_action_type),
        failure_type=cast(OcrFailureType | None, checker_failure_type),
    )
    worker_events = build_ocr_worker_events(
        company_ref="benchmark-company",
        role="finance",
        channel=Channel.DESKTOP,
        job_id=f"job-{fixture['sample_id']}",
        business_ref_type="source_file",
        business_ref_id=str(input_payload["source_file_id"]),
        started_task_state=JobState.RUNNING,
        started_verification_status=VerificationStatus.PENDING,
        verification_task_state=task_state,
        verification_details=verification_details,
        completed_task_state=task_state,
        completed_verification_status=verification_status,
        tool_name=_tool_name_for_chain(chain),
        occurred_at=occurred_at,
    )
    if chain == _STATEMENT_CHAIN and checker_required_action_type is None:
        worker_events[1].pop("required_action_type", None)
    api_events = _build_api_events_for_fixture(
        fixture=fixture,
        chain=chain,
        input_payload=input_payload,
        task_state=task_state,
        verification_status=verification_status,
        checker_reason_codes=checker_reason_codes,
        checker_required_action_type=checker_required_action_type,
        checker_failure_type=checker_failure_type,
    )

    api_verification_event = next(
        event for event in api_events if event["event_type"] == "verification.completed"
    )
    worker_verification_event = next(
        event for event in worker_events if event["event_type"] == "verification.completed"
    )
    report_sample = _build_report_sample(
        fixture=fixture,
        checker=checker,
        normalized_values=normalized_values,
        failure_type=checker_failure_type,
        reason_codes=checker_reason_codes,
    )
    return {
        "fixture": fixture,
        "checker": checker,
        "normalized_values": normalized_values,
        "worker_events": worker_events,
        "api_events": api_events,
        "api_verification_event": api_verification_event,
        "worker_verification_event": worker_verification_event,
        "report_sample": report_sample,
    }


def run_ocr_offline_regression_suite(
    samples: Sequence[Mapping[str, object]],
    *,
    dispatch: OcrBenchmarkDispatch = dispatch_tool_call,
    context: SkillContext | None = None,
) -> OcrOfflineRegressionSuiteResult:
    runs = [
        run_ocr_offline_regression_sample(
            sample,
            dispatch=dispatch,
            context=context,
        )
        for sample in samples
    ]
    report_samples = [run["report_sample"] for run in runs]
    return {
        "report": build_ocr_offline_regression_report(report_samples),
        "samples": report_samples,
        "runs": runs,
    }


def load_ocr_offline_regression_fixtures(fixture_dir: Path) -> list[dict[str, object]]:
    paths = sorted(fixture_dir.glob("*.json"))
    if not paths:
        raise ValueError(f"No OCR benchmark fixtures found in {fixture_dir}")
    return [_load_ocr_offline_regression_fixture(path) for path in paths]


def run_ocr_offline_regression_fixture_dir(
    fixture_dir: Path,
    *,
    output_dir: Path,
    dispatch: OcrBenchmarkDispatch = dispatch_tool_call,
    context: SkillContext | None = None,
) -> OcrOfflineRegressionRunnerResult:
    resolved_fixture_dir = fixture_dir.resolve()
    resolved_output_dir = output_dir.resolve()
    fixtures = load_ocr_offline_regression_fixtures(resolved_fixture_dir)
    suite_result = run_ocr_offline_regression_suite(
        fixtures,
        dispatch=dispatch,
        context=context,
    )
    resolved_output_dir.mkdir(parents=True, exist_ok=True)
    summary_path = resolved_output_dir / "ocr_offline_regression_summary.json"
    text_report_path = resolved_output_dir / "ocr_offline_regression_report.txt"
    summary_path.write_text(
        json.dumps(suite_result["report"], ensure_ascii=True, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    text_report_path.write_text(
        render_ocr_offline_regression_report(suite_result["report"]) + "\n",
        encoding="utf-8",
    )
    return {
        "exit_code": 1 if suite_result["report"]["failed_samples"] > 0 else 0,
        "fixture_dir": str(resolved_fixture_dir),
        "output_dir": str(resolved_output_dir),
        "summary_path": str(summary_path),
        "text_report_path": str(text_report_path),
        "report": suite_result["report"],
        "samples": suite_result["samples"],
        "runs": suite_result["runs"],
    }


def build_ocr_offline_regression_report(
    samples: Sequence[Mapping[str, object]],
) -> OcrOfflineRegressionReport:
    normalized_samples = [_normalize_sample(sample) for sample in samples]
    chain_counts = Counter(sample["chain"] for sample in normalized_samples)
    verification_status_counts = Counter(
        sample["verification_status"] for sample in normalized_samples
    )
    sample_type_counts = Counter(sample["sample_type"] for sample in normalized_samples)
    failing_sample_ids = [
        sample["sample_id"] for sample in normalized_samples if not sample["passed"]
    ]
    total_samples = len(normalized_samples)
    passed_samples = total_samples - len(failing_sample_ids)
    completion_rate = _completion_rate(passed_samples=passed_samples, total_samples=total_samples)

    return {
        "suite": OCR_OFFLINE_REGRESSION_SUITE,
        "total_samples": total_samples,
        "passed_samples": passed_samples,
        "failed_samples": len(failing_sample_ids),
        # 批量 OCR 发布门禁只需要从稳定 golden summary 推导成功率和失败样本。
        # 这里不读取在线 telemetry，避免“没有观测数据”掩盖 benchmark 真实失败。
        "batch_ocr_cr": completion_rate,
        "single_ocr_cr": completion_rate,
        "blocks_release": bool(failing_sample_ids),
        "release_blocking_reasons": failing_sample_ids,
        "chain_counts": dict(sorted(chain_counts.items())),
        "verification_status_counts": dict(sorted(verification_status_counts.items())),
        "sample_type_counts": dict(sorted(sample_type_counts.items())),
        "failing_sample_ids": failing_sample_ids,
        "samples": normalized_samples,
    }


def render_ocr_offline_regression_report(report: Mapping[str, object]) -> str:
    normalized_report = _normalize_report(report)
    lines = [
        (
            f"suite={normalized_report['suite']} "
            f"total_samples={normalized_report['total_samples']} "
            f"passed={normalized_report['passed_samples']} "
            f"failed={normalized_report['failed_samples']}"
        ),
        "failing_sample_ids="
        + (
            ",".join(normalized_report["failing_sample_ids"])
            if normalized_report["failing_sample_ids"]
            else "-"
        ),
        "chain_counts=" + _render_bucket_counts(normalized_report["chain_counts"]),
        "verification_status_counts="
        + _render_bucket_counts(normalized_report["verification_status_counts"]),
        "sample_type_counts=" + _render_bucket_counts(normalized_report["sample_type_counts"]),
    ]
    lines.extend(_render_sample_line(sample) for sample in normalized_report["samples"])
    return "\n".join(lines)


def _normalize_fixture(sample: Mapping[str, object]) -> dict[str, object]:
    return {str(key): value for key, value in sample.items()}


def _load_ocr_offline_regression_fixture(path: Path) -> dict[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, Mapping):
        raise ValueError(f"OCR benchmark fixture must be a JSON object: {path}")
    return _normalize_fixture(payload)


def _fixture_chain(fixture: Mapping[str, object]) -> str:
    chain = _string_or_none(fixture.get("chain"))
    if chain not in _CHAIN_CORE_FIELDS:
        raise ValueError(f"Unsupported OCR benchmark chain: {chain}")
    assert chain is not None
    return chain


def _mapping_value(value: Mapping[str, object], key: str) -> dict[str, object]:
    nested_value = value.get(key)
    if not isinstance(nested_value, Mapping):
        raise ValueError(f"OCR benchmark payload must include mapping field: {key}")
    return {str(nested_key): nested_item for nested_key, nested_item in nested_value.items()}


def _string_or_none(value: object) -> str | None:
    if value is None:
        return None
    normalized_value = str(value)
    return normalized_value or None


def _string_list(value: object) -> list[str]:
    if not isinstance(value, Sequence) or isinstance(value, str):
        return []
    return [str(item) for item in value]


def _mapping_sequence(value: object) -> list[dict[str, object]]:
    if not isinstance(value, Sequence) or isinstance(value, str):
        return []
    return [
        {str(key): item_value for key, item_value in item.items()}
        for item in value
        if isinstance(item, Mapping)
    ]


def _checker_with_offline_action_matrix(
    *,
    chain: str,
    payload: Mapping[str, object],
    checker: Mapping[str, object],
) -> dict[str, object]:
    normalized_checker = {str(key): value for key, value in checker.items()}
    if chain != _STATEMENT_CHAIN:
        return normalized_checker

    duplicate_candidates = _mapping_sequence(
        normalized_checker.get("duplicate_candidates") or payload.get("duplicate_candidates")
    )
    if normalized_checker.get("required_action_type") is not None or not duplicate_candidates:
        return normalized_checker

    # 银行流水重复导入的真实动作来源在 store/worker 的 action matrix，
    # 而不是 statement skill 本体。离线 benchmark 没有数据库预检上下文，
    # 因此用 fixture 中可复现的 duplicate_candidates 信号映射到同一人工动作，
    # 只补齐动作分流，不改写已有 checker reason/failure 语义。
    normalized_checker["required_action_type"] = "resolve_duplicate"
    if str(normalized_checker.get("verification_status")) == VerificationStatus.PASS.value:
        normalized_checker["verification_status"] = VerificationStatus.WARN.value
    if not _string_list(normalized_checker.get("reason_codes")):
        normalized_checker["reason_codes"] = ["DUPLICATE_DETECTED"]
    if _string_or_none(normalized_checker.get("failure_type")) is None:
        normalized_checker["failure_type"] = "review_required"
    normalized_checker["duplicate_candidates"] = duplicate_candidates
    return normalized_checker


def _task_state_for_checker(required_action_type: str | None) -> JobState:
    if required_action_type is not None:
        return JobState.REQUIRES_USER_ACTION
    return JobState.SUCCEEDED


def _build_report_sample(
    *,
    fixture: Mapping[str, object],
    checker: Mapping[str, object],
    normalized_values: Mapping[str, object],
    failure_type: str | None,
    reason_codes: list[str],
) -> OcrOfflineRegressionSample:
    chain = _fixture_chain(fixture)
    expected_core_fields = _mapping_value(fixture, "expected_core_fields")
    mismatches: list[str] = []

    _append_mismatch(
        mismatches,
        "verification_status",
        fixture.get("expected_verification_status"),
        checker.get("verification_status"),
    )
    _append_mismatch(
        mismatches,
        "required_action_type",
        fixture.get("expected_required_action_type"),
        checker.get("required_action_type"),
    )
    _append_mismatch(
        mismatches,
        "failure_type",
        _string_or_none(fixture.get("failure_type")),
        failure_type,
    )
    _append_mismatch(
        mismatches,
        "reason_codes",
        _string_list(fixture.get("expected_reason_codes")),
        reason_codes,
    )
    for core_field_name in _CHAIN_CORE_FIELDS[chain]:
        _append_mismatch(
            mismatches,
            f"normalized_values.{core_field_name}",
            expected_core_fields.get(core_field_name),
            normalized_values.get(core_field_name),
        )

    return {
        "chain": chain,
        "sample_id": str(fixture["sample_id"]),
        "owner": str(fixture["owner"]),
        "trigger_tags": _string_list(fixture.get("trigger_tags")),
        "sample_type": str(fixture["sample_type"]),
        "verification_status": str(checker["verification_status"]),
        "required_action_type": _string_or_none(checker.get("required_action_type")),
        "failure_type": failure_type,
        "reason_codes": reason_codes,
        "prompt_ref": _prompt_ref_for_sample(fixture),
        "passed": not mismatches,
        "mismatches": mismatches,
    }


def _normalize_sample(sample: Mapping[str, object]) -> OcrOfflineRegressionSample:
    trigger_tags_value = sample.get("trigger_tags", ())
    trigger_tags = (
        [str(tag) for tag in trigger_tags_value]
        if isinstance(trigger_tags_value, Sequence) and not isinstance(trigger_tags_value, str)
        else []
    )
    reason_codes_value = sample.get("reason_codes", ())
    reason_codes = (
        [str(code) for code in reason_codes_value]
        if isinstance(reason_codes_value, Sequence) and not isinstance(reason_codes_value, str)
        else []
    )
    mismatches_value = sample.get("mismatches", ())
    mismatches = (
        [str(mismatch) for mismatch in mismatches_value]
        if isinstance(mismatches_value, Sequence) and not isinstance(mismatches_value, str)
        else []
    )
    required_action_value = sample.get("required_action_type")
    failure_type_value = sample.get("failure_type")
    return {
        "chain": str(sample["chain"]),
        "sample_id": str(sample["sample_id"]),
        "owner": str(sample.get("owner", "")),
        "trigger_tags": trigger_tags,
        "sample_type": str(sample["sample_type"]),
        "verification_status": str(sample["verification_status"]),
        "required_action_type": (
            str(required_action_value) if required_action_value is not None else None
        ),
        "failure_type": str(failure_type_value) if failure_type_value is not None else None,
        "reason_codes": reason_codes,
        "prompt_ref": _prompt_ref_for_sample(sample),
        "passed": bool(sample["passed"]),
        "mismatches": mismatches,
    }


def _normalize_report(report: Mapping[str, object]) -> OcrOfflineRegressionReport:
    samples_value = report.get("samples", ())
    samples = (
        [_normalize_sample(sample) for sample in samples_value if isinstance(sample, Mapping)]
        if isinstance(samples_value, Sequence) and not isinstance(samples_value, str)
        else []
    )
    chain_counts = _normalize_counts(report.get("chain_counts"))
    verification_status_counts = _normalize_counts(report.get("verification_status_counts"))
    sample_type_counts = _normalize_counts(report.get("sample_type_counts"))
    failing_sample_ids_value = report.get("failing_sample_ids", ())
    failing_sample_ids = (
        [str(sample_id) for sample_id in failing_sample_ids_value]
        if isinstance(failing_sample_ids_value, Sequence)
        and not isinstance(failing_sample_ids_value, str)
        else []
    )
    default_completion_rate = _completion_rate(
        passed_samples=len(samples) - len(failing_sample_ids),
        total_samples=len(samples),
    )
    release_blocking_reasons_value = report.get("release_blocking_reasons", failing_sample_ids)
    release_blocking_reasons = (
        [str(reason) for reason in release_blocking_reasons_value]
        if isinstance(release_blocking_reasons_value, Sequence)
        and not isinstance(release_blocking_reasons_value, str)
        else failing_sample_ids
    )
    return {
        "suite": str(report.get("suite", OCR_OFFLINE_REGRESSION_SUITE)),
        "total_samples": _coerce_int(report.get("total_samples"), len(samples)),
        "passed_samples": _coerce_int(
            report.get("passed_samples"),
            len(samples) - len(failing_sample_ids),
        ),
        "failed_samples": _coerce_int(report.get("failed_samples"), len(failing_sample_ids)),
        "batch_ocr_cr": _coerce_float(report.get("batch_ocr_cr"), default_completion_rate),
        "single_ocr_cr": _coerce_float(report.get("single_ocr_cr"), default_completion_rate),
        "blocks_release": bool(report.get("blocks_release", bool(failing_sample_ids))),
        "release_blocking_reasons": release_blocking_reasons,
        "chain_counts": chain_counts,
        "verification_status_counts": verification_status_counts,
        "sample_type_counts": sample_type_counts,
        "failing_sample_ids": failing_sample_ids,
        "samples": samples,
    }


def _normalize_counts(value: object) -> dict[str, int]:
    if not isinstance(value, Mapping):
        return {}
    return {str(key): int(count) for key, count in sorted(value.items())}


def _coerce_int(value: object, default: int) -> int:
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        return int(value)
    return default


def _coerce_float(value: object, default: float) -> float:
    if isinstance(value, int | float | str):
        return float(value)
    return default


def _completion_rate(*, passed_samples: int, total_samples: int) -> float:
    if total_samples <= 0:
        return 0.0
    return passed_samples / total_samples


def _render_bucket_counts(counts: Mapping[str, int]) -> str:
    return ",".join(f"{key}:{counts[key]}" for key in sorted(counts))


def _render_sample_line(sample: OcrOfflineRegressionSample) -> str:
    return (
        f"chain={sample['chain']} "
        f"sample_id={sample['sample_id']} "
        f"owner={sample['owner']} "
        f"trigger_tags={_render_string_values(sample['trigger_tags'])} "
        f"sample_type={sample['sample_type']} "
        f"status={sample['verification_status']} "
        f"passed={sample['passed']} "
        f"required_action_type={sample['required_action_type'] or '-'} "
        f"failure_type={sample['failure_type'] or '-'} "
        f"prompt_ref={sample['prompt_ref']} "
        f"reason_codes={_render_string_values(sample['reason_codes'])} "
        f"mismatches={_render_string_values(sample['mismatches'])}"
    )


def _prompt_ref_for_sample(sample: Mapping[str, object]) -> str:
    explicit_prompt_ref = _string_or_none(sample.get("prompt_ref"))
    if explicit_prompt_ref is not None:
        return explicit_prompt_ref
    chain = _string_or_none(sample.get("chain"))
    # 中文注释：离线 benchmark summary 是 release gate 的真相源。
    # fixture 若未显式写 prompt_ref，则按链路补稳定默认值，确保失败样本能回溯到
    # 对应 prompt 合同，而不是只留下不可定位的 reason_code。
    if chain == _STATEMENT_CHAIN:
        return _STATEMENT_PROMPT_REF
    return _INVOICE_PROMPT_REF


def _append_mismatch(
    mismatches: list[str],
    field_name: str,
    expected: object,
    actual: object,
) -> None:
    if expected == actual:
        return
    mismatches.append(
        f"{field_name}(expected={_render_mismatch_value(expected)} "
        f"actual={_render_mismatch_value(actual)})"
    )


def _render_mismatch_value(value: object) -> str:
    return json.dumps(value, ensure_ascii=True, sort_keys=True)


def _render_string_values(values: Sequence[str]) -> str:
    if not values:
        return "-"
    return "|".join(values)


def _dispatch_for_fixture(
    *,
    fixture: Mapping[str, object],
    chain: str,
    dispatch: OcrBenchmarkDispatch,
    context: SkillContext,
    input_payload: Mapping[str, object],
) -> SkillResult:
    tool_name = _tool_name_for_chain(chain)
    return dispatch(tool_name, context, input_payload)


def _tool_name_for_chain(chain: str) -> str:
    if chain == _STATEMENT_CHAIN:
        return "parse_bank_statement"
    return "parse_invoice_document"


def _build_api_events_for_fixture(
    *,
    fixture: Mapping[str, object],
    chain: str,
    input_payload: Mapping[str, object],
    task_state: JobState,
    verification_status: VerificationStatus,
    checker_reason_codes: list[str],
    checker_required_action_type: str | None,
    checker_failure_type: str | None,
) -> list[dict[str, object]]:
    common_kwargs = {
        "company_id": "benchmark-company",
        "role": "finance",
        "channel": "desktop",
        "task_state": task_state.value,
        "verification_status": verification_status.value,
        "tool_name": _tool_name_for_chain(chain),
        "job_id": f"job-{fixture['sample_id']}",
        "business_ref_type": "source_file",
        "business_ref_id": str(input_payload["source_file_id"]),
        "occurred_at": "2026-04-13T12:00:00Z",
        "prompt_id": _prompt_id_for_chain(chain),
        "prompt_version": _prompt_version_for_chain(chain),
        "prompt_path": _prompt_path_for_chain(chain),
        "module_hint": "ocr",
        "prompt_status": "completed",
        "reason_codes": checker_reason_codes,
        "reason_code": checker_reason_codes[0] if checker_reason_codes else None,
        "required_action_type": checker_required_action_type,
        "failure_type": checker_failure_type,
        "latency_ms": 420,
        "model_version": "claude-opus-4.6",
        "token_in": 321,
        "token_out": 123,
        "result_ref_id": _result_ref_id_for_chain(chain, fixture),
        "confirmation_status": _string_or_none(fixture.get("expected_outcome")),
    }
    if chain == _STATEMENT_CHAIN:
        return build_bank_statement_telemetry_events(
            company_id=str(common_kwargs["company_id"]),
            role=str(common_kwargs["role"]),
            channel=str(common_kwargs["channel"]),
            task_state=str(common_kwargs["task_state"]),
            verification_status=str(common_kwargs["verification_status"]),
            tool_name=str(common_kwargs["tool_name"]),
            job_id=str(common_kwargs["job_id"]),
            business_ref_type=str(common_kwargs["business_ref_type"]),
            business_ref_id=str(common_kwargs["business_ref_id"]),
            occurred_at=str(common_kwargs["occurred_at"]),
            prompt_id=cast(str, common_kwargs["prompt_id"]),
            prompt_version=cast(str, common_kwargs["prompt_version"]),
            prompt_path=cast(str, common_kwargs["prompt_path"]),
            module_hint=cast(str, common_kwargs["module_hint"]),
            prompt_status=cast(str, common_kwargs["prompt_status"]),
            reason_codes=cast(list[str], common_kwargs["reason_codes"]),
            reason_code=cast(str | None, common_kwargs["reason_code"]),
            required_action_type=cast(str | None, common_kwargs["required_action_type"]),
            failure_type=cast(str | None, common_kwargs["failure_type"]),
            latency_ms=cast(int, common_kwargs["latency_ms"]),
            model_version=cast(str, common_kwargs["model_version"]),
            token_in=cast(int, common_kwargs["token_in"]),
            token_out=cast(int, common_kwargs["token_out"]),
            result_ref_id=cast(str, common_kwargs["result_ref_id"]),
            confirmation_status=cast(str | None, common_kwargs["confirmation_status"]),
        )
    return build_ocr_telemetry_events(
        company_id=str(common_kwargs["company_id"]),
        role=str(common_kwargs["role"]),
        channel=str(common_kwargs["channel"]),
        task_state=str(common_kwargs["task_state"]),
        verification_status=str(common_kwargs["verification_status"]),
        tool_name=str(common_kwargs["tool_name"]),
        job_id=str(common_kwargs["job_id"]),
        business_ref_type=str(common_kwargs["business_ref_type"]),
        business_ref_id=str(common_kwargs["business_ref_id"]),
        occurred_at=str(common_kwargs["occurred_at"]),
        prompt_id=cast(str, common_kwargs["prompt_id"]),
        prompt_version=cast(str, common_kwargs["prompt_version"]),
        prompt_path=cast(str, common_kwargs["prompt_path"]),
        module_hint=cast(str, common_kwargs["module_hint"]),
        prompt_status=cast(str, common_kwargs["prompt_status"]),
        reason_codes=cast(list[str], common_kwargs["reason_codes"]),
        reason_code=cast(str | None, common_kwargs["reason_code"]),
        required_action_type=cast(str | None, common_kwargs["required_action_type"]),
        failure_type=cast(str | None, common_kwargs["failure_type"]),
        latency_ms=cast(int, common_kwargs["latency_ms"]),
        model_version=cast(str, common_kwargs["model_version"]),
        token_in=cast(int, common_kwargs["token_in"]),
        token_out=cast(int, common_kwargs["token_out"]),
        result_ref_id=cast(str, common_kwargs["result_ref_id"]),
        confirmation_status=cast(str | None, common_kwargs["confirmation_status"]),
    )


def _prompt_id_for_chain(chain: str) -> str:
    if chain == _STATEMENT_CHAIN:
        return "ocr.parse_bank_statement"
    return "ocr.parse_invoice_document"


def _prompt_version_for_chain(chain: str) -> str:
    if chain == _STATEMENT_CHAIN:
        return "2026-04-14.v1"
    return "2026-04-14.v2"


def _prompt_path_for_chain(chain: str) -> str:
    if chain == _STATEMENT_CHAIN:
        return "backend/prompts/tasks/ingestion/parse_bank_statement.md"
    return "backend/prompts/tasks/ingestion/parse_invoice_document.md"


def _result_ref_id_for_chain(chain: str, fixture: Mapping[str, object]) -> str:
    if chain == _STATEMENT_CHAIN:
        return f"statement-{fixture['sample_id']}"
    return f"invoice-{fixture['sample_id']}"


def _extract_statement_normalized_values(payload: Mapping[str, object]) -> dict[str, object]:
    context = _mapping_value(payload, "context")
    return {
        "statement_period_start": context.get("statement_period_start"),
        "statement_period_end": context.get("statement_period_end"),
        "transaction_count": context.get("transaction_count"),
        "closing_balance": context.get("closing_balance"),
    }
