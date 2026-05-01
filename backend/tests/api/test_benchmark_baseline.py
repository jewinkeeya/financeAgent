from __future__ import annotations

from pathlib import Path

import pytest

from keeya_api.application.benchmark_baseline import (
    load_baseline,
    resolve_baseline_path,
    save_baseline,
)


def test_save_and_load_baseline_round_trips_snapshot(tmp_path: Path) -> None:
    # baseline 快照是离线 benchmark 的版本真相源；测试固定
    # suite/version/results_json 三者的往返语义，避免后续把 envelope 元数据和
    # 实际 benchmark 结果混淆，导致版本对比读到的候选结果不再可追溯。
    """
    测试说明：
    测试场景标识：
    test_save_and_load_baseline_round_trips_snapshot
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    results_json = {
        "suite": "ocr_offline",
        "metrics": {"OCR-CR": 0.98},
        "samples": [{"sample_id": "ocr_invoice_ok", "passed": True}],
    }

    saved = save_baseline(
        "ocr_offline",
        "stable",
        results_json,
        baseline_root=tmp_path,
    )
    loaded = load_baseline("ocr_offline", "stable", baseline_root=tmp_path)

    assert saved["suite"] == "ocr_offline"
    assert saved["version_tag"] == "stable"
    assert saved["sample_ids"] == ["ocr_invoice_ok"]
    assert saved["results_json"] == results_json
    assert loaded == saved


def test_load_baseline_returns_none_when_snapshot_is_absent(tmp_path: Path) -> None:
    # 无基线是首次运行的正常状态，不应被 load 层升级成异常；
    # comparison 层会基于 None 决定是否初始化 baseline 或阻断。
    """
    测试说明：
    测试场景标识：
    test_load_baseline_returns_none_when_snapshot_is_absent
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    assert load_baseline("ocr_offline", "stable", baseline_root=tmp_path) is None


def test_baseline_path_rejects_unsafe_suite_or_version_tags(tmp_path: Path) -> None:
    # suite/version_tag 最终会落到本地文件路径，必须在 application
    # 边界拒绝路径穿越，避免 benchmark 输入把 baseline 写到输出根目录之外。
    """
    测试说明：
    测试场景标识：
    test_baseline_path_rejects_unsafe_suite_or_version_tags
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    with pytest.raises(ValueError, match="unsafe benchmark baseline identifier"):
        resolve_baseline_path("../ocr", "stable", baseline_root=tmp_path)

    with pytest.raises(ValueError, match="unsafe benchmark baseline identifier"):
        resolve_baseline_path("ocr_offline", "../stable", baseline_root=tmp_path)


def test_baseline_path_allows_stable_multi_suite_keys(tmp_path: Path) -> None:
    # benchmark_eval 默认可能一次运行多个 suite，baseline key 需要
    # 稳定表达这组样本；`+` 只作为 suite 组合分隔符，不应被误判成路径穿越。
    """
    测试说明：
    测试场景标识：
    test_baseline_path_allows_stable_multi_suite_keys
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    saved = save_baseline(
        "ocr_offline+ocr_prompt",
        "stable",
        {
            "suite": "benchmark_eval",
            "requested_suites": ["ocr_offline", "ocr_prompt"],
            "samples": [{"sample_id": "ocr_invoice_ok", "passed": True}],
        },
        baseline_root=tmp_path,
    )

    assert saved["suite"] == "ocr_offline+ocr_prompt"
    assert load_baseline("ocr_offline+ocr_prompt", "stable", baseline_root=tmp_path) == saved
