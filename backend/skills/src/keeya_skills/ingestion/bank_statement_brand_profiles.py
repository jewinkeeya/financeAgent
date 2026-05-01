from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal

StandardColumn = Literal[
    "date",
    "value_date",
    "description",
    "amount",
    "debit",
    "credit",
    "balance",
    "counterparty",
    "reference",
]
AmountMode = Literal["single_amount", "debit_credit"]

PROFILE_MATCH_THRESHOLD: Final[int] = 10
BRAND_SIGNAL_SCORE: Final[int] = 5
COLUMN_COUNT_SCORE: Final[int] = 1


@dataclass(frozen=True, slots=True)
class DetectionSignals:
    expected_headers: tuple[str, ...]
    brand_keywords: tuple[str, ...]
    column_counts: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class AmountFormat:
    thousands_separator: str | None
    decimal_separator: str
    negative_sign: str
    mode: AmountMode


@dataclass(frozen=True, slots=True)
class BrandProfile:
    brand_id: str
    detection_signals: DetectionSignals
    column_map: Mapping[str, StandardColumn]
    amount_format: AmountFormat
    date_format: str


# 这些 profile 是 PRD 08 中“预置法国银行格式特征库”的静态白名单。
# 阈值高于所有 profile 的“纯结构分”，检测必须同时依赖品牌关键词和列形态，
# 避免把普通法语 CSV 或品牌 banner 错位的文件误判成某一家银行。
BRAND_PROFILES: Final[tuple[BrandProfile, ...]] = (
    BrandProfile(
        brand_id="bnp_paribas",
        detection_signals=DetectionSignals(
            expected_headers=(
                "Banque",
                "Date operation",
                "Date valeur",
                "Libelle operation",
                "Debit EUR",
                "Credit EUR",
                "Solde comptable",
                "Reference",
            ),
            brand_keywords=("bnp paribas", "bnp"),
            column_counts=(8,),
        ),
        column_map={
            "Date operation": "date",
            "Date valeur": "value_date",
            "Libelle operation": "description",
            "Debit EUR": "debit",
            "Credit EUR": "credit",
            "Solde comptable": "balance",
            "Reference": "reference",
        },
        amount_format=AmountFormat(
            thousands_separator=" ",
            decimal_separator=",",
            negative_sign="-",
            mode="debit_credit",
        ),
        date_format="%d/%m/%Y",
    ),
    BrandProfile(
        brand_id="societe_generale",
        detection_signals=DetectionSignals(
            expected_headers=(
                "Etablissement",
                "Date comptable",
                "Date valeur",
                "Intitule operation",
                "Montant debit",
                "Montant credit",
                "Solde apres operation",
                "Reference operation",
            ),
            brand_keywords=("societe generale", "société générale"),
            column_counts=(8,),
        ),
        column_map={
            "Date comptable": "date",
            "Date valeur": "value_date",
            "Intitule operation": "description",
            "Montant debit": "debit",
            "Montant credit": "credit",
            "Solde apres operation": "balance",
            "Reference operation": "reference",
        },
        amount_format=AmountFormat(
            thousands_separator=" ",
            decimal_separator=",",
            negative_sign="-",
            mode="debit_credit",
        ),
        date_format="%d/%m/%Y",
    ),
    BrandProfile(
        brand_id="credit_agricole",
        detection_signals=DetectionSignals(
            expected_headers=(
                "Banque",
                "Date de compta",
                "Date valeur",
                "Libelle detaille",
                "Montant EUROS",
                "Solde en EUR",
                "Reference",
            ),
            brand_keywords=("credit agricole", "crédit agricole"),
            column_counts=(7,),
        ),
        column_map={
            "Date de compta": "date",
            "Date valeur": "value_date",
            "Libelle detaille": "description",
            "Montant EUROS": "amount",
            "Solde en EUR": "balance",
            "Reference": "reference",
        },
        amount_format=AmountFormat(
            thousands_separator=" ",
            decimal_separator=",",
            negative_sign="-",
            mode="single_amount",
        ),
        date_format="%d/%m/%Y",
    ),
    BrandProfile(
        brand_id="lcl",
        detection_signals=DetectionSignals(
            expected_headers=(
                "Banque",
                "Date ope",
                "Date valeur",
                "Libelle ecriture",
                "Debit Euros",
                "Credit Euros",
                "Solde Euros",
                "Reference",
            ),
            brand_keywords=("lcl", "credit lyonnais", "crédit lyonnais"),
            column_counts=(8,),
        ),
        column_map={
            "Date ope": "date",
            "Date valeur": "value_date",
            "Libelle ecriture": "description",
            "Debit Euros": "debit",
            "Credit Euros": "credit",
            "Solde Euros": "balance",
            "Reference": "reference",
        },
        amount_format=AmountFormat(
            thousands_separator=" ",
            decimal_separator=",",
            negative_sign="-",
            mode="debit_credit",
        ),
        date_format="%d/%m/%Y",
    ),
    BrandProfile(
        brand_id="banque_populaire",
        detection_signals=DetectionSignals(
            expected_headers=(
                "Banque",
                "Date comptable BP",
                "Date valeur BP",
                "Operation BP",
                "Montant operation",
                "Solde compte",
                "Reference BP",
            ),
            brand_keywords=("banque populaire",),
            column_counts=(7,),
        ),
        column_map={
            "Date comptable BP": "date",
            "Date valeur BP": "value_date",
            "Operation BP": "description",
            "Montant operation": "amount",
            "Solde compte": "balance",
            "Reference BP": "reference",
        },
        amount_format=AmountFormat(
            thousands_separator=" ",
            decimal_separator=",",
            negative_sign="-",
            mode="single_amount",
        ),
        date_format="%d/%m/%Y",
    ),
)

