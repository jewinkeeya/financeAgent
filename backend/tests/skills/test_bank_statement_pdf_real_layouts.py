from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import cast

from keeya_skills.context import SkillContext
from keeya_skills.ingestion.bank_statement_service import run_parse_bank_statement


def _build_context() -> SkillContext:
    # 中文注释：这些样例模拟真实银行 PDF 的 text-layer 输出，入口角色保持
    # finance/desktop，避免把权限或渠道差异混入 parser 行为断言。
    return SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )


def _parse_pdf_text(file_text: str) -> dict[str, object]:
    result = run_parse_bank_statement(
        _build_context(),
        {
            "source_file_id": "pdf-real-layout-fixture",
            "file_name": "statement.pdf",
            "mime_type": "application/pdf",
            "file_text": file_text,
        },
    )
    assert result.status == "succeeded"
    return dict(result.payload)


def _transactions(payload: Mapping[str, object]) -> list[dict[str, object]]:
    return [
        dict(cast(Mapping[str, object], row))
        for row in cast(Sequence[object], payload["transactions"])
    ]


def _checker(payload: Mapping[str, object]) -> dict[str, object]:
    return dict(cast(Mapping[str, object], payload["checker"]))


def test_pdf_parser_handles_cyrillic_multiline_debit_credit_rows() -> None:
    """
    测试说明：
    测试场景标识：
    test_pdf_parser_handles_cyrillic_multiline_debit_credit_rows
    覆盖 AiTestingFile 俄语 / 拉脱维亚银行 PDF 的核心 text-layer 形态：
    `dd.mm.yy` 日期、交易说明跨行、借方/贷方金额列，以及入账/出账符号推断。
    """
    payload = _parse_pdf_text(
        """--- PAGE 1 ---
Дата Вид
Детали сделки Номер платежа Банк. номер транз. Дебет Кредит
01.08.19 ПЛАТА ЗА КАРТОЧКУ
490848******4551  ET192130157940 3.60
13.08.19 ВХОДЯЩИЙ ПЛАТЕЖ ПО СВИФТУ
PAYMENT FOR GOODS
WOORI BANK, SEOUL  FT19225GK7MY  800.00
13.08.19 КОМИССИЯ ЗА ВХОД. SWIFT ПЛАТЕЖ RFI98019022562 FT19225GK7MY 3.00
"""
    )

    assert _checker(payload)["verification_status"] == "PASS"
    rows = _transactions(payload)
    assert rows == [
        {
            "transaction_date": "2019-08-01",
            "description": "ПЛАТА ЗА КАРТОЧКУ 490848******4551",
            "amount": -3.6,
            "currency": "EUR",
            "source_file_id": "pdf-real-layout-fixture",
            "reference": "ET192130157940",
        },
        {
            "transaction_date": "2019-08-13",
            "description": "ВХОДЯЩИЙ ПЛАТЕЖ ПО СВИФТУ PAYMENT FOR GOODS WOORI BANK, SEOUL",
            "amount": 800.0,
            "currency": "EUR",
            "source_file_id": "pdf-real-layout-fixture",
            "reference": "FT19225GK7MY",
        },
        {
            "transaction_date": "2019-08-13",
            "description": "КОМИССИЯ ЗА ВХОД. SWIFT ПЛАТЕЖ",
            "amount": -3.0,
            "currency": "EUR",
            "source_file_id": "pdf-real-layout-fixture",
            "reference": "FT19225GK7MY",
        },
    ]


def test_pdf_parser_handles_us_statement_checks_and_month_first_dates() -> None:
    """
    测试说明：
    测试场景标识：
    test_pdf_parser_handles_us_statement_checks_and_month_first_dates
    覆盖 final_bundle `bankpdf_1.pdf` 的美式月/日日期、checks 双栏表和
    Other Debits 区块；这些行必须产生负数支出，不能因欧式日期推断失败。
    """
    payload = _parse_pdf_text(
        """--- PAGE 1 ---
April 30, 2024
Deposits/Other Credits
04/01/2024 Deposit 1,070.98
Checks listed in numerical order
13568 04/05 4,041.13 13638 04/19 500.00
--- PAGE 2 ---
Other Debits
04/02/2024 ACH Payment FEDERAL TAX DEPOSIT 4,265.09
"""
    )

    assert _checker(payload)["verification_status"] == "PASS"
    rows = _transactions(payload)
    assert [row["transaction_date"] for row in rows] == [
        "2024-04-01",
        "2024-04-05",
        "2024-04-19",
        "2024-04-02",
    ]
    assert [row["amount"] for row in rows] == [1070.98, -4041.13, -500.0, -4265.09]


