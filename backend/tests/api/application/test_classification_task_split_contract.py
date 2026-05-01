from __future__ import annotations

from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[3]
APPLICATION_ROOT = BACKEND_ROOT / "api/src/keeya_api/application"


def _line_count(relative_path: str) -> int:
    return len((BACKEND_ROOT / relative_path).read_text(encoding="utf-8").splitlines())


def test_classification_task_facade_is_under_prd09_split_budget() -> None:
    """20260419-18 要求异步分类任务 facade 降到 450 行以下。"""

    assert _line_count("api/src/keeya_api/application/classification_task.py") < 450


def test_classification_task_split_modules_exist_and_stay_small() -> None:
    """调度、worker 请求重建、checker 评估和 telemetry 边界必须落到真实模块。"""

    for module_name in [
        "classification_task_scheduler.py",
        "classification_task_promoter.py",
        "classification_task_evaluator.py",
    ]:
        module_path = APPLICATION_ROOT / module_name
        assert module_path.exists()
        assert _line_count(f"api/src/keeya_api/application/{module_name}") < 400


def test_classification_task_facade_keeps_legacy_import_surface() -> None:
    """worker/router 历史 import seam 必须继续由 classification_task facade 提供。"""

    import keeya_api.application.classification_task as task_app

    for exported_name in [
        "ClassificationTaskAcceptedResponseContract",
        "CheckerResult",
        "submit_classification_task",
        "submit_reconciliation_task",
        "validate_reconciliation_task_scope",
        "build_classification_active_dedupe_key",
        "build_reconciliation_active_dedupe_key",
        "classification_request_from_job",
        "reconciliation_request_from_job",
        "build_worker_auth_context",
        "evaluate_classification_checker",
        "evaluate_reconciliation_checker",
    ]:
        assert hasattr(task_app, exported_name)


def test_classification_task_split_modules_have_no_boundary_placeholder_text() -> None:
    """禁止用“职责边界占位/兼容承接”假拆分绕过 reviewer。"""

    forbidden_markers = ("职责边界占位", "保持兼容承接")
    offenders: list[str] = []
    for path in APPLICATION_ROOT.glob("classification_task*.py"):
        text = path.read_text(encoding="utf-8")
        if any(marker in text for marker in forbidden_markers):
            offenders.append(path.name)

    assert offenders == []
