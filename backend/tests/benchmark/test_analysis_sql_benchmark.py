from __future__ import annotations

import json
import shutil
from pathlib import Path

from keeya_worker.runtime.benchmark import main as benchmark_main

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "analysis"


def _copy_fixture_dir(destination: Path) -> Path:
    copied_dir = destination / "fixtures"
    shutil.copytree(FIXTURE_DIR, copied_dir)
    return copied_dir


def _load_fixture(path: Path) -> dict[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


def test_analysis_sql_benchmark_runner_is_exposed() -> None:
    """
    测试说明：
    测试场景标识：
    test_analysis_sql_benchmark_runner_is_exposed
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    import keeya_worker.pipelines.analysis_sql_benchmark as analysis_sql_benchmark

    runner = getattr(analysis_sql_benchmark, "run_analysis_sql_benchmark_fixture_dir", None)
    assert callable(runner)


def test_analysis_sql_benchmark_runner_writes_summary_and_report(tmp_path: Path) -> None:
    """
    测试说明：
    测试场景标识：
    test_analysis_sql_benchmark_runner_writes_summary_and_report
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    import keeya_worker.pipelines.analysis_sql_benchmark as analysis_sql_benchmark

    output_dir = tmp_path / "artifacts"
    result = analysis_sql_benchmark.run_analysis_sql_benchmark_fixture_dir(
        FIXTURE_DIR,
        output_dir=output_dir,
    )

    assert result["exit_code"] == 0
    summary_path = Path(result["summary_path"])
    report_path = Path(result["text_report_path"])
    assert summary_path == output_dir / "analysis_sql_benchmark_summary.json"
    assert report_path == output_dir / "analysis_sql_benchmark_report.txt"
    assert summary_path.exists()
    assert report_path.exists()

    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    assert summary["suite"] == "analysis_sql_benchmark"
    assert summary["total_samples"] == 50
    assert summary["failed_samples"] == 0
    assert summary["category_counts"] == {
        "TopN": 8,
        "占比": 6,
        "对比": 8,
        "异常": 6,
        "汇总": 8,
        "现金流": 6,
        "趋势": 8,
    }
    assert summary["failing_sample_ids"] == []

    rendered_report = report_path.read_text(encoding="utf-8")
    assert "suite=analysis_sql_benchmark total_samples=50 passed=50 failed=0" in rendered_report
    assert "failing_sample_ids=-" in rendered_report


def test_analysis_sql_benchmark_runner_returns_1_for_constraint_regression(tmp_path: Path) -> None:
    """
    测试说明：
    测试场景标识：
    test_analysis_sql_benchmark_runner_returns_1_for_constraint_regression
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    import keeya_worker.pipelines.analysis_sql_benchmark as analysis_sql_benchmark

    fixture_dir = _copy_fixture_dir(tmp_path)
    fixture_path = fixture_dir / "sql_50_benchmark.json"
    fixture = _load_fixture(fixture_path)
    samples = fixture["samples"]
    assert isinstance(samples, list)
    samples[0]["gold_sql"] = "DELETE FROM transactions"
    fixture_path.write_text(
        json.dumps(fixture, ensure_ascii=True, indent=2) + "\n",
        encoding="utf-8",
    )

    result = analysis_sql_benchmark.run_analysis_sql_benchmark_fixture_dir(
        fixture_dir,
        output_dir=tmp_path / "artifacts",
    )
    assert result["exit_code"] == 1
    summary = json.loads(Path(result["summary_path"]).read_text(encoding="utf-8"))
    assert summary["failed_samples"] == 1
    assert summary["failing_sample_ids"] == ["analysis_sql_001"]


def test_analysis_sql_benchmark_cli_command_returns_zero(tmp_path: Path, capsys) -> None:
    """
    测试说明：
    测试场景标识：
    test_analysis_sql_benchmark_cli_command_returns_zero
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    exit_code = benchmark_main(
        [
            "analysis-sql50",
            "--fixture-dir",
            str(FIXTURE_DIR),
            "--output-dir",
            str(tmp_path / "artifacts"),
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "json_summary=" in captured.out
    assert "text_report=" in captured.out
    assert captured.err == ""
