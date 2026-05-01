"""Anthropic tool schemas for reconciliation and classification skill functions."""

from __future__ import annotations

from typing import Final

# 中文注释：分类/对账 tool schema 保留业务 scope 字段，但不要求模型提供
# company_id；正式公司域继续来自 SkillContext/AuthContext，防止跨租户注入。
TOOL_SCHEMAS: Final[list[dict[str, object]]] = [
    {
        "name": "match_invoice",
        "description": (
            "Match approval tickets, invoices, and bank transactions inside the current "
            "company scope without fabricating reconciliation results."
        ),
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "approval_ticket_id": {
                    "type": "string",
                    "description": "Specific approval ticket to match when selected.",
                },
                "transaction_id": {
                    "type": "string",
                    "description": "Specific bank transaction to match when selected.",
                },
                "batch_mode": {
                    "type": "boolean",
                    "description": "Whether to run the current company batch matching flow.",
                },
            },
            "required": [],
        },
    },
    {
        "name": "classify_transactions",
        "description": (
            "Run controlled PCG classification for transactions in a period. Matching "
            "and deterministic service checks remain in backend code."
        ),
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "period_from": {
                    "type": "string",
                    "description": "Inclusive classification period start date in ISO format.",
                },
                "period_to": {
                    "type": "string",
                    "description": "Inclusive classification period end date in ISO format.",
                },
                "transaction_scope_hint": {
                    "type": "string",
                    "description": "Optional natural-language scope hint for the backend route.",
                },
            },
            "required": ["period_from", "period_to"],
        },
    },
    {
        "name": "update_classification",
        "description": (
            "Apply an explicit manual PCG classification correction to one transaction "
            "and optionally remember the rule for future suggestions."
        ),
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "transaction_id": {
                    "type": "string",
                    "description": "Transaction id selected for manual classification update.",
                },
                "pcg_code": {
                    "type": "string",
                    "description": "Target French PCG account code selected by finance.",
                },
                "reasoning": {
                    "type": "string",
                    "description": "Short human-readable reason for the correction.",
                },
                "apply_to_future": {
                    "type": "boolean",
                    "description": "Whether explicit correction may seed future memory rules.",
                },
            },
            "required": ["transaction_id", "pcg_code"],
        },
    },
]