def test_pdf_parser_handles_cibc_month_name_rows_with_carried_date() -> None:
    """
    测试说明：
    测试场景标识：
    test_pdf_parser_handles_cibc_month_name_rows_with_carried_date
    覆盖 final_bundle `bankpdf_2.pdf` 的英文月份日期和同日多行交易：
    后续无日期行要沿用上一条交易日期，但 opening/closing balance 不得入账。
    """
    payload = _parse_pdf_text(
        """--- PAGE 1 ---
CIBC Account Statement
COMPANY NAME For Dec 1 to Dec 31, 2022
Transaction details
Date Description Withdrawals ($) Deposits ($) Balance ($)
Dec 1 Opening balance $33,781.82
Dec 30 ACCOUNT FEE 4.00 33,777.82
BALANCE FEE WAIVER 4.00 33,781.82
PAPER STMNT FEE 3.50 33,778.32
Closing balance $33,778.32
"""
    )

    assert _checker(payload)["verification_status"] == "PASS"
    rows = _transactions(payload)
    assert [row["transaction_date"] for row in rows] == [
        "2022-12-30",
        "2022-12-30",
        "2022-12-30",
    ]
    assert [row["amount"] for row in rows] == [-4.0, 4.0, -3.5]


def test_pdf_parser_handles_credit_debit_balance_table() -> None:
    """
    测试说明：
    测试场景标识：
    test_pdf_parser_handles_credit_debit_balance_table
    覆盖 final_bundle `bankpdf_3.pdf` 的 `Date Item Credit Debit Balance` 表格；
    debit 行应为负数、credit 行应为正数，closing balance 行不得生成交易。
    """
    payload = _parse_pdf_text(
        """--- PAGE 1 ---
Date Item Credit Debit Balance
01.05.2021 ATM 20.00 21,257
10.05.2021 Transfer 100.00 21,357
30.05.2021 Closing balance 22,327
"""
    )

    assert _checker(payload)["verification_status"] == "PASS"
    rows = _transactions(payload)
    assert rows == [
        {
            "transaction_date": "2021-05-01",
            "description": "ATM",
            "amount": -20.0,
            "currency": "EUR",
            "source_file_id": "pdf-real-layout-fixture",
            "balance": 21257.0,
        },
        {
            "transaction_date": "2021-05-10",
            "description": "Transfer",
            "amount": 100.0,
            "currency": "EUR",
            "source_file_id": "pdf-real-layout-fixture",
            "balance": 21357.0,
        },
    ]


def test_pdf_parser_does_not_merge_us_footer_totals_into_returned_check_fee() -> None:
    """
    测试说明：
    测试场景标识：
    test_pdf_parser_does_not_merge_us_footer_totals_into_returned_check_fee
    覆盖 final_bundle `bankpdf_1.pdf` 的 Other Debits 页尾：Returned Check Fee
    后面紧跟 Total This Period / Year-to-Date footer。footer 不是交易明细，不能
    被合并进 Returned Check Fee 的 description，也不能把 year-to-date total 当余额。
    """
    payload = _parse_pdf_text(
        """--- PAGE 2 ---
Other Debits
04/02/2024 ACH Payment FEDERAL TAX DEPOSIT 4,265.09
04/15/2024 Returned Check Fee 5.00
Total For | Total
This Period | Year-to-Date
Total Overdraft Fees $ - | $ -
Total Returned Item Fees $ 5.00 | $ 30.00
Page 2 of 2
"""
    )

    assert _checker(payload)["verification_status"] == "PASS"
    rows = _transactions(payload)
    assert rows == [
        {
            "transaction_date": "2024-04-02",
            "description": "ACH Payment FEDERAL TAX DEPOSIT",
            "amount": -4265.09,
            "currency": "EUR",
            "source_file_id": "pdf-real-layout-fixture",
        },
        {
            "transaction_date": "2024-04-15",
            "description": "Returned Check Fee",
            "amount": -5.0,
            "currency": "EUR",
            "source_file_id": "pdf-real-layout-fixture",
        },
    ]


