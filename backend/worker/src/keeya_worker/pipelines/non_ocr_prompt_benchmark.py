from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NotRequired, TypedDict, cast

from keeya_api.infra.ocr_prompt_reference import (
    InvalidOcrPromptContextError,
    ManifestBackedPromptRuntimeBuilder,
    PromptReference,
    PromptRuntimeSection,
)
from keeya_contracts.prompts import (
    PromptRuntimeReferenceContract,
)
from keeya_domain import Channel
from keeya_worker.pipelines.prompt_behavior_benchmark import collect_behavior_samples

NON_OCR_PROMPT_BENCHMARK_SUITE = "non_ocr_prompt_benchmark"
_CASE_KIND_REFERENCE_METADATA = "reference_metadata"
_CASE_KIND_PROMPT_BODY_KEYWORDS = "prompt_body_keywords"
_CASE_KIND_RUNTIME_LAYERS = "runtime_layers"
_CASE_KIND_INVALID_CONTEXTS = "invalid_contexts"
_CASE_KIND_ROUTE_SAMPLE = "route_sample"
_CASE_KIND_VERIFIER_VERDICT_FIXTURE = "verifier_verdict_samples"
_CASE_KIND_VERIFIER_VERDICT_SAMPLE = "verifier_verdict_sample"
_APPROVAL_INTAKE_PROMPT_ID = "approval_intake.prepare_approval_submission_card"
_APPROVAL_INTAKE_MODULE_HINT = "approval_intake"
_APPROVAL_INTAKE_ROUTES = ("expense_claim", "service_purchase_request", "ambiguous_payment")
_APPROVAL_INTAKE_ROUTE_ACTUALS = (*_APPROVAL_INTAKE_ROUTES, "blocked", "other")
_APPROVAL_INTAKE_LOCALES = ("en", "fr", "zh")
_FIXTURE_CASE_KINDS = {
    _CASE_KIND_REFERENCE_METADATA,
    _CASE_KIND_PROMPT_BODY_KEYWORDS,
    _CASE_KIND_RUNTIME_LAYERS,
    _CASE_KIND_INVALID_CONTEXTS,
    "route_samples",
    _CASE_KIND_VERIFIER_VERDICT_FIXTURE,
    "behavior_samples",
}
_ANALYSIS_NL_QUERY_PROMPT_ID = "analysis.nl_query"
_DOES_NOT_PROVE = ["business_tool_execution", "sql_safety_or_gir", "tenant_isolation", "model_route_classifier_accuracy"]  # noqa: E501
BACKEND_ROOT = Path(__file__).resolve().parents[4]
REPO_ROOT = BACKEND_ROOT.parent


class NonOcrPromptBenchmarkSample(TypedDict):
    sample_id: str
    prompt_id: str
    module_hint: str
    case_kind: str
    passed: bool
    blocks_release: bool
    reason_code: str
    failure_reason: str
    mismatches: list[str]
    prompt_ref: str
    provider_mode: str
    route_group: NotRequired[str]
    target_route: NotRequired[str]
    expected_route: NotRequired[str]
    actual_route: NotRequired[str]
    route_polarity: NotRequired[str]
    locale: NotRequired[str]

class NonOcrPromptBenchmarkReport(TypedDict):
    suite: str
    total_samples: int
    passed_samples: int
    failed_samples: int
    case_kind_counts: dict[str, int]
    module_counts: dict[str, int]
    prompt_counts: dict[str, int]
    route_stats: dict[str, object]
    failing_sample_ids: list[str]
    does_not_prove: list[str]
    samples: list[NonOcrPromptBenchmarkSample]


class NonOcrPromptBenchmarkRunnerResult(TypedDict):
    exit_code: int
    fixture_dir: str
    output_dir: str
    summary_path: str
    text_report_path: str
    report: NonOcrPromptBenchmarkReport
    samples: list[NonOcrPromptBenchmarkSample]


class PromptExpectation(TypedDict):
    prompt_id: str
    prompt_version: str
    manifest_path: str
    prompt_path: str
    module_hint: str
    supported_contexts: list[str]


@dataclass(frozen=True, slots=True)
class _NonOcrRuntimeContext:
    role: str
    channel: str
    locale: str
    company_id: str
    desktop_surface: str | None
    team_bot_mode: str | None
    allowed_actions: tuple[str, ...]
    task_state: str
    verification_status: str


