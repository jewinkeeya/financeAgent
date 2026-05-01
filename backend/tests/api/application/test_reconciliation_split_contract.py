from __future__ import annotations

from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[3]
APPLICATION_ROOT = BACKEND_ROOT / "api/src/keeya_api/application"


def _line_count(relative_path: str) -> int:
    return len((BACKEND_ROOT / relative_path).read_text(encoding="utf-8").splitlines())


def test_reconciliation_facade_stays_below_task_split_budget() -> None:
    """20260419-12 要求对账 facade 低于 900 行，避免新职责回流到巨文件。"""

    assert _line_count("api/src/keeya_api/application/reconciliation.py") < 900


def test_reconciliation_match_service_is_really_split_under_800_lines() -> None:
    """20260419-15 要求 match service 不再承接 12 号假拆分遗留单体逻辑。"""

    assert _line_count("api/src/keeya_api/application/reconciliation_match_service.py") < 800


def test_reconciliation_split_modules_exist_as_contract_boundaries() -> None:
    """拆分后的服务模块是 reviewer 可检查的职责边界。"""

    expected_modules = [
        "reconciliation_match_service.py",
        "reconciliation_candidate_service.py",
        "reconciliation_manual_adjust_service.py",
        "reconciliation_readiness_service.py",
    ]

    for module_name in expected_modules:
        module_path = APPLICATION_ROOT / module_name
        assert module_path.exists()
        assert _line_count(f"api/src/keeya_api/application/{module_name}") < 800


def test_reconciliation_split_modules_are_not_boundary_placeholders() -> None:
    """消灭“职责边界占位，具体逻辑由 match service 兼容承接”的假拆分。"""

    forbidden_markers = ("职责边界占位", "保持兼容承接")
    offenders: list[str] = []
    for module_path in APPLICATION_ROOT.glob("reconciliation*.py"):
        text = module_path.read_text(encoding="utf-8")
        if any(marker in text for marker in forbidden_markers):
            offenders.append(module_path.name)

    assert offenders == []


def test_reconciliation_router_calls_split_services_directly() -> None:
    """对账端点必须直接调用 match/manual/readiness 子模块暴露的 API。"""

    router_source = (
        BACKEND_ROOT / "api/src/keeya_api/routers/classification.py"
    ).read_text(encoding="utf-8")

    assert "from keeya_api.application.classification import" not in router_source
    assert "keeya_api.application.reconciliation_match_service" in router_source
    assert "keeya_api.application.reconciliation_manual_adjust_service" in router_source


def test_reconciliation_public_facade_stays_compatible() -> None:
    """classification facade 和路由仍能复用 reconciliation public API。"""

    import keeya_api.application.reconciliation as reconciliation_app

    for exported_name in [
        "run_reconciliation_matching",
        "upsert_manual_reconciliation_allocations",
        "evaluate_accounting_event_readiness",
    ]:
        assert hasattr(reconciliation_app, exported_name)
