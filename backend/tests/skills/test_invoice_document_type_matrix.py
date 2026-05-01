from keeya_skills.ingestion.invoice_document_type_matrix import (
    NON_VOUCHER_DOCUMENT,
    OCR_FIELD_MATRIX,
    DocumentType,
    classify_document_type,
    has_non_voucher_document_evidence,
    is_allowed_in_formal_flow,
)


def test_ocr_field_matrix_lists_prd_required_fields() -> None:
    """
    测试说明：
    测试场景标识：
    test_ocr_field_matrix_lists_prd_required_fields
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    required_fields = {
        "document_type",
        "supplier_name",
        "invoice_date",
        "amount_ht",
        "tva_amount",
        "amount_ttc",
        "invoice_number",
        "supplier_siren",
        "supplier_tva_no",
    }

    assert required_fields.issubset(set(OCR_FIELD_MATRIX))


def test_classify_document_type_normalizes_explicit_and_legacy_labels() -> None:
    """
    测试说明：
    测试场景标识：
    test_classify_document_type_normalizes_explicit_and_legacy_labels
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    cases: tuple[tuple[dict[str, object], DocumentType], ...] = (
        ({"document_type": "Facture"}, "facture"),
        ({"document_kind": "invoice"}, "facture"),
        ({"document_type": "ReCu"}, "receipt"),
        ({"document_type": "pro forma invoice"}, "proforma"),
        ({"document_type": "Proforma Invoice"}, "proforma"),
        ({"document_type": "Devis"}, "devis"),
        ({"document_type": "cb slip"}, "cb_slip"),
        ({"document_kind": "bon_de_commande"}, "other"),
        ({"document_kind": "withdrawal screenshot"}, "other"),
        ({"document_type": "transfer proof"}, "payment_receipt"),
        ({"document_kind": "bank transfer confirmation"}, "payment_receipt"),
    )

    for payload, expected in cases:
        assert classify_document_type(payload) == expected


def test_classify_document_type_falls_back_to_text_markers() -> None:
    """
    测试说明：
    测试场景标识：
    test_classify_document_type_falls_back_to_text_markers
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    cases: tuple[tuple[dict[str, object], DocumentType], ...] = (
        ({"document_text": "FACTURE FAC-2026-001"}, "facture"),
        ({"document_text": "FACTURE FAC-2026-002\nDevise EUR"}, "facture"),
        ({"document_title": "Ticket CB du 18 mars"}, "cb_slip"),
        ({"ocr_text": "Devis client 2026-03"}, "devis"),
        ({"document_text": "PROFORMA INVOICE PF-2026-001"}, "proforma"),
        ({"text_content": "Purchase order / bon de commande"}, "other"),
        ({"ocr_text": "Withdrawal confirmation for ATM cash withdrawal"}, "other"),
        ({"document_text": "Preuve de virement bancaire execute"}, "other"),
        ({"text_content": "Transaction confirmation page / transfer reference"}, "other"),
    )

    for payload, expected in cases:
        assert classify_document_type(payload) == expected


def test_latvian_prepayment_invoice_is_classified_as_facture() -> None:
    """
    测试说明：
    测试场景标识：
    test_latvian_prepayment_invoice_is_classified_as_facture
    确认 Invoices2021 的 `PRIEKŠAPMAKSAS RĒĶINS` 标题会按正式发票识别，
    避免视觉 OCR 只返回本地化标题时被归入 other / NON_VOUCHER_DOCUMENT。
    """

    assert classify_document_type({"document_kind": "priekšapmaksas rēķins"}) == "facture"
    assert (
        classify_document_type({"document_text": "PRIEKŠAPMAKSAS RĒĶINS LV21/P0342"})
        == "facture"
    )


def test_is_allowed_in_formal_flow_matches_prd_matrix() -> None:
    """
    测试说明：
    测试场景标识：
    test_is_allowed_in_formal_flow_matches_prd_matrix
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    assert is_allowed_in_formal_flow("facture") is True
    assert is_allowed_in_formal_flow("receipt") is True
    assert is_allowed_in_formal_flow("proforma") is False
    assert is_allowed_in_formal_flow("devis") is False
    assert is_allowed_in_formal_flow("cb_slip") is False
    assert is_allowed_in_formal_flow("other") is False
    assert NON_VOUCHER_DOCUMENT == "NON_VOUCHER_DOCUMENT"


def test_non_voucher_document_evidence_requires_explicit_marker() -> None:
    """
    测试说明：
    测试场景标识：
    test_non_voucher_document_evidence_requires_explicit_marker
    确认 other/unknown 只有在出现提现、转账、银行回单等明确 marker 时才升级为非正式凭证。
    若失败通常说明未知低质 OCR 被误判为 NON_VOUCHER_DOCUMENT，或支付佐证 marker 未被识别。
    """

    assert has_non_voucher_document_evidence({"document_kind": "withdrawal screenshot"}) is True
    assert has_non_voucher_document_evidence({"document_text": "Bank transfer proof"}) is True
    assert has_non_voucher_document_evidence({"ocr_text": "Transaction confirmation page"}) is False
    assert has_non_voucher_document_evidence({"document_text": "PROFORMA INVOICE PF-1"}) is True
    assert has_non_voucher_document_evidence({"document_kind": "devis"}) is True
    assert has_non_voucher_document_evidence({"document_kind": "other"}) is False
    assert has_non_voucher_document_evidence({"document_kind": "unknown_camera_upload"}) is False
