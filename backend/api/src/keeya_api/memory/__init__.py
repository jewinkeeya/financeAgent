"""Wave C memory 子系统的统一导出入口。

该包把 memory 运行时需要的配置、scope 推导、working set 文件读写、
topic recall、rule topic 管理和 housekeeping 门控统一收口，便于
API/worker 侧按稳定接口接入，而不直接耦合底层模块布局。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from keeya_api.memory.bookkeeping import (
    CompanyMemoryBookkeeping,
    read_company_bookkeeping,
    resolve_bookkeeping_path,
    write_company_bookkeeping,
)
from keeya_api.memory.config import MemorySettings, load_memory_settings
from keeya_api.memory.files import (
    append_recent_turn,
    ensure_memory_workspace,
    read_working_set_payload,
    rewrite_request_context,
    rewrite_session_memory,
)
from keeya_api.memory.housekeeping import (
    CompanyConsolidationDecision,
    evaluate_company_consolidation_gate,
    rollback_company_consolidation_lock,
)
from keeya_api.memory.recall import TopicRecallHit, recall_topics, write_recalled_memory
from keeya_api.memory.rule_topics import (
    RuleTopicRecord,
    find_active_rule_topic,
    parse_rule_topic_file,
    refresh_rules_memory_hook,
    upsert_rule_topic,
)
from keeya_api.memory.scope import MemoryScope, build_memory_scope

if TYPE_CHECKING:
    from keeya_api.memory.runtime import (
        get_runtime_status,
        run_maintenance_tick,
        run_recall_runtime,
    )

__all__ = [
    "CompanyMemoryBookkeeping",
    "CompanyConsolidationDecision",
    "MemoryScope",
    "MemorySettings",
    "RuleTopicRecord",
    "TopicRecallHit",
    "append_recent_turn",
    "build_memory_scope",
    "ensure_memory_workspace",
    "evaluate_company_consolidation_gate",
    "find_active_rule_topic",
    "get_runtime_status",
    "load_memory_settings",
    "parse_rule_topic_file",
    "read_company_bookkeeping",
    "read_working_set_payload",
    "recall_topics",
    "refresh_rules_memory_hook",
    "resolve_bookkeeping_path",
    "rewrite_request_context",
    "rewrite_session_memory",
    "rollback_company_consolidation_lock",
    "run_maintenance_tick",
    "run_recall_runtime",
    "upsert_rule_topic",
    "write_company_bookkeeping",
    "write_recalled_memory",
]

_RUNTIME_EXPORTS = {
    "get_runtime_status",
    "run_maintenance_tick",
    "run_recall_runtime",
}


def __getattr__(name: str) -> Any:
    # `keeya_worker.runtime.memory` 会导入 `keeya_api.memory.bookkeeping`
    # / `config` / `housekeeping` 等子模块；如果这里在包初始化阶段 eager import
    # `keeya_api.memory.runtime`，又会经由 `runtime.py` 反向导入
    # `keeya_worker.runtime.memory`，从而把 worker resident scheduler 的包级导入
    # 直接拖进循环。把 runtime 相关导出改成按需加载后，API 侧对外名字不变，
    # 但 worker 只读 helper 时不会被迫提前拉起整条 runtime 链。
    if name in _RUNTIME_EXPORTS:
        from keeya_api.memory import runtime as memory_runtime

        return getattr(memory_runtime, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
