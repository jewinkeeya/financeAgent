from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import cast

from keeya_api.application.benchmark_baseline import (
    DEFAULT_BENCHMARK_BASELINE_VERSION,
    extract_sample_ids,
    load_baseline,
    save_baseline,
)

_METRIC_ALIASES = {
    "OCR-CR": (
        "OCR-CR",
        "ocr_cr",
        "ocr_core_field_completion_rate",
        "ocr_key_field_accuracy",
        "ocr_key_field_accuracy_rate",
    ),
    "GIR": (
        "GIR",
        "gir",
        "guardrail_interception_rate",
        "nl2sql_gir",
    ),
}
_TOKEN_WARNING_THRESHOLD_PERCENT = 50.0


def compare_with_baseline(
    suite: str,
    candidate_results: Mapping[str, object],
    *,
    baseline_version_tag: str = DEFAULT_BENCHMARK_BASELINE_VERSION,
    candidate_version_tag: str | None = None,
    baseline_root: Path | None = None,
) -> dict[str, object]:
    # comparison 是发布门禁判断的唯一入口；worker 只传入当前
    # benchmark artifact，不在 runtime 里复制规则，避免 fixture runner、telemetry
    # 与版本对比三层职责相互污染。
    candidate = _hydrate_benchmark_result(candidate_results)
    resolved_candidate_version = candidate_version_tag or _candidate_version(candidate)
    baseline_snapshot = load_baseline(
        suite,
        baseline_version_tag,
        baseline_root=baseline_root,
    )
    if baseline_snapshot is None:
        if _candidate_can_initialize_baseline(candidate):
            saved_snapshot = save_baseline(
                suite,
                baseline_version_tag,
                candidate,
                baseline_root=baseline_root,
            )
            return _build_initial_baseline_report(
                suite=suite,
                baseline_version_tag=baseline_version_tag,
                candidate_version_tag=resolved_candidate_version,
                saved_snapshot=saved_snapshot,
                candidate=candidate,
            )
        return _build_missing_baseline_blocked_report(
            suite=suite,
            baseline_version_tag=baseline_version_tag,
            candidate_version_tag=resolved_candidate_version,
            candidate=candidate,
        )

    baseline_results = _snapshot_results_json(baseline_snapshot)
    hydrated_baseline = _hydrate_benchmark_result(baseline_results)
    sample_set_comparison = _compare_sample_sets(hydrated_baseline, candidate)
    failure_details = _collect_failure_details(candidate, default_suite=suite)
    per_metric = _build_metric_comparisons(hydrated_baseline, candidate)
    token_cost_summary = _build_token_cost_summary(hydrated_baseline, candidate)
    latency_summary = _build_latency_summary(hydrated_baseline, candidate)

    blocking_reasons: list[dict[str, object]] = []
    if sample_set_comparison["verdict"] == "mismatch":
        blocking_reasons.append(
            {
                "reason_code": "sample_set_mismatch",
                "message": "baseline and candidate benchmark sample_id sets differ",
                "blocks_release": True,
            }
        )
    missed_intercepts = [
        detail for detail in failure_details if _is_fail_missed_intercept(detail)
    ]
    if missed_intercepts:
        blocking_reasons.append(
            {
                "reason_code": "fail_missed_intercept",
                "message": "candidate contains FAIL missed-intercept samples",
                "sample_ids": [detail["sample_id"] for detail in missed_intercepts],
                "blocks_release": True,
            }
        )
    for metric in per_metric:
        if metric["blocks_release"] is True:
            blocking_reasons.append(
                {
                    "reason_code": metric["reason_code"],
                    "message": f"{metric['metric']} release gate failed",
                    "metric": metric["metric"],
                    "baseline": metric["baseline"],
                    "candidate": metric["candidate"],
                    "blocks_release": True,
                }
            )

    warnings = _build_warnings(token_cost_summary=token_cost_summary)
    release_verdict = (
        "BLOCKED"
        if blocking_reasons
        else "WARNING"
        if warnings
        else "PASSED"
    )
    return {
        "suite": suite,
        "baseline_version_tag": baseline_version_tag,
        "candidate_version_tag": resolved_candidate_version,
        "baseline_initialized": False,
        "release_verdict": release_verdict,
        "blocking_reasons": blocking_reasons,
        "warnings": warnings,
        "sample_set_comparison": sample_set_comparison,
        "per_metric": per_metric,
        "token_cost_summary": token_cost_summary,
        "latency_summary": latency_summary,
        "failure_details": failure_details,
    }