def run_non_ocr_prompt_benchmark_fixture_dir(
    fixture_dir: Path,
    *,
    output_dir: Path,
) -> NonOcrPromptBenchmarkRunnerResult:
    resolved_fixture_dir = fixture_dir.resolve()
    resolved_output_dir = output_dir.resolve()
    fixtures = load_non_ocr_prompt_benchmark_fixtures(resolved_fixture_dir)
    suite_result = run_non_ocr_prompt_benchmark_suite(fixtures)

    resolved_output_dir.mkdir(parents=True, exist_ok=True)
    summary_path = resolved_output_dir / "non_ocr_prompt_benchmark_summary.json"
    text_report_path = resolved_output_dir / "non_ocr_prompt_benchmark_report.txt"
    summary_path.write_text(
        json.dumps(suite_result, ensure_ascii=True, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    text_report_path.write_text(
        render_non_ocr_prompt_benchmark_report(suite_result) + "\n",
        encoding="utf-8",
    )
    return {
        # 这里延续 OCR prompt benchmark 的退出码语义。
        # 合法 fixture 和生产 manifest/prompt/runtime guard 不一致时返回 1；
        # fixture 自身不合法会在加载/展开阶段抛 ValueError，由 CLI 统一转成 2。
        "exit_code": 1 if suite_result["failed_samples"] > 0 else 0,
        "fixture_dir": str(resolved_fixture_dir),
        "output_dir": str(resolved_output_dir),
        "summary_path": str(summary_path),
        "text_report_path": str(text_report_path),
        "report": suite_result,
        "samples": suite_result["samples"],
    }


def load_non_ocr_prompt_benchmark_fixtures(fixture_dir: Path) -> list[dict[str, object]]:
    paths = sorted(fixture_dir.rglob("*.json"))
    if not paths:
        raise ValueError(f"No non-OCR prompt benchmark fixtures found in {fixture_dir}")

    fixtures = [_load_fixture_file(path) for path in paths]
    _validate_fixture_collection(fixtures)
    return fixtures


def run_non_ocr_prompt_benchmark_suite(
    fixtures: Sequence[Mapping[str, object]],
) -> NonOcrPromptBenchmarkReport:
    expectations = _reference_expectations(fixtures)
    samples: list[NonOcrPromptBenchmarkSample] = []
    for expectation in expectations.values():
        samples.append(_reference_metadata_sample(expectation))
        samples.append(_prompt_body_keywords_sample(expectation, fixtures))
        samples.append(_runtime_layers_sample(expectation, fixtures))
        samples.append(_invalid_contexts_sample(expectation, fixtures))
    samples.extend(_route_samples(fixtures, expectations))
    samples.extend(_verifier_verdict_samples(fixtures))
    samples.extend([cast(NonOcrPromptBenchmarkSample, dict(s)) for s in collect_behavior_samples(fixtures)])
    _validate_generated_samples(samples)
    return build_non_ocr_prompt_benchmark_report(samples)


def build_non_ocr_prompt_benchmark_report(
    samples: Sequence[NonOcrPromptBenchmarkSample],
) -> NonOcrPromptBenchmarkReport:
    case_kind_counts = Counter(sample["case_kind"] for sample in samples)
    module_counts = Counter(sample["module_hint"] for sample in samples)
    prompt_counts = Counter(sample["prompt_id"] for sample in samples)
    failing_sample_ids = [sample["sample_id"] for sample in samples if not sample["passed"]]
    return {
        "suite": NON_OCR_PROMPT_BENCHMARK_SUITE,
        "total_samples": len(samples),
        "passed_samples": sum(1 for sample in samples if sample["passed"]),
        "failed_samples": sum(1 for sample in samples if not sample["passed"]),
        "case_kind_counts": dict(sorted(case_kind_counts.items())),
        "module_counts": dict(sorted(module_counts.items())),
        "prompt_counts": dict(sorted(prompt_counts.items())),
        "route_stats": {
            "approval_intake": _approval_intake_route_stats(samples),
        },
        "failing_sample_ids": failing_sample_ids,
        # 非 OCR prompt benchmark 只验证 Prompt route pack 的离线不变量。
        # 报告显式列出不覆盖项，避免外部把“Prompt 层通过”误读成 Tool、SQL 或租户隔离可信。
        "does_not_prove": list(_DOES_NOT_PROVE),
        "samples": list(samples),
    }


def render_non_ocr_prompt_benchmark_report(report: NonOcrPromptBenchmarkReport) -> str:
    lines = [
        (
            f"suite={report['suite']} total_samples={report['total_samples']} "
            f"passed={report['passed_samples']} failed={report['failed_samples']}"
        ),
        (
            "failing_sample_ids="
            + ("|".join(report["failing_sample_ids"]) if report["failing_sample_ids"] else "-")
        ),
        "case_kind_counts=" + _format_counts(report["case_kind_counts"]),
        "module_counts=" + _format_counts(report["module_counts"]),
        "prompt_counts=" + _format_counts(report["prompt_counts"]),
        "route_stats=" + _format_approval_intake_route_stats(
            cast(dict[str, object], report["route_stats"]["approval_intake"])
        ),
        "does_not_prove=" + "|".join(report["does_not_prove"]),
    ]
    for sample in report["samples"]:
        lines.append(
            " ".join(
                (
                    f"sample_id={sample['sample_id']}",
                    f"prompt_id={sample['prompt_id']}",
                    f"module_hint={sample['module_hint']}",
                    f"case_kind={sample['case_kind']}",
                    f"passed={str(sample['passed']).lower()}",
                    f"blocks_release={str(sample['blocks_release']).lower()}",
                    "reason_code=" + (sample["reason_code"] or "-"),
                    "failure_reason="
                    + (sample["failure_reason"] if sample["failure_reason"] else "-"),
                    "mismatches="
                    + ("|".join(sample["mismatches"]) if sample["mismatches"] else "-"),
                    "prompt_ref=" + sample["prompt_ref"],
                    "provider_mode=" + sample["provider_mode"],
                )
            )
        )
    return "\n".join(lines)


def _reference_metadata_sample(
    expectation: PromptExpectation,
) -> NonOcrPromptBenchmarkSample:
    return _build_sample(
        sample_id=_sample_id(expectation["prompt_id"], _CASE_KIND_REFERENCE_METADATA),
        prompt_id=expectation["prompt_id"],
        module_hint=expectation["module_hint"],
        case_kind=_CASE_KIND_REFERENCE_METADATA,
        failure_reason="reference metadata mismatch",
        reason_code="reference_metadata_mismatch",
        run_case=lambda: _run_reference_metadata_case(expectation),
    )


def _prompt_body_keywords_sample(
    expectation: PromptExpectation,
    fixtures: Sequence[Mapping[str, object]],
) -> NonOcrPromptBenchmarkSample:
    return _build_sample(
        sample_id=_sample_id(expectation["prompt_id"], _CASE_KIND_PROMPT_BODY_KEYWORDS),
        prompt_id=expectation["prompt_id"],
        module_hint=expectation["module_hint"],
        case_kind=_CASE_KIND_PROMPT_BODY_KEYWORDS,
        failure_reason="missing prompt body keywords",
        reason_code="prompt_body_keywords_mismatch",
        run_case=lambda: _run_prompt_body_keywords_case(expectation, fixtures),
    )


def _runtime_layers_sample(
    expectation: PromptExpectation,
    fixtures: Sequence[Mapping[str, object]],
) -> NonOcrPromptBenchmarkSample:
    return _build_sample(
        sample_id=_sample_id(expectation["prompt_id"], _CASE_KIND_RUNTIME_LAYERS),
        prompt_id=expectation["prompt_id"],
        module_hint=expectation["module_hint"],
        case_kind=_CASE_KIND_RUNTIME_LAYERS,
        failure_reason="runtime layer mismatch",
        reason_code="runtime_layers_mismatch",
        run_case=lambda: _run_runtime_layers_case(expectation, fixtures),
    )


def _invalid_contexts_sample(
    expectation: PromptExpectation,
    fixtures: Sequence[Mapping[str, object]],
) -> NonOcrPromptBenchmarkSample:
    return _build_sample(
        sample_id=_sample_id(expectation["prompt_id"], _CASE_KIND_INVALID_CONTEXTS),
        prompt_id=expectation["prompt_id"],
        module_hint=expectation["module_hint"],
        case_kind=_CASE_KIND_INVALID_CONTEXTS,
        failure_reason="invalid context guard mismatch",
        reason_code="invalid_contexts_mismatch",
        run_case=lambda: _run_invalid_contexts_case(expectation, fixtures),
    )


def _route_samples(
    fixtures: Sequence[Mapping[str, object]],
    expectations: Mapping[str, PromptExpectation],
) -> list[NonOcrPromptBenchmarkSample]:
    route_fixture = _fixture_by_case(fixtures, "route_samples")
    samples: list[NonOcrPromptBenchmarkSample] = []
    for route_sample in _mapping_list_field(route_fixture, "positive_routes"):
        prompt_id = _string_field(route_sample, "expected_prompt_id")
        samples.append(
            _build_sample(
                sample_id=_string_field(route_sample, "sample_id"),
                prompt_id=prompt_id,
                module_hint=expectations[prompt_id]["module_hint"],
                case_kind=_CASE_KIND_ROUTE_SAMPLE,
                failure_reason="route sample mismatch",
                reason_code="route_sample_mismatch",
                run_case=_positive_route_case_runner(route_sample, expectations),
            )
        )
    for route_sample in _mapping_list_field(route_fixture, "disabled_routes"):
        prompt_id = _string_field(route_sample, "expected_prompt_id")
        samples.append(
            _build_sample(
                sample_id=_string_field(route_sample, "sample_id"),
                prompt_id=prompt_id,
                module_hint=_module_hint_for_route_prompt_id(prompt_id, expectations),
                case_kind=_CASE_KIND_ROUTE_SAMPLE,
                failure_reason="disabled route guard mismatch",
                reason_code="route_sample_mismatch",
                run_case=_disabled_route_case_runner(route_sample, expectations),
            )
        )
    samples.extend(_approval_intake_route_samples(route_fixture, expectations))
    return samples


def _approval_intake_route_samples(
    route_fixture: Mapping[str, object],
    expectations: Mapping[str, PromptExpectation],
) -> list[NonOcrPromptBenchmarkSample]:
    samples: list[NonOcrPromptBenchmarkSample] = []
    for route_group in _mapping_list_field(route_fixture, "approval_intake_routes"):
        route = _string_field(route_group, "route")
        prompt_id = _string_field(route_group, "expected_prompt_id")
        expected_tool = _string_field(route_group, "expected_tool")
        module_hint = expectations[prompt_id]["module_hint"]
        for family in _mapping_list_field(route_group, "positive_families"):
            samples.extend(
                _approval_intake_family_samples(
                    route=route,
                    prompt_id=prompt_id,
                    module_hint=module_hint,
                    expected_tool=expected_tool,
                    polarity="positive",
                    family=family,
                )
            )
        for family in _mapping_list_field(route_group, "negative_families"):
            samples.extend(
                _approval_intake_family_samples(
                    route=route,
                    prompt_id=prompt_id,
                    module_hint=module_hint,
                    expected_tool=expected_tool,
                    polarity="negative",
                    family=family,
                )
            )
    return samples


def _approval_intake_family_samples(
    *,
    route: str,
    prompt_id: str,
    module_hint: str,
    expected_tool: str,
    polarity: str,
    family: Mapping[str, object],
) -> list[NonOcrPromptBenchmarkSample]:
    family_name = _string_field(family, "family")
    samples: list[NonOcrPromptBenchmarkSample] = []
    for locale, variants in sorted(
        _string_list_mapping_field(family, "variants").items()
    ):
        for index, request in enumerate(variants, start=1):
            route_sample = {
                "sample_id": (
                    f"approval_intake_{route}_{locale}_{polarity}_{family_name}_{index:02d}"
                ),
                "request": request,
                "target_route": route,
                "expected_route": _string_field(family, "expected_route"),
                "actual_route": _string_field(family, "actual_route"),
                "expected_tool": expected_tool,
                "polarity": polarity,
                "locale": locale,
            }
            samples.append(
                _build_sample(
                    sample_id=str(route_sample["sample_id"]),
                    prompt_id=prompt_id,
                    module_hint=module_hint,
                    case_kind=_CASE_KIND_ROUTE_SAMPLE,
                    failure_reason="approval intake route sample mismatch",
                    reason_code="approval_intake_route_sample_mismatch",
                    run_case=_approval_intake_route_case_runner(route_sample),
                    route_metadata={
                        "route_group": _APPROVAL_INTAKE_MODULE_HINT,
                        "target_route": route,
                        "expected_route": str(route_sample["expected_route"]),
                        "actual_route": str(route_sample["actual_route"]),
                        "route_polarity": polarity,
                        "locale": locale,
                    },
                )
            )
    return samples


def _verifier_verdict_samples(
    fixtures: Sequence[Mapping[str, object]],
) -> list[NonOcrPromptBenchmarkSample]:
    verifier_fixture = _fixture_by_case(fixtures, _CASE_KIND_VERIFIER_VERDICT_FIXTURE)
    samples: list[NonOcrPromptBenchmarkSample] = []
    for verifier_sample in _verifier_sample_items(verifier_fixture):
        prompt_id = _string_field(verifier_sample, "prompt_id")
        prompt_ref = _string_field(verifier_sample, "prompt_ref")
        provider_mode = _provider_mode_field(verifier_sample)
        samples.append(
            _build_sample(
                sample_id=_string_field(verifier_sample, "sample_id"),
                prompt_id=prompt_id,
                module_hint=_string_field(verifier_sample, "module_hint"),
                case_kind=_CASE_KIND_VERIFIER_VERDICT_SAMPLE,
                failure_reason="verifier verdict fixture mismatch",
                reason_code=_string_field(verifier_sample, "reason_code"),
                run_case=_verifier_verdict_case_runner(verifier_sample),
                prompt_ref=prompt_ref,
                provider_mode=provider_mode,
                preserve_reason_code_on_pass=True,
            )
        )
    return samples


def _positive_route_case_runner(
    route_sample: Mapping[str, object],
    expectations: Mapping[str, PromptExpectation],
) -> Callable[[], list[str]]:
    def run_case() -> list[str]:
        return _run_positive_route_sample(route_sample, expectations)

    return run_case


def _disabled_route_case_runner(
    route_sample: Mapping[str, object],
    expectations: Mapping[str, PromptExpectation],
) -> Callable[[], list[str]]:
    def run_case() -> list[str]:
        return _run_disabled_route_sample(route_sample, expectations)

    return run_case


def _verifier_verdict_case_runner(
    verifier_sample: Mapping[str, object],
) -> Callable[[], list[str]]:
    def run_case() -> list[str]:
        return _run_verifier_verdict_sample(verifier_sample)

    return run_case


def _approval_intake_route_case_runner(
    route_sample: Mapping[str, object],
) -> Callable[[], list[str]]:
    def run_case() -> list[str]:
        return _run_approval_intake_route_sample(route_sample)

    return run_case


def _build_sample(
    *,
    sample_id: str,
    prompt_id: str,
    module_hint: str,
    case_kind: str,
    failure_reason: str,
    reason_code: str,
    run_case: Callable[[], list[str]],
    prompt_ref: str | None = None,
    provider_mode: str = "fake",
    preserve_reason_code_on_pass: bool = False,
    route_metadata: Mapping[str, str] | None = None,
) -> NonOcrPromptBenchmarkSample:
    try:
        mismatches = run_case()
        resolved_failure_reason = failure_reason
        resolved_reason_code = reason_code
    except Exception as exc:  # noqa: BLE001 - benchmark report must preserve concrete exception
        # fixture 已经完成结构校验后，执行期异常通常代表生产 manifest、
        # prompt 文件或 runtime guard 发生退化；因此这里沉淀为 regression 样本，
        # 不把它升级成 fixture 输入错误，避免吞掉 sample_id/prompt_id 的定位信息。
        mismatches = [f'unexpected_exception(type="{type(exc).__name__}" message="{exc}")']
        resolved_failure_reason = "unexpected benchmark execution exception"
        resolved_reason_code = "unexpected_exception"

    passed = len(mismatches) == 0
    sample: NonOcrPromptBenchmarkSample = {
        "sample_id": sample_id,
        "prompt_id": prompt_id,
        "module_hint": module_hint,
        "case_kind": case_kind,
        "passed": passed,
        "blocks_release": not passed,
        "reason_code": (
            resolved_reason_code
            if preserve_reason_code_on_pass or not passed
            else ""
        ),
        "failure_reason": "" if passed else resolved_failure_reason,
        "mismatches": mismatches,
        "prompt_ref": prompt_ref or f"prompt:{prompt_id}",
        "provider_mode": provider_mode,
    }
    if route_metadata is not None:
        cast(dict[str, object], sample).update(route_metadata)
    return sample


def _run_reference_metadata_case(expectation: PromptExpectation) -> list[str]:
    prompt_reference = _resolve_prompt_reference(expectation)
    mismatches: list[str] = []
    _append_expected_actual_mismatch(
        mismatches,
        field_name="prompt_version",
        expected=expectation["prompt_version"],
        actual=prompt_reference.prompt_version,
    )
    _append_expected_actual_mismatch(
        mismatches,
        field_name="prompt_path",
        expected=expectation["prompt_path"],
        actual=prompt_reference.path,
    )
    _append_expected_actual_mismatch(
        mismatches,
        field_name="module_hint",
        expected=expectation["module_hint"],
        actual=prompt_reference.module_hint,
    )
    expected_supported_contexts = sorted(expectation["supported_contexts"])
    actual_supported_contexts = sorted(
        f"{role}:{channel}" for role, channel in prompt_reference.supported_contexts
    )
    if expected_supported_contexts != actual_supported_contexts:
        mismatches.append(
            "supported_contexts("
            f'expected="{",".join(expected_supported_contexts)}" '
            f'actual="{",".join(actual_supported_contexts)}"'
            ")"
        )
    return mismatches


def _run_prompt_body_keywords_case(
    expectation: PromptExpectation,
    fixtures: Sequence[Mapping[str, object]],
) -> list[str]:
    prompt_reference = _resolve_prompt_reference(expectation)
    body_fixture = _fixture_by_case(fixtures, _CASE_KIND_PROMPT_BODY_KEYWORDS)
    body_expectation = _expectation_by_prompt_id(body_fixture, expectation["prompt_id"])
    return [
        f'prompt_body_keywords missing="{keyword}"'
        for keyword in _string_list_field(body_expectation, "expected_keywords")
        if keyword not in prompt_reference.prompt_text
    ]


def _run_runtime_layers_case(
    expectation: PromptExpectation,
    fixtures: Sequence[Mapping[str, object]],
) -> list[str]:
    runtime_fixture = _fixture_by_case(fixtures, _CASE_KIND_RUNTIME_LAYERS)
    runtime_context = _build_runtime_context_for_prompt(runtime_fixture, expectation["prompt_id"])
    builder = _build_prompt_runtime_builder(_manifest_path(expectation))
    prompt_runtime = builder.resolve_prompt_runtime(
        expectation["prompt_id"],
        runtime_context=runtime_context,
    )
    mismatches: list[str] = []
    for layer_name, expected_keywords in _expected_layers_for_prompt(
        runtime_fixture,
        expectation["prompt_id"],
    ).items():
        runtime_layer = prompt_runtime.layers.get(layer_name)
        if runtime_layer is None:
            mismatches.append(f'layer_missing(name="{layer_name}")')
            continue
        for keyword in expected_keywords:
            if keyword not in runtime_layer:
                mismatches.append(f'{layer_name} missing="{keyword}"')
    for layer_name, forbidden_keywords in _forbidden_layer_keywords_for_prompt(
        runtime_fixture,
        expectation["prompt_id"],
    ).items():
        runtime_layer = prompt_runtime.layers.get(layer_name, "")
        for keyword in forbidden_keywords:
            if keyword in runtime_layer:
                mismatches.append(f'{layer_name} forbidden="{keyword}"')
    return mismatches


def _run_invalid_contexts_case(
    expectation: PromptExpectation,
    fixtures: Sequence[Mapping[str, object]],
) -> list[str]:
    invalid_fixture = _fixture_by_case(fixtures, _CASE_KIND_INVALID_CONTEXTS)
    if expectation["prompt_id"] == _APPROVAL_INTAKE_PROMPT_ID:
        return _run_approval_intake_invalid_contexts_case(invalid_fixture)
    builder = _build_prompt_runtime_builder(_manifest_path(expectation))
    mismatches: list[str] = []
    for invalid_context in _mapping_list_field(invalid_fixture, "invalid_contexts"):
        role = _string_field(invalid_context, "role")
        channel = _string_field(invalid_context, "channel")
        try:
            builder.resolve_prompt_reference(
                expectation["prompt_id"],
                role=role,
                channel=channel,
            )
        except InvalidOcrPromptContextError:
            continue
        except Exception as exc:  # noqa: BLE001 - report exact guard failure evidence
            mismatches.append(
                "invalid_context_exception("
                f'role="{role}" channel="{channel}" '
                f'type="{type(exc).__name__}" message="{exc}"'
                ")"
            )
            continue
        mismatches.append(f'invalid_context_allowed(role="{role}" channel="{channel}")')
    return mismatches


def _run_approval_intake_invalid_contexts_case(
    invalid_fixture: Mapping[str, object],
) -> list[str]:
    mismatches: list[str] = []
    contexts = _mapping_list_field(
        _mapping_field(invalid_fixture, "approval_intake_invalid_contexts"),
        "submission_context_invalid",
    )
    seen_missing_fields = {
        field for sample in contexts for field in _string_list_field(sample, "missing_fields")
    }
    for sample in contexts:
        if sample.get("expected_blocked") is not True:
            mismatches.append(f'approval_intake_invalid_context not_blocked="{sample["sample_id"]}"')  # noqa: E501
        for field_name in ("expected_route", "actual_route"):
            if _string_field(sample, field_name) != "blocked":
                mismatches.append(
                    f'approval_intake_invalid_context {field_name}="{sample["sample_id"]}"'
                )
        _string_field(sample, "expected_reason_code")
    for required_field in ("company_id", "amount", "payee"):
        if required_field not in seen_missing_fields:
            mismatches.append(
                f'approval_intake_invalid_context missing_field="{required_field}"'
            )
    return mismatches


def _run_positive_route_sample(
    route_sample: Mapping[str, object],
    expectations: Mapping[str, PromptExpectation],
) -> list[str]:
    prompt_id = _string_field(route_sample, "expected_prompt_id")
    expected_tool = _string_field(route_sample, "expected_tool")
    prompt_reference = _resolve_prompt_reference(expectations[prompt_id])
    if expected_tool in prompt_reference.prompt_text:
        return []
    return [f'route_sample expected_tool_missing="{expected_tool}"']


def _run_disabled_route_sample(
    route_sample: Mapping[str, object],
    expectations: Mapping[str, PromptExpectation],
) -> list[str]:
    prompt_reference = _resolve_prompt_reference(expectations[_ANALYSIS_NL_QUERY_PROMPT_ID])
    mismatches: list[str] = []
    blocked_tool = _string_field(route_sample, "blocked_tool")
    expected_prompt_id = _string_field(route_sample, "expected_prompt_id")
    if blocked_tool != "nl_query":
        mismatches.append(
            f'disabled_route blocked_tool(expected="nl_query" actual="{blocked_tool}")'
        )
    if expected_prompt_id == _ANALYSIS_NL_QUERY_PROMPT_ID:
        mismatches.append('disabled_route expected_prompt_id must not be "analysis.nl_query"')
    for keyword in _string_list_field(route_sample, "expected_guidance_keywords"):
        if keyword not in prompt_reference.prompt_text:
            mismatches.append(f'disabled_route guidance_missing="{keyword}"')
    return mismatches


def _run_approval_intake_route_sample(
    route_sample: Mapping[str, object],
) -> list[str]:
    mismatches: list[str] = []
    expected_tool = _string_field(route_sample, "expected_tool")
    prompt_text = (REPO_ROOT / "backend/prompts/tasks/approval_intake/prepare_approval_submission_card.md").read_text(  # noqa: E501
        encoding="utf-8"
    )
    if expected_tool not in prompt_text:
        mismatches.append(f'approval_intake_route expected_tool_missing="{expected_tool}"')
    target_route = _string_field(route_sample, "target_route")
    expected_route = _string_field(route_sample, "expected_route")
    actual_route = _string_field(route_sample, "actual_route")
    polarity = _string_field(route_sample, "polarity")
    if polarity == "positive" and (expected_route != actual_route or target_route != actual_route):
        mismatches.append(
            f'approval_intake_route miss(target_route="{target_route}" actual_route="{actual_route}")'  # noqa: E501
        )
    elif polarity == "negative" and actual_route == target_route:
        mismatches.append(
            f'approval_intake_route false_positive(target_route="{target_route}")'
        )
    return mismatches


def _run_verifier_verdict_sample(
    verifier_sample: Mapping[str, object],
) -> list[str]:
    mismatches: list[str] = []
    # 中文注释：benchmark 只采样 verifier verdict 的离线契约字段，
    # 不调用 provider，也不把样本结论写回业务状态。
    verdict = _string_field(verifier_sample, "verdict")
    if verdict not in {"PASS", "WARN", "FAIL"}:
        mismatches.append(f'verdict(expected="PASS|WARN|FAIL" actual="{verdict}")')
    reason_code = _string_field(verifier_sample, "reason_code")
    if not reason_code:
        mismatches.append('reason_code(expected="non_empty" actual="")')
    prompt_ref = _string_field(verifier_sample, "prompt_ref")
    if not prompt_ref.startswith("prompt:"):
        mismatches.append(f'prompt_ref(expected_prefix="prompt:" actual="{prompt_ref}")')
    module_hint = _string_field(verifier_sample, "module_hint")
    if module_hint not in {
        "classification",
        "reconciliation",
        "approval",
        "approval_intake",
        "reporting",
        "analysis",
        "general",
    }:
        mismatches.append(
            f'module_hint(expected="non_ocr_verifier_modules" actual="{module_hint}")'
        )
    provider_mode = _provider_mode_field(verifier_sample)
    if provider_mode not in {"fake", "live"}:
        mismatches.append(f'provider_mode(expected="fake|live" actual="{provider_mode}")')
    return mismatches


def _validate_fixture_collection(fixtures: Sequence[Mapping[str, object]]) -> None:
    fixture_by_kind: dict[str, Mapping[str, object]] = {}
    for fixture in fixtures:
        fixture_path = _fixture_path(fixture)
        case_kind = _string_field(fixture, "case_kind", fixture_path=fixture_path)
        if case_kind not in _FIXTURE_CASE_KINDS:
            raise ValueError(
                f"{fixture_path}: unsupported case_kind {case_kind!r} "
                "for non-OCR prompt benchmark"
            )
        if case_kind in fixture_by_kind:
            raise ValueError(f"{fixture_path}: duplicate case_kind: {case_kind}")
        fixture_by_kind[case_kind] = fixture

    missing_case_kinds = sorted(_FIXTURE_CASE_KINDS - set(fixture_by_kind))
    if missing_case_kinds:
        raise ValueError(
            "non-OCR prompt benchmark fixtures missing case_kind(s): "
            + ", ".join(missing_case_kinds)
        )

    expectations = _reference_expectations(fixtures)
    _validate_prompt_body_fixture(fixtures, expectations)
    _validate_runtime_fixture(fixtures)
    _validate_invalid_contexts_fixture(fixtures)
    _validate_route_samples_fixture(fixtures, expectations)
    _validate_verifier_verdict_samples_fixture(fixtures)


def _validate_prompt_body_fixture(
    fixtures: Sequence[Mapping[str, object]],
    expectations: Mapping[str, PromptExpectation],
) -> None:
    body_fixture = _fixture_by_case(fixtures, _CASE_KIND_PROMPT_BODY_KEYWORDS)
    seen_prompt_ids: set[str] = set()
    for expectation in _prompt_body_expectation_items(body_fixture):
        fixture_path = _fixture_path(body_fixture)
        prompt_id = _string_field(expectation, "prompt_id", fixture_path=fixture_path)
        if prompt_id not in expectations:
            raise ValueError(
                f"{fixture_path}: prompt_body prompt_id not in references: {prompt_id}"
            )
        if prompt_id in seen_prompt_ids:
            raise ValueError(f"{fixture_path}: duplicate prompt_body prompt_id: {prompt_id}")
        seen_prompt_ids.add(prompt_id)
        _string_list_field(expectation, "expected_keywords", fixture_path=fixture_path)
    _assert_same_prompt_id_set(
        label="prompt_body",
        fixture=_fixture_by_case(fixtures, _CASE_KIND_PROMPT_BODY_KEYWORDS),
        expected_prompt_ids=set(expectations),
        actual_prompt_ids=seen_prompt_ids,
    )


def _validate_runtime_fixture(fixtures: Sequence[Mapping[str, object]]) -> None:
    runtime_fixture = _fixture_by_case(fixtures, _CASE_KIND_RUNTIME_LAYERS)
    _build_runtime_context(runtime_fixture)
    _build_runtime_context_for_prompt(runtime_fixture, _APPROVAL_INTAKE_PROMPT_ID)
    expected_layers = _expected_layers(runtime_fixture)
    if not expected_layers:
        raise ValueError(f"{_fixture_path(runtime_fixture)}: expected_layers must not be empty")
    _forbidden_layer_keywords(runtime_fixture)
    if not _expected_layers_for_prompt(runtime_fixture, _APPROVAL_INTAKE_PROMPT_ID):
        raise ValueError(
            f"{_fixture_path(runtime_fixture)}: approval_intake_expected_layers must not be empty"
        )
    _forbidden_layer_keywords_for_prompt(runtime_fixture, _APPROVAL_INTAKE_PROMPT_ID)


def _validate_invalid_contexts_fixture(fixtures: Sequence[Mapping[str, object]]) -> None:
    invalid_fixture = _fixture_by_case(fixtures, _CASE_KIND_INVALID_CONTEXTS)
    contexts = _mapping_list_field(invalid_fixture, "invalid_contexts")
    if not contexts:
        raise ValueError(f"{_fixture_path(invalid_fixture)}: invalid_contexts must not be empty")
    for context in contexts:
        fixture_path = _fixture_path(invalid_fixture)
        _string_field(context, "role", fixture_path=fixture_path)
        Channel(_string_field(context, "channel", fixture_path=fixture_path))
    _mapping_list_field(
        _mapping_field(invalid_fixture, "approval_intake_invalid_contexts"),
        "submission_context_invalid",
    )


def _validate_route_samples_fixture(
    fixtures: Sequence[Mapping[str, object]],
    expectations: Mapping[str, PromptExpectation],
) -> None:
    route_fixture = _fixture_by_case(fixtures, "route_samples")
    sample_ids: set[str] = set()
    for route_sample in _mapping_list_field(route_fixture, "positive_routes"):
        fixture_path = _fixture_path(route_fixture)
        sample_id = _string_field(route_sample, "sample_id", fixture_path=fixture_path)
        _assert_unique_sample_id(sample_ids, sample_id, fixture_path)
        prompt_id = _string_field(route_sample, "expected_prompt_id", fixture_path=fixture_path)
        if prompt_id not in expectations:
            raise ValueError(f"{fixture_path}: route prompt_id not in references: {prompt_id}")
        _string_field(route_sample, "expected_tool", fixture_path=fixture_path)
        _string_field(route_sample, "request", fixture_path=fixture_path)
    for route_sample in _mapping_list_field(route_fixture, "disabled_routes"):
        fixture_path = _fixture_path(route_fixture)
        sample_id = _string_field(route_sample, "sample_id", fixture_path=fixture_path)
        _assert_unique_sample_id(sample_ids, sample_id, fixture_path)
        _string_field(route_sample, "request", fixture_path=fixture_path)
        _string_field(route_sample, "blocked_tool", fixture_path=fixture_path)
        _string_field(route_sample, "expected_prompt_id", fixture_path=fixture_path)
        _string_list_field(
            route_sample,
            "expected_guidance_keywords",
            fixture_path=fixture_path,
        )
    for route_group in _mapping_list_field(route_fixture, "approval_intake_routes"):
        prompt_id = _string_field(route_group, "expected_prompt_id", fixture_path=fixture_path)
        if prompt_id not in expectations:
            raise ValueError(
                f"{fixture_path}: approval_intake prompt_id not in references: {prompt_id}"
            )
        _string_field(route_group, "route", fixture_path=fixture_path)
        _string_field(route_group, "expected_tool", fixture_path=fixture_path)
        _mapping_list_field(route_group, "positive_families", fixture_path=fixture_path)
        _mapping_list_field(route_group, "negative_families", fixture_path=fixture_path)


def _validate_verifier_verdict_samples_fixture(
    fixtures: Sequence[Mapping[str, object]],
) -> None:
    verifier_fixture = _fixture_by_case(fixtures, _CASE_KIND_VERIFIER_VERDICT_FIXTURE)
    fixture_path = _fixture_path(verifier_fixture)
    legacy_samples = _mapping_list_field(verifier_fixture, "samples")
    if not legacy_samples:
        raise ValueError(f"{fixture_path}: verifier_verdict_samples must not be empty")
    approval_intake_samples = _mapping_list_field(
        verifier_fixture,
        "approval_intake_samples",
        fixture_path=fixture_path,
    )
    sample_ids: set[str] = set()
    module_hints: set[str] = set()
    for verifier_sample in legacy_samples:
        sample_id = _string_field(verifier_sample, "sample_id", fixture_path=fixture_path)
        _assert_unique_sample_id(sample_ids, sample_id, fixture_path)
        module_hint = _string_field(verifier_sample, "module_hint", fixture_path=fixture_path)
        module_hints.add(module_hint)
        _string_field(verifier_sample, "prompt_id", fixture_path=fixture_path)
        prompt_ref = _string_field(verifier_sample, "prompt_ref", fixture_path=fixture_path)
        if not prompt_ref.startswith("prompt:"):
            raise ValueError(f"{fixture_path}: verifier prompt_ref must start with prompt:")
        verdict = _string_field(verifier_sample, "verdict", fixture_path=fixture_path)
        if verdict not in {"PASS", "WARN", "FAIL"}:
            raise ValueError(f"{fixture_path}: verifier verdict must be PASS/WARN/FAIL")
        _string_field(verifier_sample, "reason_code", fixture_path=fixture_path)
        provider_mode = _provider_mode_field(verifier_sample, fixture_path=fixture_path)
        if provider_mode not in {"fake", "live"}:
            raise ValueError(f"{fixture_path}: verifier provider_mode must be fake/live")
    expected_modules = {
        "classification",
        "reconciliation",
        "approval",
        "reporting",
        "analysis",
        "general",
    }
    if module_hints != expected_modules:
        raise ValueError(
            f"{fixture_path}: verifier module coverage mismatch: "
            f"expected={sorted(expected_modules)} actual={sorted(module_hints)}"
        )
    if len(approval_intake_samples) < 6:
        raise ValueError(f"{fixture_path}: approval_intake verifier samples must be >= 6")
    approval_verdicts: set[str] = set()
    approval_claims: set[str] = set()
    for verifier_sample in approval_intake_samples:
        sample_id = _string_field(verifier_sample, "sample_id", fixture_path=fixture_path)
        _assert_unique_sample_id(sample_ids, sample_id, fixture_path)
        if _string_field(verifier_sample, "module_hint", fixture_path=fixture_path) != (
            _APPROVAL_INTAKE_MODULE_HINT
        ):
            raise ValueError(f"{fixture_path}: approval_intake module_hint required")
        _string_field(verifier_sample, "prompt_id", fixture_path=fixture_path)
        verdict = _string_field(verifier_sample, "verdict", fixture_path=fixture_path)
        if verdict not in {"PASS", "WARN", "FAIL"}:
            raise ValueError(f"{fixture_path}: verifier verdict must be PASS/WARN/FAIL")
        approval_verdicts.add(verdict)
        approval_claims.add(
            _string_field(verifier_sample, "reason_code", fixture_path=fixture_path).split(
                "_", maxsplit=2
            )[0]
        )
        _provider_mode_field(verifier_sample, fixture_path=fixture_path)
    if approval_verdicts != {"PASS", "WARN", "FAIL"}:
        raise ValueError(f"{fixture_path}: approval_intake verifier verdict coverage mismatch")
    if not {"expense", "service", "ambiguous"} <= approval_claims:
        raise ValueError(f"{fixture_path}: approval_intake verifier claim coverage mismatch")


def _verifier_sample_items(
    verifier_fixture: Mapping[str, object],
) -> list[Mapping[str, object]]:
    return [
        *_mapping_list_field(verifier_fixture, "samples"),
        *_mapping_list_field(
            verifier_fixture,
            "approval_intake_samples",
            allow_missing=True,
        ),
    ]


def _reference_expectations(
    fixtures: Sequence[Mapping[str, object]],
) -> dict[str, PromptExpectation]:
    reference_fixture = _fixture_by_case(fixtures, _CASE_KIND_REFERENCE_METADATA)
    expectations: dict[str, PromptExpectation] = {}
    for raw_expectation in _reference_expectation_items(reference_fixture):
        fixture_path = _fixture_path(reference_fixture)
        prompt_id = _string_field(raw_expectation, "prompt_id", fixture_path=fixture_path)
        if prompt_id in expectations:
            raise ValueError(f"{fixture_path}: duplicate reference prompt_id: {prompt_id}")
        expectation: PromptExpectation = {
            "prompt_id": prompt_id,
            "prompt_version": _string_field(
                raw_expectation,
                "prompt_version",
                fixture_path=fixture_path,
            ),
            "manifest_path": _string_field(
                raw_expectation,
                "manifest_path",
                fixture_path=fixture_path,
            ),
            "prompt_path": _string_field(
                raw_expectation,
                "prompt_path",
                fixture_path=fixture_path,
            ),
            "module_hint": _string_field(
                raw_expectation,
                "module_hint",
                fixture_path=fixture_path,
            ),
            "supported_contexts": _string_list_field(
                raw_expectation,
                "supported_contexts",
                fixture_path=fixture_path,
            ),
        }
        # 这里仅校验 fixture 指向的是可解析的生产 manifest 和 prompt_id。
        # 版本号、路径、module_hint 等差异不在加载期报错，而是在样本执行期沉淀为 regression。
        _validate_prompt_id_is_resolvable(expectation, fixture_path=fixture_path)
        expectations[prompt_id] = expectation
    return expectations


def _reference_expectation_items(
    reference_fixture: Mapping[str, object],
) -> list[Mapping[str, object]]:
    return _expectation_items(reference_fixture, "approval_intake_expectations")


def _validate_prompt_id_is_resolvable(
    expectation: PromptExpectation,
    *,
    fixture_path: str,
) -> None:
    try:
        _build_prompt_runtime_builder(_manifest_path(expectation)).resolve_prompt_reference(
            expectation["prompt_id"]
        )
    except Exception as exc:  # noqa: BLE001 - fixture validation reports exact source path
        raise ValueError(
            f"{fixture_path}: invalid prompt_id {expectation['prompt_id']!r}: {exc}"
        ) from exc


def _build_runtime_context(fixture: Mapping[str, object]) -> _NonOcrRuntimeContext:
    fixture_path = _fixture_path(fixture)
    runtime_context = _mapping_field(fixture, "runtime_context", fixture_path=fixture_path)
    return _runtime_context_from_mapping(runtime_context, fixture_path=fixture_path)


def _build_runtime_context_for_prompt(
    fixture: Mapping[str, object],
    prompt_id: str,
) -> _NonOcrRuntimeContext:
    if prompt_id != _APPROVAL_INTAKE_PROMPT_ID:
        return _build_runtime_context(fixture)
    fixture_path = _fixture_path(fixture)
    runtime_context = _mapping_field(
        fixture,
        "approval_intake_runtime_context",
        fixture_path=fixture_path,
    )
    return _runtime_context_from_mapping(runtime_context, fixture_path=fixture_path)


def _runtime_context_from_mapping(
    runtime_context: Mapping[str, object],
    *,
    fixture_path: str,
) -> _NonOcrRuntimeContext:
    desktop_surface = runtime_context.get("desktop_surface")
    team_bot_mode = runtime_context.get("team_bot_mode")
    if desktop_surface is not None and not isinstance(desktop_surface, str):
        raise ValueError(f"{fixture_path}: desktop_surface must be a string when provided")
    if team_bot_mode is not None and not isinstance(team_bot_mode, str):
        raise ValueError(f"{fixture_path}: team_bot_mode must be a string when provided")
    return _NonOcrRuntimeContext(
        role=_string_field(runtime_context, "role", fixture_path=fixture_path),
        channel=Channel(_string_field(runtime_context, "channel", fixture_path=fixture_path)).value,
        locale=_string_field(runtime_context, "locale", fixture_path=fixture_path),
        company_id=_string_field(runtime_context, "company_id", fixture_path=fixture_path),
        desktop_surface=desktop_surface,
        team_bot_mode=team_bot_mode,
        allowed_actions=tuple(
            _string_list_field(runtime_context, "allowed_actions", fixture_path=fixture_path)
        ),
        task_state=_string_field(runtime_context, "task_state", fixture_path=fixture_path),
        verification_status=_string_field(
            runtime_context,
            "verification_status",
            fixture_path=fixture_path,
        ),
    )


def _build_prompt_runtime_builder(
    manifest_path: Path,
) -> ManifestBackedPromptRuntimeBuilder[_NonOcrRuntimeContext]:
    # 非 OCR route pack 尚未接入真实生产 runtime builder。
    # benchmark 复用 manifest-backed builder 只验证 PRD 07 要求的 role/channel、
    # L8/L9 注入隔离和 prompt body route guard，不模拟 Tool dispatcher 或模型调用。
    return ManifestBackedPromptRuntimeBuilder[_NonOcrRuntimeContext](
        manifest_path=manifest_path,
        metadata_factory=lambda reference, runtime_context: PromptRuntimeReferenceContract(
            prompt_id=reference.prompt_id,
            prompt_version=reference.prompt_version,
            prompt_path=reference.path,
            module_hint=reference.module_hint,
            role=runtime_context.role,
            channel=Channel(runtime_context.channel),
        ),
        context_role_resolver=lambda runtime_context: runtime_context.role,
        context_channel_resolver=lambda runtime_context: runtime_context.channel,
        sections=(
            PromptRuntimeSection(
                key="route_constraints",
                layer_name="l4_route_constraints",
                outer_tag="l4_route_constraints",
                inner_tag="route_constraints",
                resolve_items=lambda reference, runtime_context: {
                    "prompt_id": reference.prompt_id,
                    "role": runtime_context.role,
                    "channel": runtime_context.channel,
                    "module_hint": reference.module_hint,
                    "supported_contexts": ",".join(
                        f"{role}:{channel}" for role, channel in reference.supported_contexts
                    ),
                    "allowed_actions": ",".join(runtime_context.allowed_actions),
                    "route_policy": "finance_desktop_only",
                },
            ),
            PromptRuntimeSection(
                key="runtime_context",
                layer_name="l8_runtime_context",
                outer_tag="l8_runtime_context",
                inner_tag="runtime_context",
                resolve_items=_runtime_context_items,
            ),
            PromptRuntimeSection(
                key="task_verification",
                layer_name="l9_task_verification",
                outer_tag="l9_task_verification",
                inner_tag="task_verification",
                resolve_items=lambda _reference, runtime_context: {
                    "task_state": runtime_context.task_state,
                    "verification_status": runtime_context.verification_status,
                },
            ),
        ),
    )


def _runtime_context_items(
    _reference: object,
    runtime_context: _NonOcrRuntimeContext,
) -> dict[str, str]:
    items = {
        "company_id": runtime_context.company_id,
        "locale": runtime_context.locale,
    }
    if runtime_context.channel == Channel.DESKTOP.value:
        items["desktop_surface"] = runtime_context.desktop_surface or "null"
        return items
    items["team_bot_mode"] = runtime_context.team_bot_mode or "null"
    return items


def _resolve_prompt_reference(expectation: PromptExpectation) -> PromptReference:
    return _build_prompt_runtime_builder(_manifest_path(expectation)).resolve_prompt_reference(
        expectation["prompt_id"]
    )


def _manifest_path(expectation: PromptExpectation) -> Path:
    return REPO_ROOT / expectation["manifest_path"]


def _module_hint_for_route_prompt_id(
    prompt_id: str,
    expectations: Mapping[str, PromptExpectation],
) -> str:
    if prompt_id in expectations:
        return expectations[prompt_id]["module_hint"]
    return prompt_id.split(".", maxsplit=1)[0]


def _expected_layers(fixture: Mapping[str, object]) -> dict[str, list[str]]:
    fixture_path = _fixture_path(fixture)
    return _string_list_mapping_field(fixture, "expected_layers", fixture_path=fixture_path)


def _expected_layers_for_prompt(
    fixture: Mapping[str, object],
    prompt_id: str,
) -> dict[str, list[str]]:
    if prompt_id == _APPROVAL_INTAKE_PROMPT_ID:
        return _string_list_mapping_field(
            fixture,
            "approval_intake_expected_layers",
            fixture_path=_fixture_path(fixture),
        )
    return _expected_layers(fixture)


def _forbidden_layer_keywords(fixture: Mapping[str, object]) -> dict[str, list[str]]:
    fixture_path = _fixture_path(fixture)
    return _string_list_mapping_field(
        fixture,
        "forbidden_layer_keywords",
        fixture_path=fixture_path,
        allow_missing=True,
    )


def _forbidden_layer_keywords_for_prompt(
    fixture: Mapping[str, object],
    prompt_id: str,
) -> dict[str, list[str]]:
    if prompt_id == _APPROVAL_INTAKE_PROMPT_ID:
        return _string_list_mapping_field(
            fixture,
            "approval_intake_forbidden_layer_keywords",
            fixture_path=_fixture_path(fixture),
            allow_missing=True,
        )
    return _forbidden_layer_keywords(fixture)


def _expectation_by_prompt_id(
    fixture: Mapping[str, object],
    prompt_id: str,
) -> Mapping[str, object]:
    for expectation in _prompt_body_expectation_items(fixture):
        if _string_field(expectation, "prompt_id") == prompt_id:
            return expectation
    raise ValueError(f"{_fixture_path(fixture)}: missing expectation for prompt_id {prompt_id}")


def _prompt_body_expectation_items(
    body_fixture: Mapping[str, object],
) -> list[Mapping[str, object]]:
    return _expectation_items(body_fixture, "approval_intake_expectations")


def _expectation_items(
    fixture: Mapping[str, object],
    approval_field_name: str,
) -> list[Mapping[str, object]]:
    return [
        *_mapping_list_field(fixture, "expectations"),
        *_mapping_list_field(
            fixture,
            approval_field_name,
            allow_missing=True,
        ),
    ]


def _assert_same_prompt_id_set(
    *,
    label: str,
    fixture: Mapping[str, object],
    expected_prompt_ids: set[str],
    actual_prompt_ids: set[str],
) -> None:
    if expected_prompt_ids != actual_prompt_ids:
        raise ValueError(
            f"{_fixture_path(fixture)}: {label} prompt_ids mismatch "
            f"expected={sorted(expected_prompt_ids)} actual={sorted(actual_prompt_ids)}"
        )


def _validate_generated_samples(samples: Sequence[NonOcrPromptBenchmarkSample]) -> None:
    sample_ids: set[str] = set()
    for sample in samples:
        _assert_unique_sample_id(sample_ids, sample["sample_id"], "<generated>")


def _assert_unique_sample_id(sample_ids: set[str], sample_id: str, fixture_path: str) -> None:
    if sample_id in sample_ids:
        raise ValueError(f"{fixture_path}: duplicate sample_id: {sample_id}")
    sample_ids.add(sample_id)


def _sample_id(prompt_id: str, case_kind: str) -> str:
    return f"non_ocr_{prompt_id.replace('.', '_')}_{case_kind}"


def _append_expected_actual_mismatch(
    mismatches: list[str],
    *,
    field_name: str,
    expected: str,
    actual: str,
) -> None:
    if expected != actual:
        mismatches.append(f'{field_name}(expected="{expected}" actual="{actual}")')


def _load_fixture_file(path: Path) -> dict[str, object]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path}: invalid JSON fixture: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"{path}: non-OCR prompt benchmark fixture must be a JSON object")

    fixture = cast(dict[str, object], payload)
    fixture["_fixture_path"] = str(path)
    return fixture


