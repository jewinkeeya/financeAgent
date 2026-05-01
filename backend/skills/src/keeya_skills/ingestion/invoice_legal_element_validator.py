import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Final, Literal

from keeya_skills.ingestion.invoice_document_type_matrix import (
    NON_VOUCHER_DOCUMENT,
    classify_document_type,
    is_allowed_in_formal_flow,
)

RuleStatus = Literal["PASS", "WARN", "FAIL"]

LEGAL_ELEMENT_RISK: Final[str] = "LEGAL_ELEMENT_RISK"
AMOUNT_INCONSISTENCY_FAIL: Final[str] = "AMOUNT_INCONSISTENCY_FAIL"
TVA_RATE_OUT_OF_RANGE: Final[str] = "TVA_RATE_OUT_OF_RANGE"
EUROPEAN_TVA_RATE_PROFILES: Final[dict[str, frozenset[Decimal]]] = {
    "FR": frozenset({Decimal("20"), Decimal("10"), Decimal("5.5"), Decimal("2.1")}),
    "LV": frozenset({Decimal("21"), Decimal("12"), Decimal("5"), Decimal("0")}),
    "PT": frozenset({Decimal("23"), Decimal("13"), Decimal("6"), Decimal("0")}),
}
EUROPEAN_REFERENCE_TVA_RATES: Final[frozenset[Decimal]] = frozenset(
    rate for profile in EUROPEAN_TVA_RATE_PROFILES.values() for rate in profile
)
TAX_JURISDICTION_KEYS: Final[tuple[str, ...]] = (
    "tax_jurisdiction",
    "vat_jurisdiction",
    "tax_country_code",
)
AMOUNT_TOLERANCE: Final[Decimal] = Decimal("0.01")
SIRET_PATTERN: Final[re.Pattern[str]] = re.compile(r"^\d{14}$")
SIREN_PATTERN: Final[re.Pattern[str]] = re.compile(r"^\d{9}$")
TVA_PATTERN: Final[re.Pattern[str]] = re.compile(r"^FR[0-9A-Z]{2}\d{9}$")


@dataclass(frozen=True, slots=True)
class RuleResult:
    rule_name: str
    status: RuleStatus
    reason_codes: tuple[str, ...] = ()
    details: str | None = None


@dataclass(frozen=True, slots=True)
class LegalElementResult:
    status: RuleStatus
    reason_codes: tuple[str, ...]
    rule_results: tuple[RuleResult, ...]


def validate_legal_elements(ocr_json: Mapping[str, object]) -> LegalElementResult:
    rule_results = (
        _document_type_rule(ocr_json),
        _supplier_identifier_rule(ocr_json),
        _supplier_tva_rule(ocr_json),
        _invoice_number_rule(ocr_json),
        _amount_triangle_rule(ocr_json),
        _tva_rate_rule(ocr_json),
    )
    return LegalElementResult(
        status=_aggregate_status(rule_results),
        reason_codes=_aggregate_reason_codes(rule_results),
        rule_results=rule_results,
    )


def _document_type_rule(ocr_json: Mapping[str, object]) -> RuleResult:
    doc_type = classify_document_type(ocr_json)
    if is_allowed_in_formal_flow(doc_type):
        return RuleResult("document_type", "PASS", details=f"document_type={doc_type}")
    return RuleResult(
        "document_type",
        "FAIL",
        (NON_VOUCHER_DOCUMENT,),
        f"document_type={doc_type}",
    )


def _supplier_identifier_rule(ocr_json: Mapping[str, object]) -> RuleResult:
    supplier_identifier = _first_text(ocr_json, ("supplier_siren", "supplier_siret", "siret"))
    if supplier_identifier is None:
        return RuleResult(
            "supplier_identifier",
            "PASS",
            details="supplier identifier optional and missing",
        )
    if SIRET_PATTERN.fullmatch(supplier_identifier):
        return RuleResult("supplier_identifier", "PASS")
    if SIREN_PATTERN.fullmatch(supplier_identifier):
        return RuleResult(
            "supplier_identifier",
            "PASS",
            details="9-digit SIREN retained as optional supplier metadata",
        )
    return RuleResult(
        "supplier_identifier",
        "PASS",
        details="supplier identifier format not enforced for OCR checker",
    )


def _supplier_tva_rule(ocr_json: Mapping[str, object]) -> RuleResult:
    supplier_tva_no = _first_text(ocr_json, ("supplier_tva_no", "supplier_vat_no", "tva_no"))
    if supplier_tva_no is None:
        return RuleResult(
            "supplier_tva_no",
            "PASS",
            details="supplier TVA number optional and missing",
        )

    if TVA_PATTERN.fullmatch(supplier_tva_no.upper()):
        return RuleResult("supplier_tva_no", "PASS")

    return RuleResult(
        "supplier_tva_no",
        "PASS",
        details="supplier TVA number format not enforced for OCR checker",
    )


