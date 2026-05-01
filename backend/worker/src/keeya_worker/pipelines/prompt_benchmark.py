from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Literal, TypedDict, cast

from keeya_api.application.ocr_runtime import (
    build_bank_statement_runtime_context,
    build_ocr_runtime_context,
)
from keeya_api.infra.ocr_prompt_reference import (
    OcrPromptReferenceError,
    resolve_ocr_prompt_reference,
    resolve_ocr_prompt_runtime,
)
from keeya_contracts.shared import OcrRuntimeContextContract

OCR_PROMPT_BENCHMARK_SUITE = "ocr_prompt_benchmark"
_CASE_KIND_REFERENCE_METADATA = "reference_metadata"
_CASE_KIND_PROMPT_BODY_KEYWORDS = "prompt_body_keywords"
_CASE_KIND_RUNTIME_LAYERS = "runtime_layers"
_CASE_KIND_INVALID_CONTEXT_GUARD = "invalid_context_guard"
_SUPPORTED_CASE_KINDS = {
    _CASE_KIND_REFERENCE_METADATA,
    _CASE_KIND_PROMPT_BODY_KEYWORDS,
    _CASE_KIND_RUNTIME_LAYERS,
    _CASE_KIND_INVALID_CONTEXT_GUARD,
}
_GUARD_TARGET_REFERENCE = "resolve_ocr_prompt_reference"
_GUARD_TARGET_RUNTIME = "resolve_ocr_prompt_runtime"
_GUARD_TARGET_CONTEXT_BUILDER = "build_ocr_runtime_context"
_GUARD_TARGET_BANK_STATEMENT_CONTEXT_BUILDER = "build_bank_statement_runtime_context"
_SUPPORTED_GUARD_TARGETS = {
    _GUARD_TARGET_REFERENCE,
    _GUARD_TARGET_RUNTIME,
    _GUARD_TARGET_CONTEXT_BUILDER,
    _GUARD_TARGET_BANK_STATEMENT_CONTEXT_BUILDER,
}


class OcrPromptBenchmarkSample(TypedDict):
    sample_id: str
    prompt_id: str
    role: str
    channel: str
    case_kind: str
    passed: bool
    blocks_release: bool
    failure_reason: str
    mismatches: list[str]


class OcrPromptBenchmarkReport(TypedDict):
    suite: str
    total_samples: int
    passed_samples: int
    failed_samples: int
    prompt_cr: float
    blocks_release: bool
    release_blocking_reasons: list[str]
    case_kind_counts: dict[str, int]
    prompt_counts: dict[str, int]
    failing_sample_ids: list[str]
    samples: list[OcrPromptBenchmarkSample]


class OcrPromptBenchmarkRunnerResult(TypedDict):
    exit_code: int
    fixture_dir: str
    output_dir: str
    summary_path: str
    text_report_path: str
    report: OcrPromptBenchmarkReport
    samples: list[OcrPromptBenchmarkSample]