def test_pdf_parser_deduplicates_cyrillic_credit_fee_summary_echo() -> None:
    """
    测试说明：
    测试场景标识：
    test_pdf_parser_deduplicates_cyrillic_credit_fee_summary_echo
    覆盖 AiTestingFile 俄语 / 拉脱维亚银行 PDF 的同一“信用使用费/罚息”
    在交易明细区和页尾表格区重复出现的形态。parser 只能输出一条支出，
    不能把页尾 echo 解析成同金额正数交易。
    """
    payload = _parse_pdf_text(
        """--- PAGE 1 ---
Дата Вид
Детали сделки Номер платежа Банк. номер транз. Дебет Кредит
31.01.20 ПЛАТА ЗА ПОЛЬЗОВАНИЕ КРЕДИТОМ
Дата валютирования: 01.02.20
Штрафные санкции: ставка 63, сумма 0.41  439559993-20200131 0.41
Персональный код/Номер документа: 50203066901
Номер счета (IBAN): LV36PARX0020234980001
Вид
Дата Номер платежа Банк. номер транз. Дебет Кредит
Детали сделки
ПЛАТА ЗА ПОЛЬЗОВАНИЕ КРЕДИТОМ
31.01.20 Дата валютирования: 01.02.20 439559993-20200131 0.41
Штрафные санкции: ставка 63, сумма 0.41
Оборот по дебету: 70.39
Оборот по кредиту: 70.00
"""
    )

    rows = _transactions(payload)
    expected_description = (
        "ПЛАТА ЗА ПОЛЬЗОВАНИЕ КРЕДИТОМ Дата валютирования: 01.02.20 "
        "Штрафные санкции: ставка 63, сумма 439559993-20200131"
    )
    assert rows == [
        {
            "transaction_date": "2020-01-31",
            "description": expected_description,
            "amount": -0.41,
            "currency": "EUR",
            "source_file_id": "pdf-real-layout-fixture",
        },
    ]


def test_pdf_parser_ignores_cyrillic_credit_fee_table_echo_rows() -> None:
    """
    测试说明：
    测试场景标识：
    test_pdf_parser_ignores_cyrillic_credit_fee_table_echo_rows
    覆盖年度流水中 text-layer 二次表格化后的罚息 echo：日期行直接跟
    `Штрафные санкции`，下一行再给 `КРЕДИТОМ / сумма`。这些是同一罚息
    明细的页尾回显，不应再生成正数交易或 running balance。
    """
    payload = _parse_pdf_text(
        """--- PAGE 1 ---
Дата Вид
Детали сделки Номер платежа Банк. номер транз. Дебет Кредит
31.01.20 ПЛАТА ЗА ПОЛЬЗОВАНИЕ КРЕДИТОМ
Дата валютирования: 01.02.20
Штрафные санкции: ставка 63, сумма 0.41  439559993-20200131 0.41
29.02.20 ПЛАТА ЗА ПОЛЬЗОВАНИЕ КРЕДИТОМ
Дата валютирования: 01.03.20
Штрафные санкции: ставка 63, сумма 0.56  439559993-20200229 0.56
Дата валютирования: 01.02.20
ПЛАТА ЗА ПОЛЬЗОВАНИЕ
31.01.20 Штрафные санкции: ставка 63, 439559993-20200131 0.41
КРЕДИТОМ
сумма 0.41
Дата валютирования: 01.03.20
ПЛАТА ЗА ПОЛЬЗОВАНИЕ
29.02.20 Штрафные санкции: ставка 63, 439559993-20200229 0.56
КРЕДИТОМ
сумма 0.56
"""
    )

    rows = _transactions(payload)
    assert [row["amount"] for row in rows] == [-0.41, -0.56]
    assert all("balance" not in row for row in rows)


