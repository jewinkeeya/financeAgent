from __future__ import annotations

from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[3]
APPLICATION_ROOT = BACKEND_ROOT / "api/src/keeya_api/application"


def _line_count(relative_path: str) -> int:
    return len((BACKEND_ROOT / relative_path).read_text(encoding="utf-8").splitlines())


def test_classification_facade_stays_below_task_split_budget() -> None:
    """20260419-12 要求分类 facade 低于 900 行，避免新职责回流到巨文件。"""

    assert _line_count("api/src/keeya_api/application/classification.py") < 900


def test_classification_batch_service_is_really_split_under_800_lines() -> None:
    """20260419-15 要求 batch service 不再承接 12 号假拆分遗留单体逻辑。"""

    assert _line_count("api/src/keeya_api/application/classification_batch_service.py") < 800


def test_classification_split_modules_exist_as_contract_boundaries() -> None:
    """拆分后的服务模块是 reviewer 可检查的职责边界。"""

    expected_modules = [
        "classification_intake_service.py",
        "classification_detail_service.py",
        "classification_manual_fix_service.py",
        "classification_rule_writeback.py",
        "classification_decision_service.py",
        "classification_batch_service.py",
    ]

    for module_name in expected_modules:
        module_path = APPLICATION_ROOT / module_name
        assert module_path.exists()
        assert _line_count(f"api/src/keeya_api/application/{module_name}") < 800


def test_classification_split_modules_are_not_boundary_placeholders() -> None:
    """消灭“职责边界占位，具体逻辑由 batch service 兼容承接”的假拆分。"""

    forbidden_markers = ("职责边界占位", "保持兼容承接")
    offenders: list[str] = []
    for module_path in APPLICATION_ROOT.glob("classification*.py"):
        text = module_path.read_text(encoding="utf-8")
        if any(marker in text for marker in forbidden_markers):
            offenders.append(module_path.name)

    assert offenders == []


def test_classification_router_calls_split_services_directly() -> None:
    """同步分类/对账端点必须显式依赖真实子模块，不能回到 monolithic facade。"""

    router_source = (
        BACKEND_ROOT / "api/src/keeya_api/routers/classification.py"
    ).read_text(encoding="utf-8")

    assert "from keeya_api.application.classification import" not in router_source
    for module_name in [
        "classification_batch_service",
        "classification_detail_service",
        "classification_manual_fix_service",
        "reconciliation_match_service",
        "reconciliation_manual_adjust_service",
    ]:
        assert f"keeya_api.application.{module_name}" in router_source


def test_classification_batch_uses_intake_guard_module() -> None:
    """批量分类入口的 guard 必须由 intake service 承接，避免假拆分。"""

    batch_source = (APPLICATION_ROOT / "classification_batch_service.py").read_text(
        encoding="utf-8"
    )

    assert "classification_intake_service" in batch_source
    assert "assert_company_scope(auth_context=auth_context" in batch_source
    assert "def _assert_company_scope" not in batch_source
    assert "def _assert_classification_batch_actor" not in batch_source


def test_classification_public_facade_and_worker_imports_stay_compatible() -> None:
    """router/worker 仍从 facade 读取 public API，测试 patch seam 不因拆分丢失。"""

    import keeya_api.application.classification as classification_app

    for exported_name in [
        "run_classification_batch",
        "run_reconciliation_matching",
        "upsert_manual_classification",
        "upsert_manual_reconciliation_allocations",
        "list_pcg_category_catalog",
        "list_transactions_view",
        "get_transaction_detail_view",
        "build_dashboard_summary",
        "evaluate_accounting_event_readiness",
        "dispatch_tool_call",
        "evaluate_sync_verifier_gate",
    ]:
        assert hasattr(classification_app, exported_name)
