from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class CsvColumnMapping:
    header_map: dict[str, str]
    date_columns_detected: tuple[str, ...]
    date_source: str | None
    bank_format: str


_DATE_COMPLETED_ALIASES = {
    "buchungsdatum",
    "buchungstag",
    "completed date",
    "completion date",
    "data contabile",
    "data operazione",
    "data operacao",
    "datum",
    "fecha operacion",
    "transaction date",
    "date",
    "date operation",
    "date d operation",
    "date de comptabilisation",
    "date comptable",
    "date comptable bp",
    "date de compta",
    "date ope",
    "islem tarihi",
    "umsatzdatum",
    "记账日",
    "дата",
}
_DATE_STARTED_ALIASES = {"started date", "start date", "交易日"}
_DATE_POSTING_ALIASES = {
    "data valuta",
    "data valor",
    "fecha valor",
    "posting date",
    "post date",
    "posted date",
    "date valeur",
    "valor",
    "valuta",
    "value date",
    "valutadatum",
    "wertstellung",
}
_DESCRIPTION_ALIASES = {
    "aciklama",
    "acklama",
    "beschreibung",
    "buchungstext",
    "causale",
    "concepto",
    "descrizione",
    "descricao",
    "descripcion",
    "libelle",
    "libelle operation",
    "libelle detaille",
    "nature de l operation",
    "description",
    "operation",
    "operation bp",
    "intitule operation",
    "mededeling",
    "mededelingen",
    "omschrijving",
    "text",
    "verwendungszweck",
    "摘要",
    "детали сделки",
    "вид",
}
_AMOUNT_ALIASES = {
    "amount",
    "betrag",
    "bedrag",
    "importo",
    "importe",
    "montant",
    "montant euros",
    "montant operation",
    "montante",
    "tutar",
}
_DEBIT_ALIASES = {
    "af",
    "addebito",
    "belastung",
    "borc",
    "cargo",
    "dare",
    "debe",
    "debit",
    "debito",
    "debit eur",
    "debit euros",
    "lastschrift",
    "montant debit",
    "soll",
    "借方金额",
    "дебет",
}
_CREDIT_ALIASES = {
    "abono",
    "accredito",
    "alacak",
    "avere",
    "bij",
    "credit",
    "credito",
    "credit eur",
    "credit euros",
    "gutschrift",
    "haben",
    "haber",
    "montant credit",
    "贷方金额",
    "кредит",
}
_BALANCE_ALIASES = {
    "bakiye",
    "balance",
    "kontostand",
    "saldo",
    "solde",
    "solde comptable",
    "solde en eur",
    "solde compte",
    "solde apres operation",
    "余额",
}
_REFERENCE_ALIASES = {
    "reference",
    "ref",
    "fitid",
    "reference operation",
    "reference bp",
    "банк номер транз",
}
_COUNTERPARTY_ALIASES = {"counterparty", "contrepartie", "对方户名"}
_CURRENCY_ALIASES = {
    "currency",
    "devise",
    "divisa",
    "doviz",
    "moeda",
    "moneda",
    "munt",
    "para birimi",
    "waehrung",
    "wahrung",
    "币种",
}
_STATE_ALIASES = {"state", "status", "transaction state"}


def resolve_csv_column_mapping(fieldnames: Iterable[str]) -> CsvColumnMapping:
    """Resolve known bank CSV headers to parser-standard columns.

    中文注释：这里集中维护跨银行表头别名，避免 parser/checker 分别猜列名。
    日期列按 Completed/Transaction 类优先，其次 Started，最后 Posting/Value，
    但会保留检测到的日期列诊断供 checker 输出可理解失败原因。
    """

    headers = list(fieldnames)
    normalized_by_header = {header: normalize_header(header) for header in headers}
    header_map: dict[str, str] = {}
    date_candidates: dict[str, str] = {}

    for header, normalized in normalized_by_header.items():
        if normalized in _DATE_COMPLETED_ALIASES:
            date_candidates.setdefault("completed", header)
        elif normalized in _DATE_STARTED_ALIASES:
            date_candidates.setdefault("started", header)
        elif normalized in _DATE_POSTING_ALIASES:
            date_candidates.setdefault("posting", header)
        elif normalized in _DESCRIPTION_ALIASES and "description" not in header_map:
            header_map["description"] = header
        elif normalized in _AMOUNT_ALIASES and "amount" not in header_map:
            header_map["amount"] = header
        elif normalized in _DEBIT_ALIASES and "debit" not in header_map:
            header_map["debit"] = header
        elif normalized in _CREDIT_ALIASES and "credit" not in header_map:
            header_map["credit"] = header
        elif normalized in _BALANCE_ALIASES and "balance" not in header_map:
            header_map["balance"] = header
        elif normalized in _REFERENCE_ALIASES and "reference" not in header_map:
            header_map["reference"] = header
        elif normalized in _COUNTERPARTY_ALIASES and "counterparty" not in header_map:
            header_map["counterparty"] = header
        elif normalized in _CURRENCY_ALIASES and "currency" not in header_map:
            header_map["currency"] = header
        elif normalized in _STATE_ALIASES and "state" not in header_map:
            header_map["state"] = header

    for source in ("completed", "started", "posting"):
        if source in date_candidates:
            header_map["date"] = date_candidates[source]
            break

    known_date_columns = tuple(date_candidates.values())
    unknown_date_columns = tuple(
        header
        for header, normalized in normalized_by_header.items()
        if header not in known_date_columns and _looks_like_unmapped_date_header(normalized)
    )

    return CsvColumnMapping(
        header_map=header_map,
        date_columns_detected=(*known_date_columns, *unknown_date_columns),
        date_source=next(
            (source for source in ("completed", "started", "posting") if source in date_candidates),
            None,
        ),
        bank_format=_detect_bank_format(headers, normalized_by_header.values()),
    )


