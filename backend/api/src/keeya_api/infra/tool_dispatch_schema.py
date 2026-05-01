"""Module-scoped Anthropic tool schema selection."""

from __future__ import annotations

from copy import deepcopy
from typing import Final, cast

from keeya_skills.registry import TOOL_SCHEMAS_BY_SKILL

_APPROVAL_INTAKE_TOOL_SCHEMA: Final[dict[str, object]] = {
    "name": "prepare_approval_submission_card",
    # 中文注释：provider 可见 schema 必须与 PRD 11 当前三类审批入口一致。
    # 这里只暴露受控 route label；金额、供应商、客户、到账等业务事实仍由
    # 后端草稿服务从绑定 source_file/OCR evidence 中读取，避免模型从聊天文本造事实。
    "description": (
        "Prepare a controlled approval submission card from a persisted source_file_id "
        "and a bounded expense, external service purchase, or customer collection "
        "intent. The backend "
        "reads OCR evidence and does not submit approvals or execute payments."
    ),
    "input_schema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "approval_route": {
                "type": "string",
                "enum": [
                    "expense_claim",
                    "service_purchase_request",
                    "customer_collection_request",
                ],
                "description": "Controlled preparation route selected from user intent.",
            },
            "source_file_id": {
                "type": "string",
                "description": "Persisted source file id; must match the bound chat context.",
            },
            "purpose_description": {
                "type": "string",
                "description": (
                    "Optional purpose note copied from the user message. Do not place "
                    "amount, supplier, date, or payment facts here."
                ),
            },
            "user_note": {
                "type": "string",
                "description": "Optional user note to carry into the draft purpose field.",
            },
            "locale": {
                "type": "string",
                "description": "Optional locale hint for draft display fields.",
            },
        },
        "required": ["approval_route"],
    },
}
_TOOLS_BY_MODULE_HINT: Final[dict[str, tuple[str, tuple[str, ...]]]] = {
    "ocr": (
        "ingestion",
        ("parse_bank_statement", "parse_invoice_document", "confirm_parsed_fields"),
    ),
    "reconciliation": (
        "reconciliation",
        ("match_invoice", "classify_transactions", "update_classification"),
    ),
    "reporting": ("reports", ("generate_report",)),
    "reports": ("reports", ("generate_report",)),
    "analysis": ("analysis", ("nl_query",)),
    "approval": (
        "approvals",
        ("approve_request", "reject_request", "return_for_supplement"),
    ),
    "approvals": (
        "approvals",
        ("approve_request", "reject_request", "return_for_supplement"),
    ),
}
# 中文注释：每个工具到其必需权限动作的显式映射。
# 未知工具不在此表中 → 默认拒绝注入和拒绝执行。
# 模块选择（module + role/channel）只决定候选工具族，
# 最终注入和执行必须按 allowed_actions 收窄。
TOOL_REQUIRED_ACTIONS: Final[dict[str, str]] = {
    "parse_bank_statement": "ocr.confirm",
    "parse_invoice_document": "expense.submit",
    "confirm_parsed_fields": "ocr.confirm",
    "match_invoice": "reconciliation.run",
    "classify_transactions": "classification.run",
    "update_classification": "classification.reclassify",
    "generate_report": "report.generate",
    "nl_query": "analysis.query",
    "approve_request": "approval.approve",
    "reject_request": "approval.reject",
    "return_for_supplement": "approval.return",
    "prepare_approval_submission_card": "expense.submit",
}

_LOCAL_TOOLS_BY_MODULE_HINT: Final[dict[str, tuple[dict[str, object], ...]]] = {
    "approval_intake": (_APPROVAL_INTAKE_TOOL_SCHEMA,),
}
_EMPTY_TOOL_MODULE_HINTS: Final[frozenset[str]] = frozenset({"forecast", "general"})


def get_tools_for_module(module_hint: str | None) -> list[dict[str, object]]:
    """Return the exact tool schemas allowed for a prompt module.

    中文注释：这是 Copilot/Main Agent 注入 Anthropic `tools` 的唯一筛选层。
    forecast/general 明确返回空列表，把 PRD 07 的 hard constraint 落在 schema 层；
    未知 module 也 fail closed 为空，不回退全集。
    """

    normalized_module_hint = _normalize_module_hint(module_hint)
    if normalized_module_hint in _EMPTY_TOOL_MODULE_HINTS:
        return []
    local_tools = _LOCAL_TOOLS_BY_MODULE_HINT.get(normalized_module_hint)
    if local_tools is not None:
        # 中文注释：approval_intake 是 Main Chat 本地 adapter，不在 skills
        # registry 注册，避免把审批准备和正式审批决策工具混在同一 skill 中。
        return [cast(dict[str, object], deepcopy(tool_schema)) for tool_schema in local_tools]
    module_spec = _TOOLS_BY_MODULE_HINT.get(normalized_module_hint)
    if module_spec is None:
        return []

    skill_name, tool_names = module_spec
    schemas_by_name = {
        str(tool_schema["name"]): tool_schema
        for tool_schema in TOOL_SCHEMAS_BY_SKILL[skill_name]
    }
    return [
        cast(dict[str, object], deepcopy(schemas_by_name[tool_name]))
        for tool_name in tool_names
    ]


def filter_tools_by_allowed_actions(
    tools: list[dict[str, object]],
    *,
    allowed_actions: list[str],
) -> list[dict[str, object]]:
    """按当前 allowed_actions 收窄工具 schema 注入面。

    未知工具（不在 TOOL_REQUIRED_ACTIONS 映射中）默认被过滤掉；
    已知工具需要检查其 required action 是否在 allowed_actions 集合中。
    当 allowed_actions 为空时统一返回空列表。
    """
    if not allowed_actions:
        return []
    allowed_set = set(allowed_actions)
    return [
        tool
        for tool in tools
        if TOOL_REQUIRED_ACTIONS.get(str(tool.get("name", ""))) in allowed_set
    ]


def _normalize_module_hint(module_hint: str | None) -> str:
    if module_hint is None:
        return "general"
    normalized = module_hint.strip().lower()
    return normalized or "general"