def test_pdf_parser_handles_cyrillic_foreign_card_amount_without_balance() -> None:
    """
    测试说明：
    测试场景标识：
    test_pdf_parser_handles_cyrillic_foreign_card_amount_without_balance
    覆盖 AiTestingFile 中外币卡交易的 text-layer 形态：`Сумма: PLN 20.00`
    是原币金额，`Курс 4.107 ... 4.87` 中最后的 4.87 是 EUR 入账金额。
    parser 不得把 PLN 20.00 当 amount、把 4.87 当 running balance。
    """
    payload = _parse_pdf_text(
        """--- PAGE 1 ---
Дата Вид
Детали сделки Номер платежа Банк. номер транз. Дебет Кредит
12.04.19 Сумма: PLN 20.00
Курс 4.107  ET191020023050 4.87
12.04.19 ET191020025041 9.25
Сумма: PLN 38.00
Курс 4.108
"""
    )

    rows = _transactions(payload)
    assert rows == [
        {
            "transaction_date": "2019-04-12",
            "description": "Сумма: PLN Курс 4.107",
            "amount": -4.87,
            "currency": "EUR",
            "source_file_id": "pdf-real-layout-fixture",
            "reference": "ET191020023050",
            "original_currency_amount": "PLN 20.00",
        },
        {
            "transaction_date": "2019-04-12",
            "description": "Сумма: PLN Курс 4.108",
            "amount": -9.25,
            "currency": "EUR",
            "source_file_id": "pdf-real-layout-fixture",
            "reference": "ET191020025041",
            "original_currency_amount": "PLN 38.00",
        },
    ]


def test_pdf_parser_handles_german_austrian_debit_credit_terms() -> None:
    """
    测试说明：
    测试场景标识：
    test_pdf_parser_handles_german_austrian_debit_credit_terms
    覆盖德国 / 奥地利银行 PDF text-layer 中 `Soll/Haben`、`Belastung/Gutschrift`
    以及 `Buchungstag/Wertstellung` 表头。parser 必须根据本地化交易词识别
    借贷方向，不能把 Kartenzahlung、Lastschrift 当作收入。
    """
    payload = _parse_pdf_text(
        """--- PAGE 1 ---
Buchungstag Wertstellung Text Belastung Gutschrift Saldo
01.04.2024 Kartenzahlung SUPERMARKT 12,50 987,50
02.04.2024 Gutschrift Kunde 250,00 1.237,50
03.04.2024 Lastschrift Versicherung 40,00 1.197,50
"""
    )

    assert _checker(payload)["verification_status"] == "PASS"
    rows = _transactions(payload)
    assert [row["transaction_date"] for row in rows] == [
        "2024-04-01",
        "2024-04-02",
        "2024-04-03",
    ]
    assert [row["amount"] for row in rows] == [-12.5, 250.0, -40.0]
    assert [row["balance"] for row in rows] == [987.5, 1237.5, 1197.5]


def test_pdf_parser_handles_italian_debit_credit_terms() -> None:
    """
    测试说明：
    测试场景标识：
    test_pdf_parser_handles_italian_debit_credit_terms
    覆盖意大利银行 PDF text-layer 中 `Dare/Avere`、`Addebito/Accredito`
    与 `Data contabile/Data valuta` 表头。parser 必须把 Prelievo 和
    Commissione 识别为支出，避免双金额行默认成为正数。
    """
    payload = _parse_pdf_text(
        """--- PAGE 1 ---
Data contabile Data valuta Descrizione Dare Avere Saldo
05.05.2024 Bonifico cliente 750,00 2.750,00
06.05.2024 Prelievo ATM 100,00 2.650,00
07.05.2024 Commissione conto 5,00 2.645,00
"""
    )

    assert _checker(payload)["verification_status"] == "PASS"
    rows = _transactions(payload)
    assert [row["transaction_date"] for row in rows] == [
        "2024-05-05",
        "2024-05-06",
        "2024-05-07",
    ]
    assert [row["amount"] for row in rows] == [750.0, -100.0, -5.0]
    assert [row["balance"] for row in rows] == [2750.0, 2650.0, 2645.0]


def test_pdf_parser_handles_turkish_debit_credit_terms() -> None:
    """
    测试说明：
    测试场景标识：
    test_pdf_parser_handles_turkish_debit_credit_terms
    覆盖土耳其银行 PDF text-layer 中 `Borç/Alacak`、`İşlem Tarihi/Valör`
    与 `Tutar/Bakiye` 表头。parser 必须兼容土耳其语变音字符，并把
    EFT Giden、Kart Harcaması 识别为支出。
    """
    payload = _parse_pdf_text(
        """--- PAGE 1 ---
İşlem Tarihi Valör Açıklama Borç Alacak Bakiye
10.06.2024 Havale Gelen 1000,00 5.000,00
11.06.2024 EFT Giden 250,00 4.750,00
12.06.2024 Kart Harcaması 75,50 4.674,50
"""
    )

    assert _checker(payload)["verification_status"] == "PASS"
    rows = _transactions(payload)
    assert [row["transaction_date"] for row in rows] == [
        "2024-06-10",
        "2024-06-11",
        "2024-06-12",
    ]
    assert [row["amount"] for row in rows] == [1000.0, -250.0, -75.5]
    assert [row["balance"] for row in rows] == [5000.0, 4750.0, 4674.5]


