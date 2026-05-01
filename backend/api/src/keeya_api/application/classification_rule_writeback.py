"""PRD09 分类规则记忆与规则排序 helper。

AI 拆分将规则记忆 scope、行业 override 排序和未来复用写回所需的公共 helper
集中在这里；调用方仍必须显式传入 AuthContext，不能用聊天文本或页面缓存创建规则。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from keeya_api.application.classification_detail_service import _mapping_to_dict
from keeya_api.memory.config import load_memory_settings
from keeya_api.memory.scope import MemoryScope, build_memory_scope
from keeya_contracts.auth import AuthContext


def build_runtime_memory_scope(auth_context: AuthContext) -> MemoryScope:
    settings = load_memory_settings()
    return build_memory_scope(auth_context, root=settings.root)


def _sort_rules_for_industry(
    rules: Sequence[Mapping[str, Any]],
    *,
    overrides_by_rule: dict[str, dict[str, dict[str, Any]]],
    industry_type: str,
) -> list[dict[str, Any]]:
    return sorted(
        (_mapping_to_dict(rule) for rule in rules),
        key=lambda rule: (
            -_effective_rule_priority(
                rule,
                overrides_by_rule=overrides_by_rule,
                industry_type=industry_type,
            ),
            str(rule["rule_id"]),
        ),
    )


def _effective_rule_priority(
    rule: Mapping[str, Any],
    *,
    overrides_by_rule: dict[str, dict[str, dict[str, Any]]],
    industry_type: str,
) -> int:
    override = overrides_by_rule.get(str(rule["rule_id"]), {}).get(industry_type)
    if override is not None and override.get("priority_override") is not None:
        return int(override["priority_override"])
    return int(rule["priority"])