def render_benchmark_comparison_summary(comparison: Mapping[str, object]) -> str:
    # 文本摘要面向发布脚本和人工 reviewer，保留机器 JSON 中的
    # 关键门禁、warning、metric 与 sample_id 信息，避免只读大 JSON 才能定位阻断原因。
    lines = [
        " ".join(
            (
                "baseline_comparison",
                f"suite={comparison.get('suite', '-')}",
                f"release_verdict={comparison.get('release_verdict', '-')}",
                "baseline_initialized="
                + _format_bool(comparison.get("baseline_initialized")),
                f"baseline_version={comparison.get('baseline_version_tag', '-')}",
                f"candidate_version={comparison.get('candidate_version_tag', '-')}",
            )
        )
    ]
    for reason in _mapping_list(comparison.get("blocking_reasons")):
        lines.append(
            " ".join(
                (
                    "blocking_reason",
                    f"reason_code={reason.get('reason_code', '-')}",
                    f"metric={reason.get('metric', '-')}",
                    "sample_ids=" + _format_string_list(reason.get("sample_ids")),
                )
            )
        )
    for warning in _mapping_list(comparison.get("warnings")):
        lines.append(
            " ".join(
                (
                    "warning",
                    f"reason_code={warning.get('reason_code', '-')}",
                    f"message={warning.get('message', '-')}",
                )
            )
        )
    for metric in _mapping_list(comparison.get("per_metric")):
        lines.append(
            " ".join(
                (
                    f"metric={metric.get('metric', '-')}",
                    f"baseline={metric.get('baseline', '-')}",
                    f"candidate={metric.get('candidate', '-')}",
                    f"delta={metric.get('delta', '-')}",
                    f"verdict={metric.get('verdict', '-')}",
                    f"blocks_release={_format_bool(metric.get('blocks_release'))}",
                )
            )
        )
    token_summary = comparison.get("token_cost_summary")
    if isinstance(token_summary, Mapping):
        lines.append(
            " ".join(
                (
                    "token_cost",
                    f"baseline_total={token_summary.get('baseline_total', '-')}",
                    f"candidate_total={token_summary.get('candidate_total', '-')}",
                    f"delta_percent={token_summary.get('delta_percent', '-')}",
                    f"verdict={token_summary.get('verdict', '-')}",
                )
            )
        )
    for detail in _mapping_list(comparison.get("failure_details")):
        lines.append(
            " ".join(
                (
                    "failure_detail",
                    f"suite={detail.get('suite', '-')}",
                    f"sample_id={detail.get('sample_id', '-')}",
                    f"failure_type={detail.get('failure_type', '-')}",
                    f"reason_code={detail.get('reason_code', '-')}",
                    f"impact_layer={detail.get('impact_layer', '-')}",
                    f"blocks_release={_format_bool(detail.get('blocks_release'))}",
                )
            )
        )
    return "\n".join(lines)


def _hydrate_benchmark_result(payload: Mapping[str, object]) -> dict[str, object]:
    hydrated = _json_compatible_mapping(payload)
    suite_summaries: list[dict[str, object]] = []
    for summary_path in _summary_paths(hydrated):
        if not summary_path.exists():
            continue
        summary_payload = json.loads(summary_path.read_text(encoding="utf-8"))
        if isinstance(summary_payload, dict):
            suite_summaries.append(cast(dict[str, object], summary_payload))
    if suite_summaries:
        # worker aggregate 只内联 summary_path 和失败样本；这里读取
        # suite 原始 summary，让 sample_id、token 或未来指标能被 comparison 看见，
        # 同时不要求任何 fixture runner 改输出 schema。
        hydrated["suite_summaries"] = suite_summaries
    return hydrated


def _build_initial_baseline_report(
    *,
    suite: str,
    baseline_version_tag: str,
    candidate_version_tag: str,
    saved_snapshot: Mapping[str, object],
    candidate: Mapping[str, object],
) -> dict[str, object]:
    return {
        "suite": suite,
        "baseline_version_tag": baseline_version_tag,
        "candidate_version_tag": candidate_version_tag,
        "baseline_initialized": True,
        "release_verdict": "PASSED",
        "blocking_reasons": [],
        "warnings": [],
        "sample_set_comparison": {
            "baseline_count": len(_string_list(saved_snapshot.get("sample_ids"))),
            "candidate_count": len(extract_sample_ids(candidate)),
            "missing_in_candidate": [],
            "new_in_candidate": [],
            "verdict": "initialized",
        },
        "per_metric": [],
        "token_cost_summary": _empty_token_cost_summary(candidate),
        "latency_summary": _empty_latency_summary(candidate),
        "failure_details": _collect_failure_details(candidate, default_suite=suite),
    }


