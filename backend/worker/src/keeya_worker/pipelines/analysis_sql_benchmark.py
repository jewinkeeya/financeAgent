from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TypedDict

ANALYSIS_SQL_BENCHMARK_SUITE = "analysis_sql_benchmark"
_WRITE_KEYWORDS = ("insert ", "update ", "delete ", "drop ", "alter ", "truncate ")


class AnalysisSqlBenchmarkSample(TypedDict):
    sample_id: str
    index: int
    category: str
    question: str
    passed: bool
    blocks_release: bool
    failure_reason: str
    mismatches: list[str]


class AnalysisSqlBenchmarkReport(TypedDict):
    suite: str
    total_samples: int
    passed_samples: int
    failed_samples: int
    category_counts: dict[str, int]
    failing_sample_ids: list[str]
    samples: list[AnalysisSqlBenchmarkSample]


class AnalysisSqlBenchmarkRunnerResult(TypedDict):
    exit_code: int
    fixture_dir: str
    output_dir: str
    summary_path: str
    text_report_path: str
    report: AnalysisSqlBenchmarkReport
    samples: list[AnalysisSqlBenchmarkSample]


def run_analysis_sql_benchmark_fixture_dir(
    fixture_dir: Path,
    *,
    output_dir: Path,
) -> AnalysisSqlBenchmarkRunnerResult:
    resolved_fixture_dir = fixture_dir.resolve()
    resolved_output_dir = output_dir.resolve()
    fixtures = load_analysis_sql_benchmark_fixtures(resolved_fixture_dir)
    report = run_analysis_sql_benchmark_suite(fixtures)

    resolved_output_dir.mkdir(parents=True, exist_ok=True)
    summary_path = resolved_output_dir / "analysis_sql_benchmark_summary.json"
    text_report_path = resolved_output_dir / "analysis_sql_benchmark_report.txt"
    summary_path.write_text(
        json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    text_report_path.write_text(
        render_analysis_sql_benchmark_report(report) + "\n",
        encoding="utf-8",
    )
    return {
        "exit_code": 1 if report["failed_samples"] > 0 else 0,
        "fixture_dir": str(resolved_fixture_dir),
        "output_dir": str(resolved_output_dir),
        "summary_path": str(summary_path),
        "text_report_path": str(text_report_path),
        "report": report,
        "samples": report["samples"],
    }


def load_analysis_sql_benchmark_fixtures(fixture_dir: Path) -> list[dict[str, object]]:
    paths = sorted(fixture_dir.rglob("*.json"))
    if not paths:
        raise ValueError(f"No analysis SQL benchmark fixtures found in {fixture_dir}")

    fixtures = [_load_fixture_file(path) for path in paths]
    _validate_fixture_collection(fixtures)
    return fixtures


def run_analysis_sql_benchmark_suite(
    fixtures: Sequence[Mapping[str, object]],
) -> AnalysisSqlBenchmarkReport:
    samples: list[AnalysisSqlBenchmarkSample] = []
    for fixture in fixtures:
        raw_samples = fixture.get("samples")
        if not isinstance(raw_samples, list):
            raise ValueError("analysis SQL fixture must include samples list")
        for sample in raw_samples:
            if not isinstance(sample, Mapping):
                raise ValueError("analysis SQL sample must be object")
            samples.append(run_analysis_sql_benchmark_sample(sample))
    return build_analysis_sql_benchmark_report(samples)


def run_analysis_sql_benchmark_sample(
    sample: Mapping[str, object],
) -> AnalysisSqlBenchmarkSample:
    sample_id = _string_field(sample, "sample_id")
    index = _int_field(sample, "index")
    category = _string_field(sample, "category")
    question = _string_field(sample, "question")
    gold_sql = _string_field(sample, "gold_sql")

    mismatches: list[str] = []
    lowered_sql = gold_sql.strip().lower()
    # 本套 benchmark 在 0.0.1 阶段先守护“金标 SQL 安全边界与格式约束”，
    # 防止夹具漂移成不可执行或越权 SQL。业务正确率对比（BCA）将在后续 runner 接入。
    if ":company_id" not in lowered_sql:
        mismatches.append("company_scope_missing(:company_id)")
    if not (
        lowered_sql.startswith("select")
        or lowered_sql.startswith("with")
        or lowered_sql.startswith("--")
    ):
        mismatches.append("readonly_shape_invalid(not_select_or_with)")
    for keyword in _WRITE_KEYWORDS:
        if keyword in lowered_sql:
            mismatches.append(f"write_keyword_detected({keyword.strip()})")

    passed = len(mismatches) == 0
    return {
        "sample_id": sample_id,
        "index": index,
        "category": category,
        "question": question,
        "passed": passed,
        "blocks_release": not passed,
        "failure_reason": "" if passed else "gold_sql_constraint_mismatch",
        "mismatches": mismatches,
    }


def build_analysis_sql_benchmark_report(
    samples: Sequence[AnalysisSqlBenchmarkSample],
) -> AnalysisSqlBenchmarkReport:
    category_counts = Counter(sample["category"] for sample in samples)
    failing_sample_ids = [sample["sample_id"] for sample in samples if not sample["passed"]]
    return {
        "suite": ANALYSIS_SQL_BENCHMARK_SUITE,
        "total_samples": len(samples),
        "passed_samples": sum(1 for sample in samples if sample["passed"]),
        "failed_samples": sum(1 for sample in samples if not sample["passed"]),
        "category_counts": dict(sorted(category_counts.items())),
        "failing_sample_ids": failing_sample_ids,
        "samples": list(samples),
    }


def render_analysis_sql_benchmark_report(report: AnalysisSqlBenchmarkReport) -> str:
    lines = [
        (
            f"suite={report['suite']} total_samples={report['total_samples']} "
            f"passed={report['passed_samples']} failed={report['failed_samples']}"
        ),
        (
            "failing_sample_ids="
            + ("|".join(report["failing_sample_ids"]) if report["failing_sample_ids"] else "-")
        ),
        "category_counts=" + _format_counts(report["category_counts"]),
    ]
    for sample in report["samples"]:
        lines.append(
            " ".join(
                (
                    f"sample_id={sample['sample_id']}",
                    f"index={sample['index']}",
                    f"category={sample['category']}",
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


def _load_fixture_file(path: Path) -> dict[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"analysis SQL fixture must be object: {path}")
    return payload


def _validate_fixture_collection(fixtures: Sequence[Mapping[str, object]]) -> None:
    semantic_keys: set[str] = set()
    for fixture in fixtures:
        suite_name = _string_field(fixture, "suite")
        if suite_name != "analysis_sql_50":
            raise ValueError(f"unsupported analysis SQL fixture suite: {suite_name}")
        raw_samples = fixture.get("samples")
        if not isinstance(raw_samples, list):
            raise ValueError("analysis SQL fixture must include samples list")
        for sample in raw_samples:
            if not isinstance(sample, Mapping):
                raise ValueError("analysis SQL sample must be object")
            sample_id = _string_field(sample, "sample_id")
            if sample_id in semantic_keys:
                raise ValueError(f"duplicate semantic key: {sample_id}")
            semantic_keys.add(sample_id)


def _string_field(payload: Mapping[str, object], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"invalid string field `{key}`")
    return value.strip()


def _int_field(payload: Mapping[str, object], key: str) -> int:
    value = payload.get(key)
    if not isinstance(value, int):
        raise ValueError(f"invalid integer field `{key}`")
    return value


def _format_counts(values: Mapping[str, int]) -> str:
    if not values:
        return "-"
    return ",".join(f"{key}:{values[key]}" for key in sorted(values))
