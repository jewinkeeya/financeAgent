from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from keeya_worker.pipelines.analysis_sql_benchmark import run_analysis_sql_benchmark_fixture_dir
from keeya_worker.pipelines.non_ocr_prompt_benchmark import (
    run_non_ocr_prompt_benchmark_fixture_dir,
)
from keeya_worker.pipelines.ocr_benchmark import run_ocr_offline_regression_fixture_dir
from keeya_worker.pipelines.prompt_benchmark import run_ocr_prompt_benchmark_fixture_dir


@dataclass(frozen=True, slots=True)
class BenchmarkSuiteSpec:
    cli_command: str
    default_fixture_dir: tuple[str, ...]
    default_output_dir: tuple[str, ...]
    runner: Callable[..., Mapping[str, object]]


BENCHMARK_SUITE_SPECS: dict[str, BenchmarkSuiteSpec] = {
    # CLI 命令名和 benchmark_eval 任务里的 suite 名不完全一致；
    # 这里显式维护单一 registry，让 CLI 与 worker runtime 共享同一套默认目录和 runner，
    # 避免两边各自写一份 if/else 后出现“命令能跑、任务却跑了另一套目录”的漂移。
    "ocr_offline": BenchmarkSuiteSpec(
        cli_command="ocr-offline",
        default_fixture_dir=("tests", "fixtures", "ocr"),
        default_output_dir=(".local", "ocr-benchmark"),
        runner=run_ocr_offline_regression_fixture_dir,
    ),
    "ocr_prompt": BenchmarkSuiteSpec(
        cli_command="ocr-prompt",
        default_fixture_dir=("tests", "fixtures", "prompts", "ocr"),
        default_output_dir=(".local", "prompt-benchmark"),
        runner=run_ocr_prompt_benchmark_fixture_dir,
    ),
    "non_ocr_prompt": BenchmarkSuiteSpec(
        cli_command="non-ocr-prompt",
        default_fixture_dir=("tests", "fixtures", "prompts", "non_ocr_route_pack"),
        default_output_dir=(".local", "non-ocr-prompt-benchmark"),
        runner=run_non_ocr_prompt_benchmark_fixture_dir,
    ),
    "analysis_sql_50": BenchmarkSuiteSpec(
        cli_command="analysis-sql50",
        default_fixture_dir=("tests", "fixtures", "analysis"),
        default_output_dir=(".local", "analysis-sql-benchmark"),
        runner=run_analysis_sql_benchmark_fixture_dir,
    ),
}
CLI_COMMAND_TO_SUITE = {
    spec.cli_command: suite_name for suite_name, spec in BENCHMARK_SUITE_SPECS.items()
}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run offline benchmark suites.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    repo_root = find_repo_root(Path(__file__).resolve())
    for suite_name, spec in BENCHMARK_SUITE_SPECS.items():
        suite_parser = subparsers.add_parser(
            spec.cli_command,
            help=_cli_help_text_for_suite(suite_name),
        )
        suite_parser.add_argument(
            "--fixture-dir",
            type=Path,
            default=resolve_benchmark_fixture_dir(suite_name, repo_root=repo_root),
            help=_fixture_help_text_for_suite(suite_name),
        )
        suite_parser.add_argument(
            "--output-dir",
            type=Path,
            default=resolve_benchmark_output_dir(suite_name, repo_root=repo_root),
            help=_output_help_text_for_suite(suite_name),
        )

    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        result = run_benchmark_cli_command(
            args.command,
            fixture_dir=args.fixture_dir,
            output_dir=args.output_dir,
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    print(f"json_summary={result['summary_path']}")
    print(f"text_report={result['text_report_path']}")
    if result["exit_code"] != 0:
        print("status=failed mismatches_detected=true", file=sys.stderr)
    exit_code = result["exit_code"]
    if not isinstance(exit_code, int):
        # suite runner 的返回类型来自统一 Mapping 接口，CLI 需要在边界处
        # 把 exit_code 收窄成 int；如果 runner 破坏该约定，应当按 fixture/runtime 配置错误暴露。
        raise ValueError(f"benchmark runner returned non-integer exit_code: {exit_code!r}")
    return exit_code


def run_benchmark_cli_command(
    command: str,
    *,
    fixture_dir: Path,
    output_dir: Path,
) -> Mapping[str, object]:
    suite_name = CLI_COMMAND_TO_SUITE.get(command)
    if suite_name is None:
        raise ValueError(f"Unsupported benchmark command: {command}")
    return run_benchmark_suite(
        suite_name,
        fixture_dir=fixture_dir,
        output_dir=output_dir,
    )


def run_benchmark_suite(
    suite_name: str,
    *,
    fixture_dir: Path,
    output_dir: Path,
) -> Mapping[str, object]:
    spec = BENCHMARK_SUITE_SPECS.get(suite_name)
    if spec is None:
        raise ValueError(f"Unsupported benchmark suite: {suite_name}")
    return spec.runner(
        fixture_dir,
        output_dir=output_dir,
    )


def resolve_benchmark_fixture_dir(
    suite_name: str,
    *,
    repo_root: Path | None = None,
) -> Path:
    spec = _suite_spec(suite_name)
    resolved_repo_root = repo_root or find_repo_root(Path(__file__).resolve())
    return resolved_repo_root.joinpath(*spec.default_fixture_dir)


def resolve_benchmark_output_dir(
    suite_name: str,
    *,
    repo_root: Path | None = None,
) -> Path:
    spec = _suite_spec(suite_name)
    resolved_repo_root = repo_root or find_repo_root(Path(__file__).resolve())
    return resolved_repo_root.joinpath(*spec.default_output_dir)


def find_repo_root(start: Path) -> Path:
    for candidate in [start.parent, *start.parents]:
        if (candidate / "pyproject.toml").exists():
            return candidate
    raise RuntimeError(f"Unable to locate repository root from {start}")


def _suite_spec(suite_name: str) -> BenchmarkSuiteSpec:
    spec = BENCHMARK_SUITE_SPECS.get(suite_name)
    if spec is None:
        raise ValueError(f"Unsupported benchmark suite: {suite_name}")
    return spec


def _cli_help_text_for_suite(suite_name: str) -> str:
    if suite_name == "ocr_offline":
        return "Run the OCR offline regression suite and write report artifacts."
    if suite_name == "analysis_sql_50":
        return "Run the analysis SQL-50 fixture benchmark and write report artifacts."
    if suite_name == "ocr_prompt":
        return "Run the OCR prompt regression suite and write report artifacts."
    return "Run the non-OCR prompt route-pack regression suite and write report artifacts."


def _fixture_help_text_for_suite(suite_name: str) -> str:
    if suite_name == "ocr_offline":
        return "Directory containing OCR benchmark fixture JSON files."
    if suite_name == "analysis_sql_50":
        return "Directory containing analysis SQL benchmark fixture JSON files."
    if suite_name == "ocr_prompt":
        return "Directory containing OCR prompt benchmark fixture JSON files."
    return "Directory containing non-OCR prompt route-pack fixture JSON files."


def _output_help_text_for_suite(suite_name: str) -> str:
    if suite_name == "ocr_offline":
        return "Directory where the JSON summary and text report will be written."
    if suite_name == "analysis_sql_50":
        return "Directory where the analysis SQL benchmark report artifacts will be written."
    if suite_name == "ocr_prompt":
        return "Directory where the OCR prompt JSON summary and text report will be written."
    # 帮助文案只影响 CLI 可读性，不改变 suite registry 的执行语义；
    # 新 suite 在这里单独命名，避免被默认 OCR prompt 文案误导成 OCR 覆盖。
    return "Directory where the non-OCR prompt JSON summary and text report will be written."


if __name__ == "__main__":
    raise SystemExit(main())