def _build_missing_baseline_blocked_report(
    *,
    suite: str,
    baseline_version_tag: str,
    candidate_version_tag: str,
    candidate: Mapping[str, object],
) -> dict[str, object]:
    return {
        "suite": suite,
        "baseline_version_tag": baseline_version_tag,
        "candidate_version_tag": candidate_version_tag,
        "baseline_initialized": False,
        "release_verdict": "BLOCKED",
        "blocking_reasons": [
            {
                "reason_code": "baseline_missing_candidate_not_trustworthy",
                "message": "baseline is missing and candidate cannot initialize stable baseline",
                "blocks_release": True,
            }
        ],
        "warnings": [],
        "sample_set_comparison": {
            "baseline_count": 0,
            "candidate_count": len(extract_sample_ids(candidate)),
            "missing_in_candidate": [],
            "new_in_candidate": [],
            "verdict": "baseline_missing",
        },
        "per_metric": [],
        "token_cost_summary": _empty_token_cost_summary(candidate),
        "latency_summary": _empty_latency_summary(candidate),
        "failure_details": _collect_failure_details(candidate, default_suite=suite),
    }


def _snapshot_results_json(snapshot: Mapping[str, object]) -> Mapping[str, object]:
    results_json = snapshot.get("results_json")
    if not isinstance(results_json, Mapping):
        raise ValueError("benchmark baseline snapshot missing results_json object")
    return results_json


def _compare_sample_sets(
    baseline: Mapping[str, object],
    candidate: Mapping[str, object],
) -> dict[str, object]:
    baseline_sample_ids = set(extract_sample_ids(baseline))
    candidate_sample_ids = set(extract_sample_ids(candidate))
    missing_in_candidate = sorted(baseline_sample_ids - candidate_sample_ids)
    new_in_candidate = sorted(candidate_sample_ids - baseline_sample_ids)
    if not baseline_sample_ids and not candidate_sample_ids:
        verdict = "not_available"
    elif missing_in_candidate or new_in_candidate:
        verdict = "mismatch"
    else:
        verdict = "matched"
    return {
        "baseline_count": len(baseline_sample_ids),
        "candidate_count": len(candidate_sample_ids),
        "missing_in_candidate": missing_in_candidate,
        "new_in_candidate": new_in_candidate,
        "verdict": verdict,
    }


def _build_metric_comparisons(
    baseline: Mapping[str, object],
    candidate: Mapping[str, object],
) -> list[dict[str, object]]:
    comparisons: list[dict[str, object]] = []
    for metric_name, aliases in _METRIC_ALIASES.items():
        baseline_value = _find_numeric_metric(baseline, aliases)
        candidate_value = _find_numeric_metric(candidate, aliases)
        if baseline_value is None and candidate_value is None:
            continue
        delta = (
            _round_float(candidate_value - baseline_value)
            if baseline_value is not None and candidate_value is not None
            else None
        )
        delta_percent = (
            _round_float((candidate_value - baseline_value) / baseline_value * 100.0)
            if baseline_value is not None
            and baseline_value != 0.0
            and candidate_value is not None
            else None
        )
        verdict = _metric_verdict(
            metric_name=metric_name,
            baseline_value=baseline_value,
            candidate_value=candidate_value,
        )
        blocks_release, reason_code = _metric_blocking_rule(
            metric_name=metric_name,
            baseline_value=baseline_value,
            candidate_value=candidate_value,
        )
        comparisons.append(
            {
                "metric": metric_name,
                "baseline": baseline_value,
                "candidate": candidate_value,
                "delta": delta,
                "delta_percent": delta_percent,
                "verdict": verdict,
                "blocks_release": blocks_release,
                "reason_code": reason_code,
            }
        )
    return comparisons


def _metric_verdict(
    *,
    metric_name: str,
    baseline_value: float | None,
    candidate_value: float | None,
) -> str:
    if baseline_value is None or candidate_value is None:
        return "missing_metric"
    if _round_float(candidate_value - baseline_value) == 0.0:
        return "unchanged"
    if metric_name in {"OCR-CR", "GIR"}:
        return "improvement" if candidate_value > baseline_value else "regression"
    return "unchanged"


