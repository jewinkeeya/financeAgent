"""分类应用服务 facade。

20260419-12 将原巨型实现迁入拆分服务模块；本文件只保留旧导入路径、
router/worker public API 与历史测试 patch seam，避免继续承载新业务职责。
"""

from __future__ import annotations

from keeya_api.application.verifier.sync_gate import evaluate_sync_verifier_gate
from keeya_api.tool_runtime.dispatcher import dispatch_tool_call

from .classification_batch_service import (
    build_dashboard_summary,
    run_classification_batch,
    run_reconciliation_matching,
)
from .classification_detail_service import (
    get_transaction_detail_view,
    list_pcg_category_catalog,
    list_transactions_view,
)
from .classification_manual_fix_service import upsert_manual_classification
from .reconciliation_manual_adjust_service import upsert_manual_reconciliation_allocations
from .reconciliation_readiness_service import evaluate_accounting_event_readiness

__all__ = [
    "build_dashboard_summary",
    "dispatch_tool_call",
    "evaluate_accounting_event_readiness",
    "evaluate_sync_verifier_gate",
    "get_transaction_detail_view",
    "list_pcg_category_catalog",
    "list_transactions_view",
    "run_classification_batch",
    "run_reconciliation_matching",
    "upsert_manual_classification",
    "upsert_manual_reconciliation_allocations",
]