def run_ocr_prompt_benchmark_fixture_dir(
    fixture_dir: Path,
    *,
    output_dir: Path,
) -> OcrPromptBenchmarkRunnerResult:
    resolved_fixture_dir = fixture_dir.resolve()
    resolved_output_dir = output_dir.resolve()
    fixtures = load_ocr_prompt_benchmark_fixtures(resolved_fixture_dir)
    suite_result = run_ocr_prompt_benchmark_suite(fixtures)

    resolved_output_dir.mkdir(parents=True, exist_ok=True)
    summary_path = resolved_output_dir / "ocr_prompt_benchmark_summary.json"
    text_report_path = resolved_output_dir / "ocr_prompt_benchmark_report.txt"
    summary_path.write_text(
        json.dumps(suite_result, ensure_ascii=True, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    text_report_path.write_text(
        render_ocr_prompt_benchmark_report(suite_result) + "\n",
        encoding="utf-8",
    )
    return {
        # 退出码 1 只表示“合法 fixture 对生产行为的回归断言失败”；
        # fixture 自身不合法的情况必须在加载阶段抛 ValueError，由 CLI 转成退出码 2，
        # 这样调用方才能区分“代码退化”和“基准输入损坏”两种完全不同的处理路径。
        "exit_code": 1 if suite_result["failed_samples"] > 0 else 0,
        "fixture_dir": str(resolved_fixture_dir),
        "output_dir": str(resolved_output_dir),
        "summary_path": str(summary_path),
        "text_report_path": str(text_report_path),
        "report": suite_result,
        "samples": suite_result["samples"],
    }


def load_ocr_prompt_benchmark_fixtures(fixture_dir: Path) -> list[dict[str, object]]:
    paths = sorted(fixture_dir.rglob("*.json"))
    if not paths:
        raise ValueError(f"No OCR prompt benchmark fixtures found in {fixture_dir}")

    fixtures = [_load_fixture_file(path) for path in paths]
    _validate_fixture_collection(fixtures)
    return fixtures


def run_ocr_prompt_benchmark_suite(
    fixtures: Sequence[Mapping[str, object]],
) -> OcrPromptBenchmarkReport:
    samples = [
        run_ocr_prompt_benchmark_sample(fixture)
        for fixture in fixtures
    ]
    return build_ocr_prompt_benchmark_report(samples)


def run_ocr_prompt_benchmark_sample(
    fixture: Mapping[str, object],
) -> OcrPromptBenchmarkSample:
    case_kind = _string_field(fixture, "case_kind")
    sample_id = _string_field(fixture, "sample_id")
    prompt_id = _string_field(fixture, "prompt_id")
    role = _string_field(fixture, "role")
    channel = _string_field(fixture, "channel")
    mismatches: list[str] = []
    failure_reason = ""

    try:
        if case_kind == _CASE_KIND_REFERENCE_METADATA:
            mismatches = _run_reference_metadata_case(fixture)
            failure_reason = "reference metadata mismatch"
        elif case_kind == _CASE_KIND_PROMPT_BODY_KEYWORDS:
            mismatches = _run_prompt_body_keywords_case(fixture)
            failure_reason = "missing prompt body keywords"
        elif case_kind == _CASE_KIND_RUNTIME_LAYERS:
            mismatches = _run_runtime_layers_case(fixture)
            failure_reason = "runtime layer mismatch"
        elif case_kind == _CASE_KIND_INVALID_CONTEXT_GUARD:
            mismatches = _run_invalid_context_guard_case(fixture)
            failure_reason = "invalid context guard mismatch"
        else:  # pragma: no cover - collection validation already blocks this
            raise ValueError(f"Unsupported OCR prompt benchmark case_kind: {case_kind}")
    except Exception as exc:
        # 执行阶段遇到未预期异常时，说明“合法 fixture 驱动生产入口”本身发生了退化。
        # 这里不能把它升级成退出码 2，因为 fixture 已通过预校验；应当把异常沉淀为 regression 证据，
        # 让报告里保留 sample_id、case_kind 与异常文本，供 reviewer 精确定位到哪条生产路径坏了。
        mismatches = [f'unexpected_exception(type="{type(exc).__name__}" message="{exc}")']
        failure_reason = "unexpected benchmark execution exception"

    passed = len(mismatches) == 0
    return {
        "sample_id": sample_id,
        "prompt_id": prompt_id,
        "role": role,
        "channel": channel,
        "case_kind": case_kind,
        "passed": passed,
        # 报告显式输出 blocks_release，不是因为 suite 里存在“非阻断失败”，
        # 而是为了让外部脚本和 reviewer 无需再推导“这条失败是否应该阻断发布”。
        # 只要合法 fixture 和生产行为不一致，就应该视为阻断项。
        "blocks_release": not passed,
        "failure_reason": "" if passed else failure_reason,
        "mismatches": mismatches,
    }


def build_ocr_prompt_benchmark_report(
    samples: Sequence[OcrPromptBenchmarkSample],
) -> OcrPromptBenchmarkReport:
    case_kind_counts = Counter(sample["case_kind"] for sample in samples)
    prompt_counts = Counter(sample["prompt_id"] for sample in samples)
    failing_sample_ids = [sample["sample_id"] for sample in samples if not sample["passed"]]
    passed_samples = sum(1 for sample in samples if sample["passed"])
    total_samples = len(samples)
    return {
        "suite": OCR_PROMPT_BENCHMARK_SUITE,
        "total_samples": total_samples,
        "passed_samples": passed_samples,
        "failed_samples": sum(1 for sample in samples if not sample["passed"]),
        # Prompt-CR 直接从离线 prompt benchmark 的合法 fixture 推导。
        # 不依赖在线 telemetry，这样 telemetry 空数据不会掩盖 prompt 回归。
        "prompt_cr": _completion_rate(
            passed_samples=passed_samples,
            total_samples=total_samples,
        ),
        "blocks_release": bool(failing_sample_ids),
        "release_blocking_reasons": failing_sample_ids,
        "case_kind_counts": dict(sorted(case_kind_counts.items())),
        "prompt_counts": dict(sorted(prompt_counts.items())),
        "failing_sample_ids": failing_sample_ids,
        "samples": list(samples),
    }


def render_ocr_prompt_benchmark_report(
    report: OcrPromptBenchmarkReport,
) -> str:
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
        "prompt_counts=" + _format_counts(report["prompt_counts"]),
    ]
    for sample in report["samples"]:
        lines.append(
            " ".join(
                (
                    f"sample_id={sample['sample_id']}",
                    f"prompt_id={sample['prompt_id']}",
                    f"case_kind={sample['case_kind']}",
                    f"role={sample['role']}",
                    f"channel={sample['channel']}",
                    f"passed={str(sample['passed']).lower()}",
                    f"blocks_release={str(sample['blocks_release']).lower()}",
                    "failure_reason="
                    + (sample["failure_reason"] if sample["failure_reason"] else "-"),
                    "mismatches="
                    + ("|".join(sample["mismatches"]) if sample["mismatches"] else "-"),
                )
            )
        )
    return "\n".join(lines)


def _completion_rate(*, passed_samples: int, total_samples: int) -> float:
    if total_samples <= 0:
        return 0.0
    return passed_samples / total_samples


def _run_reference_metadata_case(fixture: Mapping[str, object]) -> list[str]:
    expected_reference = _mapping_field(fixture, "expected_reference")
    prompt_reference = resolve_ocr_prompt_reference(
        _string_field(fixture, "prompt_id"),
        role=_string_field(fixture, "role"),
        channel=_string_field(fixture, "channel"),
    )
    mismatches: list[str] = []
    _append_expected_actual_mismatch(
        mismatches,
        field_name="prompt_version",
        expected=_string_field(expected_reference, "prompt_version"),
        actual=prompt_reference.prompt_version,
    )
    _append_expected_actual_mismatch(
        mismatches,
        field_name="prompt_path",
        expected=_string_field(expected_reference, "prompt_path"),
        actual=prompt_reference.path,
    )
    _append_expected_actual_mismatch(
        mismatches,
        field_name="module_hint",
        expected=_string_field(expected_reference, "module_hint"),
        actual=prompt_reference.module_hint,
    )
    expected_supported_contexts = sorted(
        _string_list_field(expected_reference, "supported_contexts")
    )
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


def _run_prompt_body_keywords_case(fixture: Mapping[str, object]) -> list[str]:
    prompt_reference = resolve_ocr_prompt_reference(
        _string_field(fixture, "prompt_id"),
        role=_string_field(fixture, "role"),
        channel=_string_field(fixture, "channel"),
    )
    prompt_text = prompt_reference.prompt_text
    return [
        f'prompt_body_keywords missing="{keyword}"'
        for keyword in _string_list_field(fixture, "expected_keywords")
        if keyword not in prompt_text
    ]


def _run_runtime_layers_case(fixture: Mapping[str, object]) -> list[str]:
    runtime_context = _build_runtime_context_for_fixture(fixture)
    prompt_runtime = resolve_ocr_prompt_runtime(
        _string_field(fixture, "prompt_id"),
        runtime_context=runtime_context,
    )
    expected_layers = _mapping_field(fixture, "expected_layers")
    mismatches: list[str] = []
    for layer_name, expected_keywords in expected_layers.items():
        if not isinstance(expected_keywords, list) or not all(
            isinstance(keyword, str) for keyword in expected_keywords
        ):
            raise ValueError(
                "expected_layers values must be string lists for OCR prompt benchmark"
            )
        actual_layer = prompt_runtime.layers.get(str(layer_name))
        if actual_layer is None:
            mismatches.append(f'layer_missing(name="{layer_name}")')
            continue
        for keyword in cast(list[str], expected_keywords):
            if keyword not in actual_layer:
                mismatches.append(f'{layer_name} missing="{keyword}"')
    for keyword in _string_list_field(fixture, "expected_assembled_keywords"):
        if keyword not in prompt_runtime.assembled_prompt:
            mismatches.append(f'assembled_prompt missing="{keyword}"')
    return mismatches


def _run_invalid_context_guard_case(fixture: Mapping[str, object]) -> list[str]:
    expected_exception_type = _string_field(fixture, "expected_exception_type")
    expected_message_fragment = _string_field(fixture, "expected_message_fragment")
    guard_target = _string_field(fixture, "guard_target")
    try:
        if guard_target == _GUARD_TARGET_REFERENCE:
            resolve_ocr_prompt_reference(
                _string_field(fixture, "prompt_id"),
                role=_string_field(fixture, "role"),
                channel=_string_field(fixture, "channel"),
            )
        elif guard_target in {
            _GUARD_TARGET_CONTEXT_BUILDER,
            _GUARD_TARGET_BANK_STATEMENT_CONTEXT_BUILDER,
        }:
            _build_runtime_context_for_fixture(fixture)
        elif guard_target == _GUARD_TARGET_RUNTIME:
            runtime_context = _build_runtime_context_for_fixture(fixture)
            overridden_context = _apply_runtime_overrides(
                runtime_context,
                _mapping_field(fixture, "runtime_overrides"),
            )
            resolve_ocr_prompt_runtime(
                _string_field(fixture, "prompt_id"),
                runtime_context=overridden_context,
            )
        else:  # pragma: no cover - collection validation already blocks this
            raise ValueError(f"Unsupported OCR prompt benchmark guard_target: {guard_target}")
    except Exception as exc:  # noqa: BLE001 - benchmark must inspect concrete exception types
        mismatches: list[str] = []
        actual_type = type(exc).__name__
        if actual_type != expected_exception_type:
            mismatches.append(
                'exception_type('
                f'expected="{expected_exception_type}" actual="{actual_type}"'
                ")"
            )
        actual_message = str(exc)
        if expected_message_fragment not in actual_message:
            mismatches.append(
                'exception_message('
                f'expected_fragment="{expected_message_fragment}" '
                f'actual="{actual_message}"'
                ")"
            )
        return mismatches
    return [
        'exception_type('
        f'expected="{expected_exception_type}" actual="no_exception"'
        ")"
    ]


def _load_fixture_file(path: Path) -> dict[str, object]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path}: invalid JSON fixture: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"{path}: OCR prompt benchmark fixture must be a JSON object")

    fixture = cast(dict[str, object], payload)
    fixture["_fixture_path"] = str(path)
    return fixture


