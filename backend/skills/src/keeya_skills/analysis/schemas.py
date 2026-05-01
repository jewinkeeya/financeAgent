"""Anthropic tool schemas for controlled analysis query skill functions."""

from __future__ import annotations

from typing import Final

# 中文注释：nl_query 只能承接受控只读查询意图；forecast/测算请求由
# module dispatch hard constraint 返回空 tools，不能包装成 question 绕入本 schema。
TOOL_SCHEMAS: Final[list[dict[str, object]]] = [
    {
        "name": "nl_query",
        "description": (
            "Run a controlled read-only data query for trends, rankings, share, or "
            "breakdowns. Do not use for forecasts or report generation."
        ),
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "question": {
                    "type": "string",
                    "description": "The user's data question in natural language.",
                },
                "period_from": {
                    "type": "string",
                    "description": "Optional query period start date in ISO format.",
                },
                "period_to": {
                    "type": "string",
                    "description": "Optional query period end date in ISO format.",
                },
                "visualization": {
                    "type": "string",
                    "description": "Optional visualization request such as table or chart.",
                },
                "sql_draft": {
                    "type": "string",
                    "description": "Optional SQL draft only when produced by a guarded planner.",
                },
            },
            "required": ["question"],
        },
    }
]