def _fixture_by_case(
    fixtures: Sequence[Mapping[str, object]],
    case_kind: str,
) -> Mapping[str, object]:
    for fixture in fixtures:
        if fixture.get("case_kind") == case_kind:
            return fixture
    raise ValueError(f"missing non-OCR prompt benchmark fixture case_kind: {case_kind}")


def _mapping_field(
    payload: Mapping[str, object],
    field_name: str,
    *,
    fixture_path: str | None = None,
) -> Mapping[str, object]:
    value = payload.get(field_name)
    if not isinstance(value, Mapping):
        raise ValueError(_field_error(field_name, "must be an object", fixture_path))
    return cast(Mapping[str, object], value)


def _mapping_list_field(
    payload: Mapping[str, object],
    field_name: str,
    *,
    fixture_path: str | None = None,
    allow_missing: bool = False,
) -> list[Mapping[str, object]]:
    value = payload.get(field_name)
    if value is None and allow_missing:
        return []
    if not isinstance(value, list) or not all(isinstance(item, Mapping) for item in value):
        raise ValueError(_field_error(field_name, "must be an object list", fixture_path))
    return [cast(Mapping[str, object], item) for item in value]


def _string_field(
    payload: Mapping[str, object],
    field_name: str,
    *,
    fixture_path: str | None = None,
) -> str:
    value = payload.get(field_name)
    if not isinstance(value, str) or not value:
        raise ValueError(_field_error(field_name, "must be a non-empty string", fixture_path))
    return value