def _validate_fixture_collection(fixtures: Sequence[Mapping[str, object]]) -> None:
    sample_ids: set[str] = set()
    semantic_keys: set[tuple[str, str, str, str]] = set()
    for fixture in fixtures:
        fixture_path = _fixture_path(fixture)
        sample_id = _string_field(fixture, "sample_id", fixture_path=fixture_path)
        if sample_id in sample_ids:
            raise ValueError(f"{fixture_path}: duplicate sample_id: {sample_id}")
        sample_ids.add(sample_id)

        prompt_id = _string_field(fixture, "prompt_id", fixture_path=fixture_path)
        role = _string_field(fixture, "role", fixture_path=fixture_path)
        channel = _string_field(fixture, "channel", fixture_path=fixture_path)
        case_kind = _string_field(fixture, "case_kind", fixture_path=fixture_path)
        if case_kind not in _SUPPORTED_CASE_KINDS:
            raise ValueError(
                f"{fixture_path}: unsupported case_kind {case_kind!r} for OCR prompt benchmark"
            )

        semantic_key = (prompt_id, role, channel, case_kind)
        if semantic_key in semantic_keys:
            raise ValueError(
                f"{fixture_path}: duplicate semantic key {prompt_id}/{role}/{channel}/{case_kind}"
            )
        semantic_keys.add(semantic_key)

        # 这里用生产 reference resolver 预校验 prompt_id 是否存在，
        # 避免 benchmark 自己去解析 manifest 复制一套真相源。
        # 一旦 prompt_id 在生产入口中都无法解析，就应归类为 fixture 输入错误并返回退出码 2。
        try:
            resolve_ocr_prompt_reference(prompt_id)
        except OcrPromptReferenceError as exc:
            raise ValueError(f"{fixture_path}: invalid prompt_id {prompt_id!r}: {exc}") from exc

        _validate_case_specific_fields(fixture, fixture_path=fixture_path)


