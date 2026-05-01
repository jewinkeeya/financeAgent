import unicodedata
from collections.abc import Mapping
from typing import Final, Literal

DocumentType = Literal[
    "facture", "receipt", "proforma", "devis", "cb_slip", "payment_receipt", "other"
]

NON_VOUCHER_DOCUMENT: Final[str] = "NON_VOUCHER_DOCUMENT"
OCR_FIELD_MATRIX: Final[tuple[str, ...]] = (
    "document_type",
    "supplier_name",
    "invoice_date",
    "amount_ht",
    "tva_amount",
    "amount_ttc",
    "invoice_number",
    "supplier_siren",
    "supplier_tva_no",
)
TEXT_FALLBACK_KEYS: Final[tuple[str, ...]] = (
    "document_title",
    "document_text",
    "ocr_text",
    "ocr_raw_text",
    "text_content",
    "title",
)
# 中文注释：这里的 alias 只做”已有 canonical 类型”的归一，不新增共享枚举。
# payment_receipt 是一等公民凭证类型，银行回单、转账证明、到账确认等均映射至此。
# 提现截图、ATM 取款等仍为 `other`（NON_VOUCHER_DOCUMENT）。
ALIASES: Final[dict[str, DocumentType]] = {
    "facture": "facture",
    "invoice": "facture",
    "prepayment_invoice": "facture",
    "advance_invoice": "facture",
    "prieksapmaksas_rekins": "facture",
    "rekins": "facture",
    "receipt": "receipt",
    "recu": "receipt",
    "ticket": "receipt",
    "ticket_de_caisse": "receipt",
    "proforma": "proforma",
    "proforma_invoice": "proforma",
    "pro_forma": "proforma",
    "pro_forma_invoice": "proforma",
    "devis": "devis",
    "quote": "devis",
    "quotation": "devis",
    "cb_slip": "cb_slip",
    "ticket_cb": "cb_slip",
    "card_slip": "cb_slip",
    "other": "other",
    "autre": "other",
    "unknown": "other",
    "bon_de_commande": "other",
    "purchase_order": "other",
    "withdrawal": "other",
    "withdrawal_screenshot": "other",
    "withdrawal_confirmation": "other",
    "cash_withdrawal": "other",
    "atm_withdrawal": "other",
    "retrait": "other",
    "retrait_dab": "other",
    # 到账凭证 / 银行回单 / 转账证明 → payment_receipt（回款审批一等公民凭证）
    "transfer_proof": "payment_receipt",
    "transfer_confirmation": "payment_receipt",
    "bank_transfer_confirmation": "payment_receipt",
    "transaction_confirmation": "payment_receipt",
    "transaction_confirmation_page": "payment_receipt",
    "payment_confirmation": "payment_receipt",
    "payment_proof": "payment_receipt",
    "proof_of_payment": "payment_receipt",
    "remittance_proof": "payment_receipt",
    "bank_receipt": "payment_receipt",
    "bank_advice": "payment_receipt",
    "preuve_de_virement": "payment_receipt",
    "confirmation_de_virement": "payment_receipt",
    "virement_bancaire": "payment_receipt",
    "avis_de_virement": "payment_receipt",
    "payment_receipt": "payment_receipt",
}
_NON_VOUCHER_DOCUMENT_TYPES: Final[frozenset[DocumentType]] = frozenset(
    {"proforma", "devis", "cb_slip"}
)
_OTHER_NON_VOUCHER_MARKERS: Final[tuple[str, ...]] = (
    "bon_de_commande",
    "purchase_order",
    "withdrawal",
    "cash_withdrawal",
    "atm_withdrawal",
    "retrait",
    # 中文注释：bank_transfer / wire_transfer 无法精确对应 payment_receipt，
    # 保留为 other 非正式凭证 marker。
    "bank_transfer",
    "wire_transfer",
)


def classify_document_type(raw_ocr_json: Mapping[str, object]) -> DocumentType:
    for key in ("document_type", "document_kind"):
        doc_type = _coerce_document_type(raw_ocr_json.get(key))
        if doc_type is not None:
            return doc_type

    for key in TEXT_FALLBACK_KEYS:
        doc_type = _infer_from_text(raw_ocr_json.get(key))
        if doc_type is not None:
            return doc_type

    return "other"