def date_diagnostics(
    mapping: CsvColumnMapping,
    *,
    raw_date_value: str | None,
    parsed_date: str | None,
) -> dict[str, object]:
    if parsed_date is not None:
        return {}
    detected = list(mapping.date_columns_detected)
    diagnostic: dict[str, object] = {
        "date_columns_detected": detected,
        "bank_format": mapping.bank_format,
    }
    if mapping.date_source == "started":
        diagnostic["date_issue"] = "started_date_only"
    elif mapping.date_source is None:
        diagnostic["date_issue"] = "unknown_column"
    elif raw_date_value is None or raw_date_value.strip() == "":
        diagnostic["date_issue"] = "empty_column"
    else:
        diagnostic["date_issue"] = "unknown_column"
    return diagnostic


def normalize_header(value: str) -> str:
    # 中文注释：欧洲 CSV 表头会混用德语变音、意大利语重音和土耳其语
    # dotless-i。先做 locale 级字符折叠，再保留 CJK，可避免 `Açıklama`
    # 被折成 `acklama` 后漏掉摘要列，同时不改变既有中文表头识别。
    normalized = unicodedata.normalize("NFKD", value.replace("ı", "i").replace("İ", "I"))
    # 中文注释：不能先转 ASCII，否则“记账日/借方金额”等中文表头会被抹掉，
    # 进而让四大行 CSV 退化成未知列映射；这里只去掉组合音标并保留 CJK。
    without_marks = "".join(
        character for character in normalized if not unicodedata.combining(character)
    )
    lowered = without_marks.lower().strip()
    lowered = lowered.replace("'", " ")
    return re.sub(
        r"\s+",
        " ",
        re.sub(r"[^a-z0-9\u0400-\u04ff\u4e00-\u9fff]+", " ", lowered),
    ).strip()


def _detect_bank_format(headers: list[str], normalized_headers: Iterable[str]) -> str:
    normalized_set = set(normalized_headers)
    if {"soll", "haben"} <= normalized_set:
        return "german_austrian_debit_credit"
    if {"dare", "avere"} <= normalized_set:
        return "italian_debit_credit"
    if {"borc", "alacak"} <= normalized_set:
        return "turkish_debit_credit"
    if {"debe", "haber"} <= normalized_set:
        return "spanish_debit_credit"
    if {"дебет", "кредит"} <= normalized_set:
        return "cyrillic_debit_credit"
    if {"debito", "credito"} <= normalized_set:
        return "portuguese_debit_credit"
    if {"af", "bij"} <= normalized_set:
        return "dutch_debit_credit"
    if {"started date", "completed date"} & normalized_set:
        return "revolut"
    if {"记账日", "交易日", "借方金额", "贷方金额"} & normalized_set:
        return "chinese_big_four"
    if {"date operation", "date valeur", "libelle", "debit", "credit"} & normalized_set:
        return "french_bnp_ca"
    if {"transaction date", "post date"} & normalized_set:
        return "generic_english"
    if any("stripe" in header.lower() or "paypal" in header.lower() for header in headers):
        return "payment_gateway"
    return "generic_csv"


def _looks_like_unmapped_date_header(normalized: str) -> bool:
    return (
        "date" in normalized
        or "day" in normalized
        or "jour" in normalized
        or "日期" in normalized
        or "дата" in normalized
    )
