from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def _line_count(relative_path: str) -> int:
    return len((REPO_ROOT / relative_path).read_text(encoding="utf-8").splitlines())


def test_20260419_07_required_source_line_budgets() -> None:
    """20260419-07 的拆分门禁必须由 CI 守住，避免职责继续回流到大文件。"""

    assert _line_count("api/src/keeya_api/infra/prompt_runtime_resolver.py") < 900
    assert _line_count("api/src/keeya_api/application/copilot_chat.py") < 400
    assert _line_count("api/src/keeya_api/application/copilot_orchestrator.py") < 800


def test_20260419_07_touched_business_sources_stay_below_hard_limit() -> None:
    """仓库硬阈值是 1500 行；1000 行只作为 reviewer 预警线。"""

    touched_sources = [
        "api/src/keeya_api/application/classification.py",
        "api/src/keeya_api/application/approval.py",
        "api/src/keeya_api/application/reporting.py",
        "api/src/keeya_api/infra/ocr_task/processing.py",
        "api/src/keeya_api/infra/ocr_task/required_actions.py",
        "api/src/keeya_api/infra/bank_statement_task/processing.py",
        "api/src/keeya_api/infra/bank_statement_task/actions.py",
    ]

    for relative_path in touched_sources:
        assert _line_count(relative_path) < 1500, relative_path