def test_pdf_parser_handles_spanish_debit_credit_terms() -> None:
    """
    测试说明：
    测试场景标识：
    test_pdf_parser_handles_spanish_debit_credit_terms
    覆盖西班牙银行 PDF text-layer 中 `Debe/Haber`、`Fecha operación`
    与 `Concepto/Saldo` 表头。parser 只能根据 Pago、Recibo、Abono 等
    明确语义判断方向，不应把 Transferencia 一类双向词硬编码成固定符号。
    """
    payload = _parse_pdf_text(
        """--- PAGE 1 ---
Fecha operación Fecha valor Concepto Debe Haber Saldo
01.07.2024 Pago tarjeta SUPERMERCADO 35,20 1.964,80
02.07.2024 Abono nómina 1.500,00 3.464,80
03.07.2024 Recibo luz 80,00 3.384,80
"""
    )

    assert _checker(payload)["verification_status"] == "PASS"
    rows = _transactions(payload)
    assert [row["transaction_date"] for row in rows] == [
        "2024-07-01",
        "2024-07-02",
        "2024-07-03",
    ]
    assert [row["amount"] for row in rows] == [-35.2, 1500.0, -80.0]
    assert [row["balance"] for row in rows] == [1964.8, 3464.8, 3384.8]


def test_pdf_parser_handles_portuguese_debit_credit_terms() -> None:
    """
    测试说明：
    测试场景标识：
    test_pdf_parser_handles_portuguese_debit_credit_terms
    覆盖葡萄牙银行 PDF text-layer 中 `Débito/Crédito`、`Data operação`
    与 `Descrição/Montante/Saldo` 表头。parser 需要兼容葡语重音折叠，并
    将 Pagamento、Comissão 识别为支出。
    """
    payload = _parse_pdf_text(
        """--- PAGE 1 ---
Data operação Data valor Descrição Débito Crédito Saldo
04.07.2024 Pagamento Cartão 45,00 955,00
05.07.2024 Crédito transferência cliente 300,00 1.255,00
06.07.2024 Comissão manutenção 3,50 1.251,50
"""
    )

    assert _checker(payload)["verification_status"] == "PASS"
    rows = _transactions(payload)
    assert [row["transaction_date"] for row in rows] == [
        "2024-07-04",
        "2024-07-05",
        "2024-07-06",
    ]
    assert [row["amount"] for row in rows] == [-45.0, 300.0, -3.5]
    assert [row["balance"] for row in rows] == [955.0, 1255.0, 1251.5]


def test_pdf_parser_handles_dutch_belgian_debit_credit_terms() -> None:
    """
    测试说明：
    测试场景标识：
    test_pdf_parser_handles_dutch_belgian_debit_credit_terms
    覆盖荷兰 / 比利时荷语区银行 PDF text-layer 中 `Af/Bij`、
    `Omschrijving`、`Valutadatum` 与 `Saldo` 表头。parser 必须把
    Incasso、Betaling 识别为支出，把 Bijschrijving 识别为收入。
    """
    payload = _parse_pdf_text(
        """--- PAGE 1 ---
Datum Valutadatum Omschrijving Af Bij Saldo
07.07.2024 Incasso Energiebedrijf 60,00 1.940,00
08.07.2024 Bijschrijving Klant 450,00 2.390,00
09.07.2024 Betaling Winkel 25,50 2.364,50
"""
    )

    assert _checker(payload)["verification_status"] == "PASS"
    rows = _transactions(payload)
    assert [row["transaction_date"] for row in rows] == [
        "2024-07-07",
        "2024-07-08",
        "2024-07-09",
    ]
    assert [row["amount"] for row in rows] == [-60.0, 450.0, -25.5]
    assert [row["balance"] for row in rows] == [1940.0, 2390.0, 2364.5]
