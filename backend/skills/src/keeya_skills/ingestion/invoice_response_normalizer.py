from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from json import JSONDecodeError
from typing import cast

MAX_EXCERPT_CHARS = 1024

NORMALIZER_INVALID_JSON = "invalid_json"
NORMALIZER_INVALID_SCHEMA = "invalid_schema"

# 中文注释：provider structured response 只把日期和 TTC 金额设为 schema 必备键。
# supplier_name 仍在 FIELD_KEYS 中保留，但值可为 null，也允许旧 provider 省略。
REQUIRED_RESPONSE_KEYS = ("invoice_date", "amount_ttc")
FIELD_KEYS = (
    "supplier_name",
    "supplier_siren",
    "supplier_tva_no",
    "supplier_address",
    "invoice_number",
    "invoice_date",
    "due_date",
    "amount_ht",
    "tva_rate",
    "tva_amount",
    "amount_ttc",
    "currency",
    "document_type",
    "document_kind",
    "category_id",
    "line_items",
    "parsing_confidence",
    "parsing_notes",
)
TEXT_FIELD_KEYS = {
    "supplier_name",
    "supplier_siren",
    "supplier_tva_no",
    "supplier_address",
    "invoice_number",
    "invoice_date",
    "due_date",
    "currency",
    "document_type",
    "document_kind",
    "category_id",
    "parsing_confidence",
    "parsing_notes",
}
NUMBER_FIELD_KEYS = {"amount_ht", "tva_rate", "tva_amount", "amount_ttc"}
LINE_ITEM_TEXT_KEYS = {"description"}
LINE_ITEM_NUMBER_KEYS = {"quantity", "unit_price", "amount", "tva_rate"}

INVOICE_FIELD_SCHEMA: dict[str, object] = {
    "type": "object",
    "additionalProperties": False,
    "required": list(REQUIRED_RESPONSE_KEYS),
    "properties": {
        "supplier_name": {"type": ["string", "null"]},
        "supplier_siren": {"type": ["string", "null"]},
        "supplier_tva_no": {"type": ["string", "null"]},
        "supplier_address": {"type": ["string", "null"]},
        "invoice_number": {"type": ["string", "null"]},
        "invoice_date": {"type": ["string", "null"]},
        "due_date": {"type": ["string", "null"]},
        "amount_ht": {"type": ["number", "string", "null"]},
        "tva_rate": {"type": ["number", "string", "null"]},
        "tva_amount": {"type": ["number", "string", "null"]},
        "amount_ttc": {"type": ["number", "string", "null"]},
        "currency": {"type": ["string", "null"]},
        "document_type": {"type": ["string", "null"]},
        "document_kind": {"type": ["string", "null"]},
        "category_id": {"type": ["string", "null"]},
        "line_items": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": True,
            },
        },
        "parsing_confidence": {"type": ["string", "null"]},
        "parsing_notes": {"type": ["string", "null"]},
    },
}


@dataclass(frozen=True, slots=True)
class InvoiceResponseNormalizationError(ValueError):
    reason_code: str
    safe_message: str
    redacted_summary: str | None = None

    def __str__(self) -> str:
        return self.safe_message


def empty_invoice_raw_values() -> dict[str, object]:
    return {key: [] if key == "line_items" else None for key in FIELD_KEYS}


def invoice_values_from_response(
    response: object,
    *,
    require_required_keys: bool,
) -> dict[str, object]:
    payload = _response_payload(response)
    return invoice_values_from_payload(payload, require_required_keys=require_required_keys)


def invoice_values_from_payload(
    payload: Mapping[str, object],
    *,
    require_required_keys: bool,
) -> dict[str, object]:
    source = _mapping_source(payload)
    if require_required_keys:
        missing_keys = [key for key in REQUIRED_RESPONSE_KEYS if key not in source]
        if missing_keys:
            raise InvoiceResponseNormalizationError(
                NORMALIZER_INVALID_JSON,
                "Provider JSON response missed required invoice keys.",
                redacted_summary=redacted_response_summary(payload),
            )

    raw_values = empty_invoice_raw_values() if require_required_keys else {}
    for key in FIELD_KEYS:
        if key in source:
            raw_values[key] = _validated_invoice_value(key, source[key])
    if require_required_keys and raw_values.get("parsing_confidence") in (None, ""):
        provider_confidence = _provider_response_confidence_fallback(raw_values)
        if provider_confidence is not None:
            raw_values["parsing_confidence"] = provider_confidence

    document_type = source.get("document_type")
    if (
        not require_required_keys
        and "document_kind" not in raw_values
        and document_type not in (None, "", [], {})
    ):
        raw_values["document_kind"] = _validate_optional_text("document_type", document_type)

    if not raw_values or not any(value not in (None, "", [], {}) for value in raw_values.values()):
        raise InvoiceResponseNormalizationError(
            NORMALIZER_INVALID_JSON,
            "Provider JSON response did not contain invoice fields.",
            redacted_summary=redacted_response_summary(payload),
        )
    return raw_values


