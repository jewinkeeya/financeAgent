from __future__ import annotations

import re
import unicodedata


def normalize_pdf_text(value: str) -> str:
    # 中文注释：PDF text-layer 会把西欧重音、德语变音、土耳其语
    # dotless-i 与普通 ASCII 混在同一行。统一在语言 profile 层折叠，
    # 让 parser 主流程只依赖稳定 token，不把国家/语言细节堆进主文件。
    normalized = unicodedata.normalize("NFKD", value.replace("ı", "i").replace("İ", "I"))
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii")
    lowered = ascii_text.lower().strip()
    lowered = re.sub(r"[^a-z0-9]+", " ", lowered)
    return re.sub(r"\s+", " ", lowered).strip()


def has_multilingual_debit_credit_header(*, normalized: str, folded: str) -> bool:
    # 中文注释：这里只判断“这一行是借贷表头/版式提示”，不直接推断
    # 交易金额方向。方向仍交给 `apply_pdf_amount_sign` 根据列语义、金额符号
    # 或明确交易词处理，避免看到某个国家表头就伪造交易事实。
    match_text = f"{normalized} {folded}"
    if ("soll" in normalized and "haben" in normalized) or (
        "belastung" in normalized and "gutschrift" in normalized
    ):
        return True
    if "dare" in normalized and "avere" in normalized:
        return True
    if ("borc" in match_text or "borç" in match_text) and "alacak" in match_text:
        return True
    if ("debe" in normalized and "haber" in normalized) or (
        "cargo" in normalized and "abono" in normalized
    ):
        return True
    if "debito" in normalized and "credito" in normalized:
        return True
    if _has_normalized_word(normalized, "af") and _has_normalized_word(normalized, "bij"):
        return True
    if "debet" in normalized and ("credit" in normalized or "kredit" in normalized):
        return True
    return False


def apply_pdf_amount_sign(
    *,
    amount: float,
    raw_amount_token: str,
    description: str,
    section: str | None,
) -> float:
    if raw_amount_token.startswith(("+", "-")):
        return amount

    normalized = normalize_pdf_text(description)
    folded = description.casefold()
    match_text = f"{normalized} {folded}"
    if "fee waiver" in normalized:
        return abs(amount)

    # 中文注释：负向词只放入明确表达出账的交易描述，不放入
    # `transferencia/transferencia/overschrijving` 这类双向转账词。未知方向
    # 保持原金额，由 checker 和人工确认边界继续兜底。
    negative_keywords = (
        "комиссия",
        "плата",
        "исход",
        "покупка",
        "снятие",
        "komissiya",
        "plata",
        "ishod",
        "pokupka",
        "snyatie",
        "atm",
        "visa",
        "ach payment",
        "account fee",
        "addebito",
        "abbuchung",
        "afboeking",
        "afschrijving",
        "belastung",
        "betaling",
        "borc",
        "borç",
        "cargo",
        "cartao",
        "commissione",
        "comissao",
        "comision",
        "domiciliacion",
        "domiciliacao",
        "eft giden",
        "entgelt",
        "gebuhr",
        "gebühr",
        "giden",
        "incasso",
        "kart harcamasi",
        "kart harcaması",
        "kartenzahlung",
        "komisyon",
        "kosten",
        "lastschrift",
        "odeme",
        "ödeme",
        "pagamento",
        "pago",
        "paper stmnt fee",
        "prelievo",
        "recibo",
        "returned check",
        "check ",
        " tax deposit",
        "withdrawal",
        "debit",
    )
    if any(keyword in match_text for keyword in negative_keywords):
        return -abs(amount)
    if section in {"debit", "checks"}:
        return -abs(amount)

    # 中文注释：正向词同样只覆盖明确入账场景；`transfer` 不在这里，
    # 避免西葡荷语转账描述在没有借贷列或金额符号时被误判为收入。
    positive_keywords = (
        "вход",
        "vhod",
        "abono",
        "accredito",
        "alacak",
        "bijschrijving",
        "bonifico cliente",
        "credit",
        "credito",
        "deposit",
        "eingang",
        "eingehend",
        "gelen",
        "gutschrift",
        "haben",
        "havale gelen",
        "ingreso",
        "interest",
        "nomina",
        "ontvangst",
        "storting",
    )
    if any(keyword in match_text for keyword in positive_keywords):
        return abs(amount)
    return amount


def _has_normalized_word(value: str, word: str) -> bool:
    return re.search(rf"(?:^|\s){re.escape(word)}(?:\s|$)", value) is not None
