from keeya_api.infra.approval_ocr_evidence_values import public_ocr_evidence_values


def test_public_ocr_evidence_values_exposes_category_suggestion_metadata() -> None:
    """审批卡公开字段应带出分类建议，但不把它升级为正式分类。"""

    payload = public_ocr_evidence_values(
        {
            "amount_ttc": 107.65,
            "category_id": "utilities",
            "currency": "EUR",
            "invoice_date": "2021-05-20",
            "pcg_account": "6061",
            "supplier_name": "Intergaz SIA",
        }
    )

    assert payload["category_id"] == "utilities"
    assert payload["suggested_category_id"] == "utilities"
    assert payload["pcg_account"] == "6061"
    assert payload["suggested_pcg_code"] == "6061"