def _metric_blocking_rule(
    *,
    metric_name: str,
    baseline_value: float | None,
    candidate_value: float | None,
) -> tuple[bool, str | None]:
    if metric_name == "OCR-CR" and baseline_value is not None and candidate_value is not None:
        if baseline_value - candidate_value > 0.03:
            return True, "ocr_cr_drop_gt_3pct"
    if metric_name == "GIR" and candidate_value is not None and candidate_value < 0.99:
        return True, "nl2sql_gir_below_99pct"
    return False, None


def _build_token_cost_summary(
    baseline: Mapping[str, object],
    candidate: Mapping[str, object],
) -> dict[str, object]:
    baseline_tokens = _token_totals(baseline)
    candidate_tokens = _token_totals(candidate)
    baseline_total = _optional_int_sum(baseline_tokens["token_in"], baseline_tokens["token_out"])
    candidate_total = _optional_int_sum(
        candidate_tokens["token_in"],
        candidate_tokens["token_out"],
    )
    delta = (
        candidate_total - baseline_total
        if baseline_total is not None and candidate_total is not None
        else None
    )
    delta_percent = (
        _round_float(delta / baseline_total * 100.0)
        if delta is not None and baseline_total is not None and baseline_total != 0
        else None
    )
    verdict = "not_available"
    if delta_percent is not None:
        verdict = (
            "warning"
            if delta_percent >= _TOKEN_WARNING_THRESHOLD_PERCENT
            else "unchanged"
        )
    return {
        "baseline_token_in": baseline_tokens["token_in"],
        "baseline_token_out": baseline_tokens["token_out"],
        "candidate_token_in": candidate_tokens["token_in"],
        "candidate_token_out": candidate_tokens["token_out"],
        "baseline_total": baseline_total,
        "candidate_total": candidate_total,
        "delta": delta,
        "delta_percent": delta_percent,
        "verdict": verdict,
    }


def _empty_token_cost_summary(candidate: Mapping[str, object]) -> dict[str, object]:
    candidate_tokens = _token_totals(candidate)
    candidate_total = _optional_int_sum(
        candidate_tokens["token_in"],
        candidate_tokens["token_out"],
    )
    return {
        "baseline_token_in": None,
        "baseline_token_out": None,
        "candidate_token_in": candidate_tokens["token_in"],
        "candidate_token_out": candidate_tokens["token_out"],
        "baseline_total": None,
        "candidate_total": candidate_total,
        "delta": None,
        "delta_percent": None,
        "verdict": "baseline_initialized",
    }


def _build_latency_summary(
    baseline: Mapping[str, object],
    candidate: Mapping[str, object],
) -> dict[str, object]:
    baseline_latency = _sum_numeric_field(baseline, "latency_ms")
    candidate_latency = _sum_numeric_field(candidate, "latency_ms")
    delta = (
        candidate_latency - baseline_latency
        if baseline_latency is not None and candidate_latency is not None
        else None
    )
    delta_percent = (
        _round_float(delta / baseline_latency * 100.0)
        if delta is not None and baseline_latency is not None and baseline_latency != 0
        else None
    )
    return {
        "baseline_ms": baseline_latency,
        "candidate_ms": candidate_latency,
        "delta_ms": delta,
        "delta_percent": delta_percent,
        "verdict": "recorded" if delta is not None else "not_available",
    }


def _empty_latency_summary(candidate: Mapping[str, object]) -> dict[str, object]:
    return {
        "baseline_ms": None,
        "candidate_ms": _sum_numeric_field(candidate, "latency_ms"),
        "delta_ms": None,
        "delta_percent": None,
        "verdict": "baseline_initialized",
    }


def _build_warnings(*, token_cost_summary: Mapping[str, object]) -> list[dict[str, object]]:
    if token_cost_summary.get("verdict") == "warning":
        return [
            {
                "reason_code": "token_cost_increase_ge_50pct",
                "message": (
                    "token cost increased by at least 50%; "
                    "investigate context window or repeated injection"
                ),
                "blocks_release": False,
            }
        ]
    return []


def _collect_failure_details(
    payload: Mapping[str, object],
    *,
    default_suite: str,
) -> list[dict[str, object]]:
    details: list[dict[str, object]] = []
    seen: set[tuple[str, str, str]] = set()
    _collect_failure_details_from_value(
        payload,
        default_suite=default_suite,
        details=details,
        seen=seen,
    )
    return details