def _validate_case_specific_fields(
    fixture: Mapping[str, object],
    *,
    fixture_path: str,
) -> None:
    case_kind = _string_field(fixture, "case_kind", fixture_path=fixture_path)
    if case_kind == _CASE_KIND_REFERENCE_METADATA:
        expected_reference = _mapping_field(
            fixture,
            "expected_reference",
            fixture_path=fixture_path,
        )
        _string_field(expected_reference, "prompt_version", fixture_path=fixture_path)
        _string_field(expected_reference, "prompt_path", fixture_path=fixture_path)
        _string_field(expected_reference, "module_hint", fixture_path=fixture_path)
        _string_list_field(expected_reference, "supported_contexts", fixture_path=fixture_path)
        return
    if case_kind == _CASE_KIND_PROMPT_BODY_KEYWORDS:
        _string_list_field(fixture, "expected_keywords", fixture_path=fixture_path)
        return
    if case_kind == _CASE_KIND_RUNTIME_LAYERS:
        _validate_runtime_context_mapping(fixture, fixture_path=fixture_path)
        expected_layers = _mapping_field(fixture, "expected_layers", fixture_path=fixture_path)
        if not expected_layers:
            raise ValueError(f"{fixture_path}: expected_layers must not be empty")
        for layer_name, keywords in expected_layers.items():
            if not isinstance(layer_name, str) or not layer_name:
                raise ValueError(f"{fixture_path}: expected_layers keys must be non-empty strings")
            if not isinstance(keywords, list) or not keywords or not all(
                isinstance(keyword, str) and keyword for keyword in keywords
            ):
                raise ValueError(
                    f"{fixture_path}: expected_layers[{layer_name!r}] must be "
                    "a non-empty string list"
                )
        _string_list_field(fixture, "expected_assembled_keywords", fixture_path=fixture_path)
        return
    if case_kind == _CASE_KIND_INVALID_CONTEXT_GUARD:
        guard_target = _string_field(fixture, "guard_target", fixture_path=fixture_path)
        if guard_target not in _SUPPORTED_GUARD_TARGETS:
            raise ValueError(
                f"{fixture_path}: unsupported guard_target {guard_target!r} "
                "for OCR prompt benchmark"
            )
        _string_field(fixture, "expected_exception_type", fixture_path=fixture_path)
        _string_field(fixture, "expected_message_fragment", fixture_path=fixture_path)
        if guard_target in {
            _GUARD_TARGET_CONTEXT_BUILDER,
            _GUARD_TARGET_BANK_STATEMENT_CONTEXT_BUILDER,
            _GUARD_TARGET_RUNTIME,
        }:
            _validate_runtime_context_mapping(fixture, fixture_path=fixture_path)
        if guard_target == _GUARD_TARGET_RUNTIME:
            runtime_overrides = _mapping_field(
                fixture,
                "runtime_overrides",
                fixture_path=fixture_path,
            )
            if not runtime_overrides:
                raise ValueError(f"{fixture_path}: runtime_overrides must not be empty")
        return