def _provider_response_confidence_fallback(raw_values: Mapping[str, object]) -> str | None:
    # 中文注释：部分视觉 OCR provider 会漏掉 prompt 中的可选 `parsing_confidence`，
    # 但已经返回 schema 必需的日期和含税金额。这里只补保守 medium，保证
    # `ocr_confidence` 列可筛选；它仍是解释信号，不参与 checker 或 confirmed 事实判定。
    if all(raw_values.get(key) not in (None, "", [], {}) for key in REQUIRED_RESPONSE_KEYS):
        return "medium"
    return None


def redacted_response_summary(response: object | None) -> str | None:
    if response is None:
        return None
    if isinstance(response, str):
        return _safe_text_response_summary(response)
    if isinstance(response, Mapping):
        return _safe_mapping_response_summary(response)
    parsed = getattr(response, "parsed", None)
    if isinstance(parsed, Mapping):
        return _safe_mapping_response_summary(parsed)
    text = getattr(response, "text", None)
    if isinstance(text, str):
        return _safe_text_response_summary(text)
    return f"object_response_type={type(response).__name__}"


def safe_error_summary(raw_summary: str | None) -> str | None:
    if raw_summary is None:
        return None
    if raw_summary.startswith(("missing_", "unsupported_provider:", "simulated_")):
        return truncate_summary(raw_summary)
    return _safe_text_response_summary(raw_summary)


def truncate_summary(value: object | None) -> str | None:
    if value is None:
        return None
    return str(value)[:MAX_EXCERPT_CHARS]


def _response_payload(response: object) -> Mapping[str, object]:
    if isinstance(response, Mapping):
        return cast(Mapping[str, object], response)
    parsed = getattr(response, "parsed", None)
    if isinstance(parsed, Mapping):
        return cast(Mapping[str, object], parsed)
    text = response if isinstance(response, str) else getattr(response, "text", None)
    if not isinstance(text, str) or not text.strip():
        raise InvoiceResponseNormalizationError(
            NORMALIZER_INVALID_JSON,
            "Provider response did not contain JSON text.",
            redacted_summary=redacted_response_summary(response),
        )
    try:
        payload = json.loads(text)
    except JSONDecodeError as exc:
        raise InvoiceResponseNormalizationError(
            NORMALIZER_INVALID_JSON,
            "Provider response was not valid JSON.",
            redacted_summary=truncate_summary(f"text_response_length={len(text)}"),
        ) from exc
    if not isinstance(payload, Mapping):
        raise InvoiceResponseNormalizationError(
            NORMALIZER_INVALID_JSON,
            "Provider JSON response must be an object.",
            redacted_summary=truncate_summary(f"json_response_type={type(payload).__name__}"),
        )
    return cast(Mapping[str, object], payload)


def _mapping_source(payload: Mapping[str, object]) -> Mapping[str, object]:
    for key in ("raw_values", "extracted_fields", "structured_output"):
        value = payload.get(key)
        if isinstance(value, Mapping):
            return cast(Mapping[str, object], value)
    return payload


def _validated_invoice_value(key: str, value: object) -> object:
    if key in TEXT_FIELD_KEYS:
        return _validate_optional_text(key, value)
    if key in NUMBER_FIELD_KEYS:
        return _validate_optional_number(key, value)
    if key == "line_items":
        return _validate_line_items(value)
    return value


def _validate_optional_text(key: str, value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    raise _invalid_schema_error(key)


def _validate_optional_number(key: str, value: object) -> int | float | str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise _invalid_schema_error(key)
    if isinstance(value, (int, float, str)):
        return value
    raise _invalid_schema_error(key)


def _validate_line_items(value: object) -> list[dict[str, object]]:
    if value is None:
        return []
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise _invalid_schema_error("line_items")
    line_items: list[dict[str, object]] = []
    for item in value:
        if not isinstance(item, Mapping):
            raise _invalid_schema_error("line_items")
        line_items.append(_validate_line_item(item))
    return line_items


def _validate_line_item(item: Mapping[object, object]) -> dict[str, object]:
    normalized_item: dict[str, object] = {}
    for key in LINE_ITEM_TEXT_KEYS:
        if key in item:
            normalized_item[key] = _validate_optional_text(key, item[key])
    for key in LINE_ITEM_NUMBER_KEYS:
        if key in item:
            normalized_item[key] = _validate_optional_number(key, item[key])
    return normalized_item


def _invalid_schema_error(field_name: str) -> InvoiceResponseNormalizationError:
    # 中文注释：这里只暴露字段名和类型错误，不回显 provider 原始值。
    # provider 原文可能包含发票明细或 API 诊断，进入 trace 前必须保持脱敏。
    return InvoiceResponseNormalizationError(
        NORMALIZER_INVALID_SCHEMA,
        f"Provider response field {field_name} has invalid type.",
        redacted_summary=f"invalid_schema_field={field_name}",
    )


def _safe_text_response_summary(text: str) -> str:
    try:
        payload = json.loads(text)
    except JSONDecodeError:
        return f"text_response_length={len(text)}"
    if isinstance(payload, Mapping):
        return _safe_mapping_response_summary(payload)
    return f"json_response_type={type(payload).__name__}"


def _safe_mapping_response_summary(payload: Mapping[str, object]) -> str:
    excerpt = truncate_summary(
        json.dumps(
            {"json_object_keys": sorted(str(key) for key in payload)},
            ensure_ascii=False,
        )
    )
    return "" if excerpt is None else excerpt