def _invoice_number_rule(ocr_json: Mapping[str, object]) -> RuleResult:
    invoice_number = _first_text(ocr_json, ("invoice_number",))
    if invoice_number is not None:
        return RuleResult("invoice_number", "PASS")
    return RuleResult(
        "invoice_number",
        "WARN",
        (LEGAL_ELEMENT_RISK,),
        "invoice number missing",
    )


def _amount_triangle_rule(ocr_json: Mapping[str, object]) -> RuleResult:
    amount_ttc = _to_decimal(ocr_json.get("amount_ttc"))
    amount_ht = _to_decimal(ocr_json.get("amount_ht"))
    tva_amount = _to_decimal(ocr_json.get("tva_amount"))

    if amount_ttc is None or amount_ht is None or tva_amount is None:
        return RuleResult("amount_triangle", "PASS", details="amount triangle not evaluable")

    difference = (amount_ttc - amount_ht - tva_amount).copy_abs()
    if difference > AMOUNT_TOLERANCE:
        # 中文注释：HT/TVA/TTC 可能在 OCR 或凭证上不完整，金额三角只保留诊断，
        # 不再作为凭证识别硬失败条件，避免阻断已有 TTC 与日期的可用发票。
        return RuleResult(
            "amount_triangle",
            "PASS",
            (),
            f"amount triangle mismatch ignored; difference={difference}",
        )
    return RuleResult("amount_triangle", "PASS")


def _tva_rate_rule(ocr_json: Mapping[str, object]) -> RuleResult:
    tva_rate = _to_decimal(ocr_json.get("tva_rate"))
    if tva_rate is None:
        return RuleResult("tva_rate", "PASS", details="tva rate missing")

    tax_jurisdiction = _tax_jurisdiction(ocr_json)
    if tax_jurisdiction is None:
        # 中文注释：欧洲市场不能在未识别国家/税务辖区时默认套用法国 TVA 档位。
        # 这里保留税率作为候选诊断信息，但不产生 WARN，避免 0%、21%、23%
        # 等常见欧盟场景被误推人工复核。
        return RuleResult(
            "tva_rate",
            "PASS",
            details=f"tva_rate={tva_rate}; tax jurisdiction unknown",
        )

    profile = EUROPEAN_TVA_RATE_PROFILES.get(tax_jurisdiction)
    if profile is None:
        return RuleResult(
            "tva_rate",
            "PASS",
            details=f"tva_rate={tva_rate}; no tax profile for {tax_jurisdiction}",
        )
    if tva_rate in profile:
        return RuleResult(
            "tva_rate",
            "PASS",
            details=f"tva_rate={tva_rate}; tax_jurisdiction={tax_jurisdiction}",
        )
    if tva_rate in EUROPEAN_REFERENCE_TVA_RATES:
        return RuleResult(
            "tva_rate",
            "PASS",
            details=(
                f"tva_rate={tva_rate}; outside {tax_jurisdiction} profile "
                "but present in European reference rates"
            ),
        )
    return RuleResult(
        "tva_rate",
        "WARN",
        (TVA_RATE_OUT_OF_RANGE,),
        f"tva_rate={tva_rate}; tax_jurisdiction={tax_jurisdiction}",
    )


def _tax_jurisdiction(ocr_json: Mapping[str, object]) -> str | None:
    # 中文注释：当前 OCR payload 还没有稳定国家识别字段，所以只信任显式传入
    # 的 tax_jurisdiction/vat_jurisdiction/tax_country_code。供应商 TVA 前缀或
    # 文件语言不能直接当作税务辖区，否则跨境发票会再次被单国规则误判。
    for key in TAX_JURISDICTION_KEYS:
        value = ocr_json.get(key)
        if value is None:
            continue
        jurisdiction = str(value).strip().upper()
        if len(jurisdiction) == 2 and jurisdiction.isalpha():
            return jurisdiction
    return None


def _aggregate_status(rule_results: tuple[RuleResult, ...]) -> RuleStatus:
    if any(rule.status == "FAIL" for rule in rule_results):
        return "FAIL"
    if any(rule.status == "WARN" for rule in rule_results):
        return "WARN"
    return "PASS"


def _aggregate_reason_codes(rule_results: tuple[RuleResult, ...]) -> tuple[str, ...]:
    reason_codes: list[str] = []
    for rule in rule_results:
        for reason_code in rule.reason_codes:
            if reason_code not in reason_codes:
                reason_codes.append(reason_code)
    return tuple(reason_codes)


def _first_text(ocr_json: Mapping[str, object], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        value = ocr_json.get(key)
        if value is None:
            continue
        text = str(value).strip()
        if text:
            return text
    return None


def _to_decimal(value: object) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


__all__ = [
    "AMOUNT_INCONSISTENCY_FAIL",
    "LEGAL_ELEMENT_RISK",
    "LegalElementResult",
    "NON_VOUCHER_DOCUMENT",
    "RuleResult",
    "TVA_RATE_OUT_OF_RANGE",
    "validate_legal_elements",
]
