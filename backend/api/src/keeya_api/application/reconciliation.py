"""对账应用服务 facade。

20260419-12 将原巨型实现迁入拆分服务模块；本文件只保留旧导入路径和
public API，避免继续承载新业务职责。
"""

from __future__ import annotations

from .reconciliation_manual_adjust_service import upsert_manual_reconciliation_allocations
from .reconciliation_match_service import run_reconciliation_matching
from .reconciliation_readiness_service import evaluate_accounting_event_readiness

__all__ = [
    "evaluate_accounting_event_readiness",
    "run_reconciliation_matching",
    "upsert_manual_reconciliation_allocations",
]
