from pathlib import Path

from keeya_skills.ingestion.bank_statement_ofx_parser import parse_ofx
from keeya_skills.ingestion.bank_statement_parser import parse_bank_statement_text

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "bank_statement"


def test_parse_ofx_returns_normalized_transactions_and_statement_metadata() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_ofx_returns_normalized_transactions_and_statement_metadata
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    parsed = parse_ofx((FIXTURE_DIR / "sample_qonto.ofx").read_text())

    assert parsed["transactions"] == [
        {
            "transaction_date": "2024-03-15",
            "description": "CARD SHOP | Ref 42",
            "amount": -12.34,
            "currency": "EUR",
            "transaction_type": "DEBIT",
            "counterparty": "CARD SHOP",
            "reference": "20240315-1",
            "original_currency_amount": None,
            "source_file_id": None,
        },
        {
            "transaction_date": "2024-03-16",
            "description": "CLIENT PAYMENT | INV-42",
            "amount": 200.0,
            "currency": "EUR",
            "transaction_type": "CREDIT",
            "counterparty": "CLIENT PAYMENT",
            "reference": "20240316-2",
            "original_currency_amount": None,
            "source_file_id": None,
        },
    ]
    assert parsed["checker"] == {
        "verification_status": "PASS",
        "reason_codes": [],
        "failure_type": None,
        "checker_message": "OFX parsed deterministically.",
    }
    assert parsed["context"] == {
        "source_format": "ofx",
        "statement_currency": "EUR",
        "transaction_count": 2,
    }


def test_bank_statement_main_parser_uses_ofxparse_and_preserves_transaction_fields() -> None:
    """
    测试说明：
    测试场景标识：
    test_bank_statement_main_parser_uses_ofxparse_and_preserves_transaction_fields
    确认银行流水主 parser 的 OFX 分支调用 ofxparse 结果口径，并保留
    source_file_id / transaction_type / counterparty / reference / currency 到标准交易输出。
    """
    parsed = parse_bank_statement_text(
        detected_format="ofx",
        file_text=(FIXTURE_DIR / "sample_qonto.ofx").read_text(),
        source_file_id="source-ofx-1",
    )

    transactions = [row.normalized_value for row in parsed.normalized_rows]

    assert transactions == [
        {
            "transaction_date": "2024-03-15",
            "description": "CARD SHOP | Ref 42",
            "amount": -12.34,
            "currency": "EUR",
            "transaction_type": "DEBIT",
            "counterparty": "CARD SHOP",
            "reference": "20240315-1",
            "original_currency_amount": None,
            "source_file_id": "source-ofx-1",
        },
        {
            "transaction_date": "2024-03-16",
            "description": "CLIENT PAYMENT | INV-42",
            "amount": 200.0,
            "currency": "EUR",
            "transaction_type": "CREDIT",
            "counterparty": "CLIENT PAYMENT",
            "reference": "20240316-2",
            "original_currency_amount": None,
            "source_file_id": "source-ofx-1",
        },
    ]
