"""Anthropic tool schemas for approval skill functions."""

from __future__ import annotations

from typing import Final

_TICKET_SCHEMA: Final[dict[str, object]] = {
    "type": "object",
    "additionalProperties": True,
    "description": "Current approval ticket snapshot supplied by backend context.",
}
_STRING_ARRAY_SCHEMA: Final[dict[str, object]] = {
    "type": "array",
    "items": {"type": "string"},
    "description": "List of string identifiers or labels.",
}


# 中文注释：审批 schema 覆盖 7 个 registry 函数名，但不替代审批状态机。
# ticket/current-node 校验、当前责任人判断和通知计划仍由 service/application 层处理。
TOOL_SCHEMAS: Final[list[dict[str, object]]] = [
    {
        "name": "submit_expense",
        "description": (
            "Submit an employee expense approval request into the controlled approval "
            "workflow."
        ),
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "ticket_id": {
                    "type": "string",
                    "description": "Optional client-visible ticket id; backend may generate it.",
                },
                "source_doc_id": {
                    "type": "string",
                    "description": "Source document or OCR result linked to this expense.",
                },
                "amount_minor": {
                    "type": "integer",
                    "description": "Expense amount in minor currency units.",
                },
                "currency": {
                    "type": "string",
                    "description": "Currency code, defaulting downstream to EUR.",
                },
                "missing_fields": _STRING_ARRAY_SCHEMA,
                "risk_tags": _STRING_ARRAY_SCHEMA,
                "evidence_source_file_ids": _STRING_ARRAY_SCHEMA,
                "manual_payment_ref": {
                    "type": "string",
                    "description": "Optional manual payment reference.",
                },
                # AI 编辑注释：正式 submit tool 也允许携带用途说明，保证非草稿入口
                # 和 Main Chat 草稿入口都能把同一个字段写入审批详情快照。
                "purpose_description": {
                    "type": "string",
                    "description": "Applicant-provided purpose or reason for the expense.",
                },
            },
            "required": ["amount_minor"],
        },
    },
    {
        "name": "submit_external_service_purchase",
        "description": (
            "Submit an external service purchase approval request with vendor and risk "
            "signals."
        ),
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "ticket_id": {
                    "type": "string",
                    "description": "Optional client-visible ticket id; backend may generate it.",
                },
                "source_doc_id": {
                    "type": "string",
                    "description": "Source document linked to this purchase.",
                },
                "amount_minor": {
                    "type": "integer",
                    "description": "Purchase amount in minor currency units.",
                },
                "currency": {
                    "type": "string",
                    "description": "Currency code, defaulting downstream to EUR.",
                },
                "counterparty_name": {
                    "type": "string",
                    "description": "External service vendor or payee name.",
                },
                "is_first_payee": {
                    "type": "boolean",
                    "description": "Whether this payee is new for the company.",
                },
                "is_account_changed": {
                    "type": "boolean",
                    "description": "Whether bank account details changed.",
                },
                "has_budget_anomaly": {
                    "type": "boolean",
                    "description": "Whether purchase appears outside expected budget.",
                },
                # AI 编辑注释：外部服务购买的用途说明同样走 workflow context，
                # 不能只让报销入口保留该字段，否则两类审批详情展示会再次分叉。
                "purpose_description": {
                    "type": "string",
                    "description": "Applicant-provided purpose or reason for the purchase.",
                },
                "risk_tags": _STRING_ARRAY_SCHEMA,
                "evidence_source_file_ids": _STRING_ARRAY_SCHEMA,
            },
            "required": ["amount_minor"],
        },
    },
    {
        "name": "submit_customer_collection",
        "description": (
            "Submit a customer collection (回款) approval request. "
            "Use this for incoming payments, bank receipts, and receivable confirmations."
        ),
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "ticket_id": {
                    "type": "string",
                    "description": "Optional client-visible ticket id; backend may generate it.",
                },
                "source_doc_id": {
                    "type": "string",
                    "description": "Payment receipt or bank transfer confirmation linked to this.",
                },
                "amount_minor": {
                    "type": "integer",
                    "description": "Received amount in minor currency units.",
                },
                "currency": {
                    "type": "string",
                    "description": "Currency code, defaulting downstream to EUR.",
                },
                "counterparty_name": {
                    "type": "string",
                    "description": "Customer or sender name.",
                },
                "receivable_ref": {
                    "type": "string",
                    "description": "Optional reference to the matched receivable.",
                },
                "collection_bank_ref": {
                    "type": "string",
                    "description": "Bank transaction reference for the incoming payment.",
                },
                "matched_invoice_ids": _STRING_ARRAY_SCHEMA,
                "risk_tags": _STRING_ARRAY_SCHEMA,
                "evidence_source_file_ids": _STRING_ARRAY_SCHEMA,
            },
            "required": ["amount_minor"],
        },
    },
    {
        "name": "supplement_expense",
        "description": "Submit requested supplement material for a pending approval ticket.",
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "ticket": _TICKET_SCHEMA,
                "supplement_items": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Supplement items provided by the applicant.",
                },
                "evidence_source_file_ids": _STRING_ARRAY_SCHEMA,
            },
            "required": ["ticket", "supplement_items"],
        },
    },
    {
        "name": "approve_request",
        "description": "Approve the current approval ticket at the active node.",
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "ticket": _TICKET_SCHEMA,
                "comment": {
                    "type": "string",
                    "description": "Optional approval comment.",
                },
                "risk_tags": _STRING_ARRAY_SCHEMA,
                "owner_approval_amount_limit": {
                    "type": "integer",
                    "description": "Optional owner escalation threshold override.",
                },
            },
            "required": ["ticket"],
        },
    },
    {
        "name": "reject_request",
        "description": "Reject the current approval ticket with an explicit reason.",
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "ticket": _TICKET_SCHEMA,
                "comment": {
                    "type": "string",
                    "description": "Required rejection reason visible in audit trail.",
                },
            },
            "required": ["ticket", "comment"],
        },
    },
    {
        "name": "return_for_supplement",
        "description": "Return the current approval ticket to the applicant for supplements.",
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "ticket": _TICKET_SCHEMA,
                "comment": {
                    "type": "string",
                    "description": "Required reason explaining what is missing.",
                },
                "missing_fields": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Specific fields or materials requested from applicant.",
                },
                "return_target_node": {
                    "type": "string",
                    "enum": ["applicant_supplement", "department_review"],
                    "description": "Target node for the return action. Defaults to applicant supplement.",
                },
            },
            "required": ["ticket", "comment"],
        },
    },
    {
        "name": "close_approval",
        "description": "Archive an approved or rejected approval ticket after follow-up is done.",
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "ticket": _TICKET_SCHEMA,
                "comment": {
                    "type": "string",
                    "description": "Optional close or archive note.",
                },
            },
            "required": ["ticket"],
        },
    },
]
