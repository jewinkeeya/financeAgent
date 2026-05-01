"""回款审批应收匹配预审测试。"""

from keeya_api.application.approval_collection_precheck import (
    build_collection_receivable_precheck,
)


def test_collection_receivable_precheck_passes_when_core_fields_match() -> None:
    """客户、应收发票、到账金额和银行引用一致时，预审只输出 pass 摘要。"""

    precheck = build_collection_receivable_precheck(
        arguments={
            "amount_minor": 50_000,
            "collection_bank_ref": "BANK-2026-04-001",
            "counterparty_name": "Acme Retail",
            "matched_invoice_ids": ["invoice_collection_1"],
            "receivable_ref": "AR-2026-04",
        },
        precheck={
            "evidence_source_file_ids": ["file_collection_receipt_1"],
            "ocr_evidence_items": [
                {
                    "bank_reference": "BANK-2026-04-001",
                    "invoice_id": "invoice_collection_1",
                    "received_amount": "500.00",
                    "sender_name": "Acme Retail",
                    "source_file_id": "file_collection_receipt_1",
                }
            ],
        },
    )

    assert precheck["status"] == "pass"
    assert precheck["risk_codes"] == []
    assert precheck["matched_fields"]["amount_difference_minor"] == 0


def test_collection_receivable_precheck_explains_customer_invoice_and_amount_mismatch() -> None:
    """客户、应收引用和金额不一致时，预审输出结构化风险原因。"""

    # AI 编辑注释：该 helper 不查询数据库、不读聊天上下文；
    # 只比较审批提交参数和 confirmed evidence 摘要，避免把临时文本当成应收事实。
    precheck = build_collection_receivable_precheck(
        arguments={
            "amount_minor": 50_000,
            "collection_bank_ref": "BANK-2026-04-001",
            "counterparty_name": "Acme Retail",
            "matched_invoice_ids": ["invoice_expected"],
            "receivable_ref": "AR-2026-04",
        },
        precheck={
            "evidence_source_file_ids": ["file_collection_receipt_1"],
            "ocr_evidence_items": [
                {
                    "bank_reference": "BANK-2026-04-001",
                    "invoice_id": "invoice_other",
                    "received_amount": "499.99",
                    "sender_name": "Other Retail",
                    "source_file_id": "file_collection_receipt_1",
                }
            ],
        },
    )

    assert precheck["status"] == "warn"
    assert precheck["risk_codes"] == [
        "collection_customer_mismatch",
        "collection_receivable_reference_mismatch",
        "collection_amount_difference",
    ]
    assert precheck["matched_fields"]["amount_difference_minor"] == 1
