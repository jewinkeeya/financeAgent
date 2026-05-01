from __future__ import annotations

from keeya_skills.base import FunctionHandler
from keeya_skills.ingestion.bank_statement_function_handlers import parse_bank_statement
from keeya_skills.ingestion.invoice_function_handlers import (
    confirm_parsed_fields,
    parse_invoice_document,
)

FUNCTION_REGISTRY: dict[str, FunctionHandler] = {
    "parse_bank_statement": parse_bank_statement,
    "parse_invoice_document": parse_invoice_document,
    "confirm_parsed_fields": confirm_parsed_fields,
}
