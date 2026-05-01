from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from keeya_worker.runtime.benchmark import main as benchmark_main

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "prompts" / "ocr"


def _fixture_paths() -> list[Path]:
    return sorted(FIXTURE_DIR.glob("*.json"))


def _load_fixture(path: Path) -> dict[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


def _copy_fixture_dir(destination: Path) -> Path:
    copied_dir = destination / "fixtures"
    shutil.copytree(FIXTURE_DIR, copied_dir)
    return copied_dir


def test_prompt_benchmark_runner_is_exposed() -> None:
    """
    测试说明：
    测试场景标识：
    test_prompt_benchmark_runner_is_exposed
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    import keeya_worker.pipelines.prompt_benchmark as prompt_benchmark

    runner = getattr(prompt_benchmark, "run_ocr_prompt_benchmark_fixture_dir", None)

    assert callable(runner)


def test_prompt_benchmark_fixture_dir_runner_writes_json_summary_and_text_report(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_prompt_benchmark_fixture_dir_runner_writes_json_summary_and_text_report
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    import keeya_worker.pipelines.prompt_benchmark as prompt_benchmark

    output_dir = tmp_path / "artifacts"
    result = prompt_benchmark.run_ocr_prompt_benchmark_fixture_dir(
        FIXTURE_DIR,
        output_dir=output_dir,
    )

    assert result["exit_code"] == 0
    summary_path = Path(result["summary_path"])
    report_path = Path(result["text_report_path"])
    assert summary_path == output_dir / "ocr_prompt_benchmark_summary.json"
    assert report_path == output_dir / "ocr_prompt_benchmark_report.txt"
    assert summary_path.exists()
    assert report_path.exists()

    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    assert summary["suite"] == "ocr_prompt_benchmark"
    assert summary["total_samples"] == len(_fixture_paths())
    assert summary["failed_samples"] == 0
    assert summary["case_kind_counts"] == {
        "invalid_context_guard": 3,
        "prompt_body_keywords": 3,
        "reference_metadata": 3,
        "runtime_layers": 5,
    }
    assert summary["failing_sample_ids"] == []

    samples = {sample["sample_id"]: sample for sample in summary["samples"]}
    parse_invoice_runtime = samples["ocr_parse_invoice_finance_desktop_runtime_layers"]
    assert parse_invoice_runtime["case_kind"] == "runtime_layers"
    assert parse_invoice_runtime["passed"] is True
    assert parse_invoice_runtime["blocks_release"] is False
    assert parse_invoice_runtime["failure_reason"] == ""

    invalid_runtime = samples[
        "ocr_parse_invoice_finance_desktop_invalid_runtime_injection_guard"
    ]
    assert invalid_runtime["case_kind"] == "invalid_context_guard"
    assert invalid_runtime["passed"] is True
    assert invalid_runtime["failure_reason"] == ""

    rendered_report = report_path.read_text(encoding="utf-8")
    fixture_count = len(_fixture_paths())
    assert (
        f"suite=ocr_prompt_benchmark total_samples={fixture_count} "
        f"passed={fixture_count} failed=0"
    ) in rendered_report
    assert "failing_sample_ids=-" in rendered_report
    assert (
        "case_kind_counts=invalid_context_guard:3,prompt_body_keywords:3,"
        "reference_metadata:3,runtime_layers:5"
    ) in rendered_report


def test_prompt_benchmark_fixture_dir_runner_returns_1_for_regression(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_prompt_benchmark_fixture_dir_runner_returns_1_for_regression
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    import keeya_worker.pipelines.prompt_benchmark as prompt_benchmark

    fixture_dir = _copy_fixture_dir(tmp_path)
    failing_fixture_path = fixture_dir / "parse_invoice_prompt_body_keywords.json"
    failing_fixture = _load_fixture(failing_fixture_path)
    failing_fixture["expected_keywords"] = ["missing_keyword"]
    failing_fixture_path.write_text(
        json.dumps(failing_fixture, ensure_ascii=True, indent=2) + "\n",
        encoding="utf-8",
    )

    result = prompt_benchmark.run_ocr_prompt_benchmark_fixture_dir(
        fixture_dir,
        output_dir=tmp_path / "artifacts",
    )

    assert result["exit_code"] == 1
    summary = json.loads(Path(result["summary_path"]).read_text(encoding="utf-8"))
    assert summary["failed_samples"] == 1
    assert summary["failing_sample_ids"] == [
        "ocr_parse_invoice_employee_team_bot_prompt_body_keywords"
    ]

    failed_sample = next(
        sample
        for sample in summary["samples"]
        if sample["sample_id"] == "ocr_parse_invoice_employee_team_bot_prompt_body_keywords"
    )
    assert failed_sample["passed"] is False
    assert failed_sample["blocks_release"] is True
    assert failed_sample["failure_reason"] == "missing prompt body keywords"
    assert failed_sample["mismatches"] == ['prompt_body_keywords missing="missing_keyword"']


def test_prompt_benchmark_runner_rejects_duplicate_semantic_keys(tmp_path: Path) -> None:
    """
    测试说明：
    测试场景标识：
    test_prompt_benchmark_runner_rejects_duplicate_semantic_keys
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    import keeya_worker.pipelines.prompt_benchmark as prompt_benchmark

    fixture_dir = _copy_fixture_dir(tmp_path)
    duplicate_path = fixture_dir / "duplicate_semantic_key.json"
    duplicate_path.write_text(
        json.dumps(
            {
                "sample_id": "ocr_parse_invoice_employee_team_bot_reference_metadata_duplicate",
                "prompt_id": "ocr.parse_invoice_document",
                "role": "employee",
                "channel": "team_bot",
                "case_kind": "reference_metadata",
                "expected_reference": {
                    "prompt_version": "2026-04-14.v2",
                    "prompt_path": "backend/prompts/tasks/ingestion/parse_invoice_document.md",
                    "module_hint": "ocr",
                    "supported_contexts": [
                        "employee:team_bot",
                        "employee:desktop",
                        "finance:desktop",
                    ],
                }
            },
            ensure_ascii=True,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="duplicate semantic key"):
        prompt_benchmark.run_ocr_prompt_benchmark_fixture_dir(
            fixture_dir,
            output_dir=tmp_path / "artifacts",
        )


def test_prompt_benchmark_runtime_cli_returns_2_for_empty_fixture_dir(tmp_path: Path) -> None:
    # 空目录是输入配置错误，不是 prompt regression；
    # CLI 必须用退出码 2 显式区分，避免发布脚本把“夹具缺失”误判成业务退化。
    """
    测试说明：
    测试场景标识：
    test_prompt_benchmark_runtime_cli_returns_2_for_empty_fixture_dir
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    empty_fixture_dir = tmp_path / "empty-fixtures"
    empty_fixture_dir.mkdir()

    exit_code = benchmark_main(
        [
            "ocr-prompt",
            "--fixture-dir",
            str(empty_fixture_dir),
            "--output-dir",
            str(tmp_path / "artifacts"),
        ]
    )

    assert exit_code == 2


def test_prompt_benchmark_runtime_cli_returns_1_for_real_regression(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # 这里故意篡改合法 fixture，让 suite 进入“真实回归”分支，
    # 以验证 CLI 仍会产出报告，但退出码是 1 且 stderr 明确提示发生了 mismatch。
    """
    测试说明：
    测试场景标识：
    test_prompt_benchmark_runtime_cli_returns_1_for_real_regression
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    fixture_dir = _copy_fixture_dir(tmp_path)
    failing_fixture_path = fixture_dir / "parse_invoice_prompt_body_keywords.json"
    failing_fixture = _load_fixture(failing_fixture_path)
    failing_fixture["expected_keywords"] = ["missing_keyword"]
    failing_fixture_path.write_text(
        json.dumps(failing_fixture, ensure_ascii=True, indent=2) + "\n",
        encoding="utf-8",
    )

    exit_code = benchmark_main(
        [
            "ocr-prompt",
            "--fixture-dir",
            str(fixture_dir),
            "--output-dir",
            str(tmp_path / "artifacts"),
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 1
    assert "json_summary=" in captured.out
    assert "text_report=" in captured.out
    assert "status=failed mismatches_detected=true" in captured.err


def test_prompt_benchmark_runtime_cli_writes_paths_and_returns_zero(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # 成功路径除了退出码 0，还要把两个报告路径输出到 stdout，
    # 这样 CI/脚本层不需要导入 Python 对象，也能直接读取 benchmark 产物。
    """
    测试说明：
    测试场景标识：
    test_prompt_benchmark_runtime_cli_writes_paths_and_returns_zero
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    exit_code = benchmark_main(
        [
            "ocr-prompt",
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


def test_prompt_benchmark_invalid_context_guard_requires_exception_type_and_message_fragment(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_prompt_benchmark_invalid_context_guard_requires_exception_type_and_message_fragment
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    import keeya_worker.pipelines.prompt_benchmark as prompt_benchmark

    fixture_dir = _copy_fixture_dir(tmp_path)
    invalid_fixture_path = fixture_dir / "parse_invoice_invalid_reference_context.json"
    invalid_fixture = _load_fixture(invalid_fixture_path)
    invalid_fixture["expected_message_fragment"] = "finance + desktop"
    invalid_fixture_path.write_text(
        json.dumps(invalid_fixture, ensure_ascii=True, indent=2) + "\n",
        encoding="utf-8",
    )

    result = prompt_benchmark.run_ocr_prompt_benchmark_fixture_dir(
        fixture_dir,
        output_dir=tmp_path / "artifacts",
    )

    assert result["exit_code"] == 1
    summary = json.loads(Path(result["summary_path"]).read_text(encoding="utf-8"))
    failed_sample = next(
        sample
        for sample in summary["samples"]
        if sample["sample_id"] == "ocr_parse_invoice_finance_team_bot_invalid_context_guard"
    )
    assert failed_sample["mismatches"] == [
        "exception_message("
        'expected_fragment="finance + desktop" '
        'actual="prompt_id ocr.parse_invoice_document does not support role/channel '
        'context: finance + team_bot")'
    ]
