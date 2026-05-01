"""Anthropic tool schemas for report generation skill functions."""

from __future__ import annotations

from typing import Final

# 报表 schema 只允许模型表达用户请求的期间、类型和严格模式；
# 企业画像、模板合法性和正式 artifact 写入继续由 reporting service 判定。
TOOL_SCHEMAS: Final[list[dict[str, object]]] = [
    {
        "name": "generate_report",
        "description": (
            "Generate a controlled financial report artifact for the selected period. "
            "The backend performs all calculations and verification."
        ),
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "report_type": {
                    "type": "string",
                    "enum": ["all", "pnl", "bilan", "cash_flow"],
                    "description": "Requested report type; use all when user asks generically.",
                },
                "period": {
                    "type": "string",
                    "description": "Optional compact period alias such as 2026-03 or 2026-Q1.",
                },
                "period_from": {
                    "type": "string",
                    "description": "Inclusive report period start date in ISO format.",
                },
                "period_to": {
                    "type": "string",
                    "description": "Inclusive report period end date in ISO format.",
                },
                "requested_template": {
                    "type": "string",
                    "enum": ["auto", "base", "abrege"],
                    "description": "Optional report template request; backend validates it.",
                },
                "export_format": {
                    "type": "string",
                    "enum": ["pdf", "xlsx"],
                    "description": "Optional export format for preview/finalized artifact metadata.",
                },
                "report_family": {
                    "type": "string",
                    "enum": ["operating", "statutory"],
                    "description": "Operating preview or statutory preparation family.",
                },
                "strict_mode": {
                    "type": "boolean",
                    "description": "Whether missing classification or data gaps must block output.",
                },
                "finalize": {
                    "type": "boolean",
                    "description": "Whether to write a finalized artifact version.",
                },
            },
            "required": ["report_type"],
        },
    }
]
