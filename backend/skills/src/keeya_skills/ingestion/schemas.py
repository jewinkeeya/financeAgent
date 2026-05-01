"""Anthropic tool schemas for ingestion skill functions."""

from __future__ import annotations

from typing import Final

# 中文注释：schema 只描述模型可填写的业务参数；company、actor、job token
# 等运行时字段继续由后端上下文注入，避免要求 LLM 猜测权限或任务版本信息。
TOOL_SCHEMAS: Final[list[dict[str, object]]] = [
    {
        "name": "parse_bank_statement",
        "description": (
            "Parse a bank statement source file into normalized transaction rows and "
            "checker evidence. Use only after the source file is known."
        ),
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "source_file_id": {
                    "type": "string",
                    "description": "Backend source file id when already visible in context.",
                },
                "detected_format": {
                    "type": "string",
                    "enum": ["pdf", "csv", "ofx", "unknown"],
                    "description": "Optional format hint detected by upload/runtime.",
                },
                "locale": {
                    "type": "string",
                    "description": "Reply or parsing locale hint such as fr-FR or en-US.",
                },
                "language_hints": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "OCR or parser language hints from the runtime.",
                },
                "bank_account_id": {
                    "type": "string",
                    "description": "Optional bank account scope selected by the user.",
                },
                "file_name": {
                    "type": "string",
                    "description": "Original file name when available as a safe hint.",
                },
                "mime_type": {
                    "type": "string",
                    "description": "Source MIME type when already known.",
                },
                "statement_period_hint": {
                    "type": "string",
                    "description": "Optional user-provided period hint for the statement.",
                },
            },
            "required": [],
        },
    },
    {
        "name": "parse_invoice_document",
        "description": (
            "Extract invoice or receipt OCR candidate fields from a source file without "
            "confirming them as business truth."
        ),
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "source_file_id": {
                    "type": "string",
                    "description": "Backend source file id when already visible in context.",
                },
                "detected_format": {
                    "type": "string",
                    "enum": ["pdf", "image", "scan", "text", "unknown"],
                    "description": "Optional source format hint detected by upload/runtime.",
                },
                "locale": {
                    "type": "string",
                    "description": "Reply or OCR locale hint such as fr-FR or en-US.",
                },
                "language_hints": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "OCR provider language hints from runtime context.",
                },
                "document_type_hint": {
                    "type": "string",
                    "description": "User-visible document kind hint, for example invoice.",
                },
                "supplier_name": {
                    "type": "string",
                    "description": "Optional supplier name already visible in safe context.",
                },
                "invoice_number": {
                    "type": "string",
                    "description": "Optional invoice number already visible in safe context.",
                },
                "invoice_date": {
                    "type": "string",
                    "description": "Optional invoice date hint in ISO format.",
                },
                "amount_ttc": {
                    "type": "number",
                    "description": "Optional total amount candidate when user provided it.",
                },
                "currency": {
                    "type": "string",
                    "description": "Optional currency hint, defaulting downstream to EUR.",
                },
            },
            "required": [],
        },
    },
    {
        "name": "confirm_parsed_fields",
        "description": (
            "Confirm or override parsed OCR fields after a human review step. Do not use "
            "for initial OCR extraction."
        ),
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "source_file_id": {
                    "type": "string",
                    "description": "Backend source file id when already visible in context.",
                },
                "confirmed_fields": {
                    "type": "object",
                    "additionalProperties": {
                        "type": ["string", "number", "boolean", "null"]
                    },
                    "description": "Fields explicitly confirmed or corrected by the user.",
                },
                "normalized_values": {
                    "type": "object",
                    "additionalProperties": True,
                    "description": "Optional normalized OCR candidate values from runtime.",
                },
                "override_reason": {
                    "type": "string",
                    "description": "Short reason for manual override when applicable.",
                },
                "locale": {
                    "type": "string",
                    "description": "Reply locale hint such as fr-FR or en-US.",
                },
            },
            "required": ["confirmed_fields"],
        },
    },
]