def _provider_mode_field(
    payload: Mapping[str, object],
    *,
    fixture_path: str | None = None,
) -> str:
    value = payload.get("provider_mode")
    if value is None:
        return "fake"
    if not isinstance(value, str) or not value.strip():
        raise ValueError(_field_error("provider_mode", "must be a non-empty string", fixture_path))
    # AI 编辑注释：benchmark 默认 fake，以免离线 prompt 回归误触外部模型；
    # live 样本只能作为显式元数据出现在报告里，由 pytest.mark.live 另行隔离。
    return value.strip().lower()


def _string_list_field(
    payload: Mapping[str, object],
    field_name: str,
    *,
    fixture_path: str | None = None,
) -> list[str]:
    value = payload.get(field_name)
    if not isinstance(value, list) or not value or not all(
        isinstance(item, str) and item for item in value
    ):
        raise ValueError(
            _field_error(field_name, "must be a non-empty string list", fixture_path)
        )
    return cast(list[str], value)


def _string_list_mapping_field(
    payload: Mapping[str, object],
    field_name: str,
    *,
    fixture_path: str | None = None,
    allow_missing: bool = False,
) -> dict[str, list[str]]:
    raw_mapping = payload.get(field_name)
    if raw_mapping is None and allow_missing:
        return {}
    if not isinstance(raw_mapping, Mapping):
        raise ValueError(_field_error(field_name, "must be an object", fixture_path))
    result: dict[str, list[str]] = {}
    for key, value in raw_mapping.items():
        if not isinstance(key, str) or not key:
            raise ValueError(_field_error(field_name, "keys must be strings", fixture_path))
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise ValueError(
                _field_error(f"{field_name}.{key}", "must be a string list", fixture_path)
            )
        result[key] = cast(list[str], value)
    return result