def _build_runtime_context_for_fixture(
    fixture: Mapping[str, object],
) -> OcrRuntimeContextContract:
    runtime_context = _mapping_field(fixture, "runtime_context")
    operation = runtime_context.get("operation")
    prompt_id = _string_field(fixture, "prompt_id")
    actor_id = _string_field(runtime_context, "actor_id")
    role = _string_field(fixture, "role")
    channel = _string_field(fixture, "channel")
    source_channel = _string_field(runtime_context, "source_channel")
    locale = _string_field(runtime_context, "locale")
    company_id = _string_field(runtime_context, "company_id")

    # 这里必须按 prompt_id 切到生产里真实使用的 runtime builder。
    # `ocr.parse_bank_statement` 不是普通 OCR intake，它依赖 bank statement 专用 builder
    # 去执行 `source_channel=desktop` 这条更严格的守卫；如果 benchmark 继续统一走
    # `build_ocr_runtime_context()`，就会把真实生产会拦下的非法 `source_channel` 样本误判为通过。
    if prompt_id == "ocr.parse_bank_statement":
        return build_bank_statement_runtime_context(
            actor_id=actor_id,
            role=role,
            channel=channel,
            source_channel=source_channel,
            locale=locale,
            company_id=company_id,
            operation=cast(
                Literal["parse_bank_statement"],
                operation if operation is not None else "parse_bank_statement",
            ),
        )

    return build_ocr_runtime_context(
        actor_id=actor_id,
        role=role,
        channel=channel,
        source_channel=source_channel,
        locale=locale,
        company_id=company_id,
        operation=cast(
            Literal["parse_invoice_document", "confirm_parsed_fields"],
            operation if operation is not None else "parse_invoice_document",
        ),
    )