def is_allowed_in_formal_flow(doc_type: DocumentType) -> bool:
    return doc_type in {"facture", "receipt"}


def is_voucher_document(doc_type: DocumentType) -> bool:
    """判断文档类型是否为正式凭证（不触发 NON_VOUCHER_DOCUMENT 降级）。

    `payment_receipt` 作为回款凭证一等公民，与 `facture` / `receipt` 一样，
    不应被 checker 识别为 NON_VOUCHER_DOCUMENT。
    """
    return doc_type not in _NON_VOUCHER_DOCUMENT_TYPES and doc_type != "other"


def has_non_voucher_document_evidence(raw_ocr_json: Mapping[str, object]) -> bool:
    """判断 OCR payload 是否包含明确的非正式凭证证据。"""

    # 中文注释：不能把所有 `other` 或任意未知 document_kind 都升级为
    # NON_VOUCHER_DOCUMENT。只有类型 alias 或 OCR 文本命中报价/订单/提现/转账等
    # 明确 marker 时才返回 True，避免低质量 OCR 被错误引导到 mark_invalid。
    for key in ("document_type", "document_kind", *TEXT_FALLBACK_KEYS):
        normalized = _normalize_label(raw_ocr_json.get(key))
        if normalized is not None and _is_non_voucher_marker(normalized):
            return True
    return False


def _coerce_document_type(value: object) -> DocumentType | None:
    normalized = _normalize_label(value)
    if normalized is None:
        return None
    if normalized in ALIASES:
        return ALIASES[normalized]
    return _infer_from_normalized_text(normalized)


def _infer_from_text(value: object) -> DocumentType | None:
    normalized = _normalize_label(value)
    if normalized is None:
        return None
    return _infer_from_normalized_text(normalized)


def _infer_from_normalized_text(text: str) -> DocumentType | None:
    if "proforma" in text or "pro_forma" in text:
        return "proforma"
    if _has_any_token(text, ("devis", "quotation", "quote")):
        return "devis"
    if _has_other_non_voucher_marker(text):
        return "other"
    if _has_any_token(text, ("payment_receipt", "bank_receipt", "proof_of_payment",
                             "remittance_proof", "payment_proof", "avis_de_virement",
                             "preuve_de_virement", "virement_bancaire")):
        return "payment_receipt"
    if "payment_receipt" in text or "bank_receipt" in text:
        return "payment_receipt"
    if "ticket_cb" in text or "cb_slip" in text or "card_slip" in text:
        return "cb_slip"
    if "receipt" in text or "recu" in text or "ticket" in text:
        return "receipt"
    if _has_any_token(text, ("rekins", "invoice")):
        # 中文注释：拉脱维亚语 `rēķins` 会被重音折叠成 `rekins`；
        # `priekšapmaksas rēķins` 是预付款发票，不能按 proforma/devis
        # 误降级为 NON_VOUCHER_DOCUMENT。
        return "facture"
    if "facture" in text or "invoice" in text:
        return "facture"
    return None


def _is_non_voucher_marker(text: str) -> bool:
    doc_type = ALIASES.get(text) or _infer_from_normalized_text(text)
    if doc_type in _NON_VOUCHER_DOCUMENT_TYPES:
        return True
    return _has_other_non_voucher_marker(text)


def _has_other_non_voucher_marker(text: str) -> bool:
    return any(marker in text for marker in _OTHER_NON_VOUCHER_MARKERS)


def _has_any_token(text: str, tokens: tuple[str, ...]) -> bool:
    parts = tuple(part for part in text.split("_") if part)
    return any(token in parts for token in tokens)


def _normalize_label(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip().lower()
    if not text:
        return None

    normalized = unicodedata.normalize("NFKD", text)
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii")
    return "_".join(ascii_text.replace("-", " ").split())


__all__ = [
    "DocumentType",
    "NON_VOUCHER_DOCUMENT",
    "OCR_FIELD_MATRIX",
    "classify_document_type",
    "has_non_voucher_document_evidence",
    "is_allowed_in_formal_flow",
    "is_voucher_document",
]