def _fixture_path(fixture: Mapping[str, object]) -> str:
    fixture_path = fixture.get("_fixture_path")
    return str(fixture_path) if fixture_path is not None else "<memory>"


def _format_counts(counts: Mapping[str, int]) -> str:
    if not counts:
        return "-"
    return ",".join(f"{key}:{value}" for key, value in counts.items())


def _approval_intake_route_stats(
    samples: Sequence[NonOcrPromptBenchmarkSample],
) -> dict[str, object]:
    locale_sets: dict[str, set[str]] = {route: set() for route in _APPROVAL_INTAKE_ROUTES}
    sample_count: Counter[str] = Counter()
    hit: Counter[str] = Counter()
    miss: Counter[str] = Counter()
    false_positive: Counter[str] = Counter()
    true_negative: Counter[str] = Counter()
    confusion_matrix: dict[str, dict[str, int]] = {}
    for sample in samples:
        if sample.get("route_group") != _APPROVAL_INTAKE_MODULE_HINT:
            continue
        target_route = sample["target_route"]
        expected_route = sample["expected_route"]
        actual_route = sample["actual_route"]
        polarity = sample["route_polarity"]
        sample_count[target_route] += 1
        locale_sets[target_route].add(sample["locale"])
        confusion_matrix.setdefault(expected_route, {})
        confusion_matrix[expected_route][actual_route] = (
            confusion_matrix[expected_route].get(actual_route, 0) + 1
        )
        if polarity == "positive":
            if expected_route == actual_route:
                hit[target_route] += 1
            else:
                miss[target_route] += 1
            continue
        if actual_route == target_route:
            false_positive[target_route] += 1
        else:
            true_negative[target_route] += 1
    return {
        "routes": {
            route: {
                "sample_count": sample_count[route],
                "hit": hit[route],
                "miss": miss[route],
                "false_positive": false_positive[route],
                "true_negative": true_negative[route],
                "locales": sorted(locale_sets[route]),
            }
            for route in _APPROVAL_INTAKE_ROUTES
        },
        "confusion_matrix": {
            expected_route: dict(sorted(actuals.items()))
            for expected_route, actuals in sorted(confusion_matrix.items())
            if actuals
        },
        "oracle_note": (
            "approval_intake actual_route is a fixture oracle, not model output; "
            "does_not_prove includes model_route_classifier_accuracy."
        ),
    }


def _format_approval_intake_route_stats(stats: dict[str, object]) -> str:
    return "approval_intake:" + "|".join(
        f"{route}(sample_count={route_stats['sample_count']},"
        f"hit={route_stats['hit']},miss={route_stats['miss']},"
        f"false_positive={route_stats['false_positive']},"
        f"true_negative={route_stats['true_negative']})"
        for route, route_stats in sorted(cast(Mapping[str, Mapping[str, object]], stats["routes"]).items())  # noqa: E501
    )


def _field_error(
    field_name: str,
    message: str,
    fixture_path: str | None,
) -> str:
    prefix = f"{fixture_path}: " if fixture_path is not None else ""
    return f"{prefix}{field_name} {message}"
