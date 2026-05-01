"""会计画像设置页字段校验与 legacy 行业归一。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from keeya_api.settings.errors import SettingsFlowError

DEFAULT_COUNTRY_CODE = "FR"
DEFAULT_ACCOUNTING_STANDARD = "PCG_2026"
DEFAULT_CHART_VERSION = "2026.01"
DEFAULT_REPORT_REGIME = "abrege"
DEFAULT_FUNCTIONAL_CURRENCY = "EUR"
DEFAULT_FISCAL_YEAR_START = "2025-01-01"
DEFAULT_PROFILE_IS_ACTIVE = True

CANONICAL_REPORT_REGIMES = ("abrege", "base")
CANONICAL_INDUSTRY_TYPES = (
    "generic",
    "production",
    "restauration",
    "retail",
    "service",
)

_ENTERPRISE_TYPE_TO_EXPECTED_REPORT_REGIME = {
    "grande": "base",
    "micro": "abrege",
    "moyenne": "base",
    "petite": "abrege",
}

_LEGACY_INDUSTRY_ALIASES = {
    "commerce": "retail",
    "professional_services": "service",
    "restaurant": "restauration",
    "software_services": "service",
    "unknown": "generic",
}

_NUMERIC_PREFIX_TO_INDUSTRY = (
    ("01", "production"),
    ("02", "production"),
    ("03", "production"),
    ("51", "retail"),
    ("52", "retail"),
    ("62", "restauration"),
    ("63", "service"),
    ("64", "service"),
    ("65", "service"),
    ("66", "service"),
    ("67", "service"),
    ("68", "service"),
    ("69", "service"),
    ("70", "service"),
    ("71", "service"),
    ("72", "service"),
    ("73", "service"),
    ("74", "service"),
    ("75", "service"),
    ("76", "service"),
    ("77", "service"),
    ("78", "service"),
    ("79", "service"),
)


@dataclass(frozen=True)
class IndustryNormalization:
    """描述原始行业值与当前页 canonical 行业值之间的关系。"""

    raw: str
    canonical: str
    is_legacy: bool


def normalize_industry_type(raw_value: str | None) -> IndustryNormalization:
    """把 legacy `industry_type` 归一到当前设置页可管理的 canonical 集合。

    中文注释：
    这里故意只做“当前页可解释的最小 alias 映射”，不把它扩成共享 enum
    迁移器。GET 路径只需要保证旧数据可读；真正落库仍由 PATCH 明确写入
    canonical 值完成。
    """

    raw = (raw_value or "unknown").strip()
    normalized = raw.lower() if raw else "unknown"

    if normalized in CANONICAL_INDUSTRY_TYPES:
        return IndustryNormalization(
            raw=raw or "unknown",
            canonical=normalized,
            is_legacy=False,
        )

    aliased = _LEGACY_INDUSTRY_ALIASES.get(normalized)
    if aliased is not None:
        return IndustryNormalization(
            raw=raw or "unknown",
            canonical=aliased,
            is_legacy=True,
        )

    if normalized.isdigit():
        for prefix, canonical in _NUMERIC_PREFIX_TO_INDUSTRY:
            if normalized.startswith(prefix):
                return IndustryNormalization(raw=raw, canonical=canonical, is_legacy=True)

    return IndustryNormalization(
        raw=raw or "unknown",
        canonical="generic",
        is_legacy=True,
    )


def validate_accounting_profile_update(
    *,
    country_code: str,
    accounting_standard: str,
    chart_version: str,
    report_regime: str,
    industry_type: str,
    functional_currency: str,
    fiscal_year_start: str,
    notes: str | None,
    is_active: bool,
) -> dict[str, object]:
    """校验 PATCH 请求并返回可直接落库的规范化 payload。"""

    normalized_country_code = country_code.strip().upper()
    if normalized_country_code != DEFAULT_COUNTRY_CODE:
        raise SettingsFlowError(status_code=400, detail="country_code must stay FR")

    normalized_accounting_standard = accounting_standard.strip()
    if normalized_accounting_standard != DEFAULT_ACCOUNTING_STANDARD:
        raise SettingsFlowError(
            status_code=400,
            detail="accounting_standard must stay PCG_2026",
        )

    normalized_chart_version = chart_version.strip()
    if normalized_chart_version != DEFAULT_CHART_VERSION:
        raise SettingsFlowError(status_code=400, detail="chart_version must stay 2026.01")

    normalized_report_regime = report_regime.strip().lower()
    if normalized_report_regime not in CANONICAL_REPORT_REGIMES:
        raise SettingsFlowError(
            status_code=400,
            detail="report_regime must be one of abrege or base",
        )

    normalized_industry_type = industry_type.strip().lower()
    if normalized_industry_type not in CANONICAL_INDUSTRY_TYPES:
        raise SettingsFlowError(
            status_code=400,
            detail=(
                "industry_type must be one of "
                + ", ".join(CANONICAL_INDUSTRY_TYPES)
            ),
        )

    normalized_functional_currency = functional_currency.strip().upper()
    if normalized_functional_currency != DEFAULT_FUNCTIONAL_CURRENCY:
        raise SettingsFlowError(status_code=400, detail="functional_currency must stay EUR")

    try:
        parsed_fiscal_year_start = date.fromisoformat(fiscal_year_start)
    except ValueError as exc:
        raise SettingsFlowError(
            status_code=400,
            detail="fiscal_year_start must be a valid YYYY-MM-DD date",
        ) from exc

    normalized_notes = notes.strip() if isinstance(notes, str) else None
    if normalized_notes == "":
        normalized_notes = None

    return {
        "accounting_standard": normalized_accounting_standard,
        "chart_version": normalized_chart_version,
        "country_code": normalized_country_code,
        "fiscal_year_start": parsed_fiscal_year_start.isoformat(),
        "functional_currency": normalized_functional_currency,
        "industry_type": normalized_industry_type,
        "is_active": bool(is_active),
        "notes": normalized_notes,
        "report_regime": normalized_report_regime,
    }


def build_template_route_diagnostics(
    *,
    enterprise_types: list[str],
    report_regime: str,
) -> tuple[str | None, str | None, list[dict[str, str]]]:
    """生成会计画像页只读展示所需的模板路由诊断信息。"""

    normalized_types = sorted(
        {
            enterprise_type.strip().lower()
            for enterprise_type in enterprise_types
            if enterprise_type.strip()
        }
    )
    warnings: list[dict[str, str]] = []

    if not normalized_types:
        warnings.append(
            {
                "code": "missing_enterprise_type",
                "message": (
                    "No bank account enterprise_type is configured. "
                    "Reporting still resolves templates from bank account truth-source rules."
                ),
            }
        )
        return None, None, warnings

    if len(normalized_types) > 1:
        warnings.append(
            {
                "code": "conflicting_enterprise_type",
                "message": (
                    "Multiple bank account enterprise_type values are configured. "
                    "Resolve the conflict before trusting template routing diagnostics."
                ),
            }
        )
        return None, None, warnings

    enterprise_type = normalized_types[0]
    expected_report_regime = _ENTERPRISE_TYPE_TO_EXPECTED_REPORT_REGIME.get(enterprise_type)
    if expected_report_regime is not None and expected_report_regime != report_regime:
        warnings.append(
            {
                "code": "report_regime_enterprise_type_conflict",
                "message": (
                    "The profile report_regime does not match the bank account "
                    "enterprise_type template hint."
                ),
            }
        )
    return enterprise_type, expected_report_regime, warnings