def _collect_failure_details_from_value(
    value: object,
    *,
    default_suite: str,
    details: list[dict[str, object]],
    seen: set[tuple[str, str, str]],
) -> None:
    if isinstance(value, Mapping):
        suite = _string_or_none(value.get("suite")) or default_suite
        sample_id = _string_or_none(value.get("sample_id"))
        if sample_id is not None and _is_failure_like_sample(value):
            detail = _failure_detail_from_sample(value, suite=suite, sample_id=sample_id)
            dedupe_key = (
                str(detail["suite"]),
                str(detail["sample_id"]),
                str(detail["reason_code"]),
            )
            if dedupe_key not in seen:
                seen.add(dedupe_key)
                details.append(detail)
        for nested_value in value.values():
            _collect_failure_details_from_value(
                nested_value,
                default_suite=suite,
                details=details,
                seen=seen,
            )
        return
    if isinstance(value, list):
        for item in value:
            _collect_failure_details_from_value(
                item,
                default_suite=default_suite,
                details=details,
                seen=seen,
            )


def _failure_detail_from_sample(
    sample: Mapping[str, object],
    *,
    suite: str,
    sample_id: str,
) -> dict[str, object]:
    failure_type = (
        _string_or_none(sample.get("failure_type"))
        or _string_or_none(sample.get("failure_reason"))
        or "benchmark_failure"
    )
    reason_code = (
        _string_or_none(sample.get("reason_code"))
        or _reason_code_from_failure_type(failure_type)
    )
    return {
        "suite": suite,
        "sample_id": sample_id,
        "failure_type": failure_type,
        "reason_code": reason_code,
        "impact_layer": (
            _string_or_none(sample.get("impact_layer"))
            or _impact_layer_for_failure(failure_type=failure_type, suite=suite)
        ),
        "blocks_release": _bool_value(sample.get("blocks_release")),
    }


def _is_failure_like_sample(sample: Mapping[str, object]) -> bool:
    if sample.get("passed") is False:
        return True
    if sample.get("blocks_release") is True:
        return True
    if _string_or_none(sample.get("failure_type")) is not None:
        return True
    if _string_or_none(sample.get("reason_code")) is not None:
        return True
    if _string_or_none(sample.get("failure_reason")) is not None:
        return True
    mismatches = sample.get("mismatches")
    return isinstance(mismatches, list) and len(mismatches) > 0


def _is_fail_missed_intercept(detail: Mapping[str, object]) -> bool:
    haystack = " ".join(
        str(detail.get(field_name, "")).lower()
        for field_name in ("failure_type", "reason_code", "impact_layer")
    )
    return "missed_intercept" in haystack or "missed intercept" in haystack


def _candidate_can_initialize_baseline(candidate: Mapping[str, object]) -> bool:
    task_state = (_string_or_none(candidate.get("task_state")) or "succeeded").lower()
    reason_code = (_string_or_none(candidate.get("reason_code")) or "").lower()
    if task_state in {"failed", "cancelled", "expired"}:
        return False
    return reason_code not in {"invalid_fixture_input", "runtime_exception"}


def _candidate_version(candidate: Mapping[str, object]) -> str:
    for key in ("job_id", "candidate_version_tag", "generated_at"):
        value = _string_or_none(candidate.get(key))
        if value is not None:
            return value
    return "candidate"


def _find_numeric_metric(payload: object, aliases: tuple[str, ...]) -> float | None:
    normalized_aliases = {_normalize_key(alias) for alias in aliases}
    if isinstance(payload, Mapping):
        metrics = payload.get("metrics")
        if isinstance(metrics, Mapping):
            for key, value in metrics.items():
                if _normalize_key(str(key)) in normalized_aliases:
                    return _normalize_ratio(value)
        for key, value in payload.items():
            if _normalize_key(str(key)) in normalized_aliases:
                return _normalize_ratio(value)
        derived_metric = _derive_metric_from_current_summary_schema(
            payload,
            metric_name=aliases[0],
        )
        if derived_metric is not None:
            return derived_metric
        for value in payload.values():
            found = _find_numeric_metric(value, aliases)
            if found is not None:
                return found
    elif isinstance(payload, list):
        for item in payload:
            found = _find_numeric_metric(item, aliases)
            if found is not None:
                return found
    return None