def _apply_runtime_overrides(
    runtime_context: OcrRuntimeContextContract,
    runtime_overrides: Mapping[str, object],
) -> OcrRuntimeContextContract:
    # invalid_context_guard 需要构造“先通过生产 builder，再被非法注入破坏”的场景。
    # 这里使用 Pydantic model_copy 只覆盖极少数字段，目的是精确模拟外层错误注入，
    # 而不是在 benchmark 内重新组装一份假的 runtime_context。
    return runtime_context.model_copy(update=dict(runtime_overrides))


def _validate_runtime_context_mapping(
    fixture: Mapping[str, object],
    *,
    fixture_path: str,
) -> None:
    runtime_context = _mapping_field(fixture, "runtime_context", fixture_path=fixture_path)
    _string_field(runtime_context, "actor_id", fixture_path=fixture_path)
    _string_field(runtime_context, "source_channel", fixture_path=fixture_path)
    _string_field(runtime_context, "locale", fixture_path=fixture_path)
    _string_field(runtime_context, "company_id", fixture_path=fixture_path)
    operation = runtime_context.get("operation")
    if operation is not None and operation not in {
        "parse_invoice_document",
        "confirm_parsed_fields",
        "parse_bank_statement",
    }:
        raise ValueError(
            f"{fixture_path}: unsupported runtime_context.operation {operation!r}"
        )


def _append_expected_actual_mismatch(
    mismatches: list[str],
    *,
    field_name: str,
    expected: str,
    actual: str,
) -> None:
    if expected != actual:
        mismatches.append(
            f'{field_name}(expected="{expected}" actual="{actual}")'
        )


def _format_counts(counts: Mapping[str, int]) -> str:
    if not counts:
        return "-"
    return ",".join(f"{key}:{value}" for key, value in counts.items())


def _fixture_path(fixture: Mapping[str, object]) -> str:
    fixture_path = fixture.get("_fixture_path")
    return str(fixture_path) if fixture_path is not None else "<memory>"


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


def _field_error(
    field_name: str,
    message: str,
    fixture_path: str | None,
) -> str:
    prefix = f"{fixture_path}: " if fixture_path is not None else ""
    return f"{prefix}{field_name} {message}"