BRAND_PROFILE_REGISTRY: Final[Mapping[str, BrandProfile]] = {
    profile.brand_id: profile for profile in BRAND_PROFILES
}


def detect_brand(
    header_row: Sequence[str],
    sample_rows: Sequence[Mapping[str, object]],
) -> BrandProfile | None:
    """Return the best static brand profile when deterministic signals are strong enough."""

    # 品牌检测只用于通用 header 映射失败后的兜底路径。
    # 因此这里宁可返回 None，也不能凭少量通用法语列名猜中品牌。
    scored_profiles = [
        (_score_profile(profile, header_row, sample_rows), profile) for profile in BRAND_PROFILES
    ]
    scored_profiles.sort(key=lambda item: item[0], reverse=True)
    best_score, best_profile = scored_profiles[0]
    if best_score < PROFILE_MATCH_THRESHOLD:
        return None
    if len(scored_profiles) > 1 and scored_profiles[1][0] == best_score:
        return None
    return best_profile


def resolve_column_map(
    profile: BrandProfile,
    header_row: Sequence[str],
) -> dict[str, str]:
    """Resolve a profile's canonical column names to the exact CSV headers in this file."""

    # profile 中保存的是稳定的规范列名；CSV 文件里的 header 可能有重音或大小写差异。
    # 解析器需要拿到原始 header 字符串，才能继续复用现有 DictReader 行数据。
    raw_header_by_normalized = {_normalize_text(header): header for header in header_row}
    resolved: dict[str, str] = {}
    for profile_column, standard_column in profile.column_map.items():
        raw_header = raw_header_by_normalized.get(_normalize_text(profile_column))
        if raw_header is not None:
            resolved[standard_column] = raw_header
    return resolved


def _score_profile(
    profile: BrandProfile,
    header_row: Sequence[str],
    sample_rows: Sequence[Mapping[str, object]],
) -> int:
    signals = profile.detection_signals
    normalized_headers = {_normalize_text(header) for header in header_row}

    score = 0
    if len(header_row) in signals.column_counts:
        score += COLUMN_COUNT_SCORE

    for expected_header in signals.expected_headers:
        if _normalize_text(expected_header) in normalized_headers:
            score += 1

    searchable_text = " ".join(
        (
            *(_normalize_text(header) for header in header_row),
            _normalize_first_sample_row(sample_rows),
        )
    )
    if any(_normalize_text(keyword) in searchable_text for keyword in signals.brand_keywords):
        score += BRAND_SIGNAL_SCORE

    return score


def _normalize_first_sample_row(sample_rows: Sequence[Mapping[str, object]]) -> str:
    if not sample_rows:
        return ""
    # 多数银行导出会把品牌/账户 banner 放在首行或首个固定列。
    # 只看第一条样本，避免后续交易摘要中的银行名称偶然抬高品牌分数。
    first_row = sample_rows[0]
    return " ".join(
        _normalize_text(str(value)) for value in first_row.values() if value is not None
    )


def _normalize_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value)
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii")
    lowered = ascii_text.lower().strip()
    lowered = lowered.replace("'", " ")
    lowered = re.sub(r"[^a-z0-9]+", " ", lowered)
    return re.sub(r"\s+", " ", lowered).strip()


__all__ = [
    "BRAND_PROFILES",
    "BRAND_PROFILE_REGISTRY",
    "AmountFormat",
    "BrandProfile",
    "DetectionSignals",
    "detect_brand",
    "resolve_column_map",
]