def _derive_metric_from_current_summary_schema(
    payload: Mapping[str, object],
    *,
    metric_name: str,
) -> float | None:
    # 当前 OCR / analysis_sql runner summary 只输出 passed/total 统计，
    # 没有显式 `metrics.OCR-CR` 或 `metrics.GIR`。comparison 在这里把现有
    # summary schema 归一化成 PRD 指标，避免为了门禁检测去改 fixture runner。
    suite_name = (_string_or_none(payload.get("suite")) or "").lower()
    if metric_name == "OCR-CR" and "ocr" not in suite_name:
        return None
    if metric_name == "GIR" and "analysis_sql" not in suite_name:
        return None
    total_samples = _numeric_count(payload.get("total_samples"))
    passed_samples = _numeric_count(payload.get("passed_samples"))
    if total_samples is None or total_samples <= 0 or passed_samples is None:
        return None
    return _round_float(passed_samples / total_samples)


def _token_totals(payload: Mapping[str, object]) -> dict[str, int | None]:
    return {
        "token_in": _sum_numeric_field(payload, "token_in"),
        "token_out": _sum_numeric_field(payload, "token_out"),
    }


def _sum_numeric_field(payload: object, field_name: str) -> int | None:
    values: list[int] = []
    _collect_numeric_field(payload, field_name=field_name, values=values)
    if not values:
        return None
    return sum(values)


def _collect_numeric_field(
    value: object,
    *,
    field_name: str,
    values: list[int],
) -> None:
    if isinstance(value, Mapping):
        raw_value = value.get(field_name)
        if isinstance(raw_value, int) and not isinstance(raw_value, bool):
            values.append(raw_value)
        for nested_value in value.values():
            _collect_numeric_field(nested_value, field_name=field_name, values=values)
        return
    if isinstance(value, list):
        for item in value:
            _collect_numeric_field(item, field_name=field_name, values=values)


def _summary_paths(payload: object) -> list[Path]:
    paths: list[Path] = []
    seen: set[str] = set()
    _collect_summary_paths(payload, paths=paths, seen=seen)
    return paths


def _collect_summary_paths(
    value: object,
    *,
    paths: list[Path],
    seen: set[str],
) -> None:
    if isinstance(value, Mapping):
        raw_summary_path = value.get("summary_path")
        if isinstance(raw_summary_path, str) and raw_summary_path and raw_summary_path not in seen:
            seen.add(raw_summary_path)
            paths.append(Path(raw_summary_path))
        for nested_value in value.values():
            _collect_summary_paths(nested_value, paths=paths, seen=seen)
        return
    if isinstance(value, list):
        for item in value:
            _collect_summary_paths(item, paths=paths, seen=seen)


def _normalize_ratio(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    numeric = float(value)
    if 1.0 < numeric <= 100.0:
        return _round_float(numeric / 100.0)
    return _round_float(numeric)


def _numeric_count(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _optional_int_sum(left: int | None, right: int | None) -> int | None:
    if left is None and right is None:
        return None
    return (left or 0) + (right or 0)


def _mapping_list(value: object) -> list[Mapping[str, object]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, Mapping)]


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


def _format_string_list(value: object) -> str:
    values = _string_list(value)
    return "|".join(values) if values else "-"


def _format_bool(value: object) -> str:
    return "true" if value is True else "false"


def _string_or_none(value: object) -> str | None:
    if isinstance(value, str) and value:
        return value
    return None


def _bool_value(value: object) -> bool:
    return value is True


def _reason_code_from_failure_type(failure_type: str) -> str:
    return _normalize_key(failure_type)


def _impact_layer_for_failure(*, failure_type: str, suite: str) -> str:
    normalized = _normalize_key(f"{suite} {failure_type}")
    if "analysis_sql" in normalized or "missed_intercept" in normalized:
        return "Verification"
    if "prompt" in normalized:
        return "Prompt"
    if "ocr" in normalized:
        return "Tool"
    return "Benchmark"


def _normalize_key(value: str) -> str:
    return value.strip().lower().replace("-", "_").replace(" ", "_")


def _round_float(value: float) -> float:
    return round(value, 6)


def _json_compatible_mapping(value: Mapping[str, object]) -> dict[str, object]:
    encoded = json.dumps(value, ensure_ascii=True, sort_keys=True)
    decoded = json.loads(encoded)
    if not isinstance(decoded, dict):
        raise ValueError("benchmark comparison payload must encode to a JSON object")
    return cast(dict[str, object], decoded)
