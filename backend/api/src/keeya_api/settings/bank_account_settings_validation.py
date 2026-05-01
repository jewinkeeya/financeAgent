"""银行账户设置页字段校验与 routing diagnostics 规则。"""

from __future__ import annotations

from keeya_api.settings.errors import SettingsFlowError

CANONICAL_ENTERPRISE_TYPES = ("micro", "petite", "moyenne", "grande")
DEFAULT_REPORT_REGIME_BY_ENTERPRISE_TYPE = {
    "micro": "abrege",
    "petite": "abrege",
    "moyenne": "base",
    "grande": "base",
}


def validate_bank_account_settings_payload(
    *,
    display_name: str,
    enterprise_type: str | None,
    country_code: str,
) -> dict[str, object]:
    """校验银行账户基础配置的可写字段，并返回规范化后的落库 payload。"""

    normalized_display_name = display_name.strip()
    if normalized_display_name == "":
        raise SettingsFlowError(status_code=400, detail="display_name cannot be blank")

    normalized_country_code = country_code.strip().upper()
    if len(normalized_country_code) != 2 or not normalized_country_code.isalpha():
        raise SettingsFlowError(
            status_code=400,
            detail="country_code must be a two-letter country code",
        )

    normalized_enterprise_type = _normalize_enterprise_type(enterprise_type)
    if (
        normalized_enterprise_type is not None
        and normalized_enterprise_type not in CANONICAL_ENTERPRISE_TYPES
    ):
        raise SettingsFlowError(
            status_code=400,
            detail=(
                "enterprise_type must be one of "
                + ", ".join(CANONICAL_ENTERPRISE_TYPES)
                + " or null"
            ),
        )

    return {
        "country_code": normalized_country_code,
        "display_name": normalized_display_name,
        "enterprise_type": normalized_enterprise_type,
    }


def build_bank_account_routing_summary(
    *,
    enterprise_types: list[str],
    report_regime: str | None,
    profile_context_available: bool,
) -> dict[str, object]:
    """把 bank_accounts 真相源与 profile 只读上下文收口成 routing summary。

    中文注释：
    这里复用与 accounting-profile 页一致的 template route 诊断规则，但显式把
    `company_accounting_profiles` 降级成只读上下文：只要它缺表、缺行或没有可读
    report_regime，就只发 warning，不反向覆盖 bank_accounts 的路由真相。
    """

    normalized_types = sorted(
        {
            enterprise_type.strip().lower()
            for enterprise_type in enterprise_types
            if enterprise_type.strip()
        }
    )
    warnings: list[dict[str, str]] = []

    if not profile_context_available:
        warnings.append(
            {
                "code": "missing_accounting_profile_context",
                "message": (
                    "company_accounting_profiles is missing or empty. "
                    "Routing diagnostics are derived from bank_accounts only."
                ),
            }
        )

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
        return {
            "report_regime": report_regime,
            "template_route_enterprise_type": None,
            "template_route_expected_report_regime": None,
            "warnings": warnings,
        }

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
        return {
            "report_regime": report_regime,
            "template_route_enterprise_type": None,
            "template_route_expected_report_regime": None,
            "warnings": warnings,
        }

    enterprise_type = normalized_types[0]
    expected_report_regime = DEFAULT_REPORT_REGIME_BY_ENTERPRISE_TYPE.get(enterprise_type)
    if (
        report_regime is not None
        and expected_report_regime is not None
        and expected_report_regime != report_regime
    ):
        warnings.append(
            {
                "code": "report_regime_enterprise_type_conflict",
                "message": (
                    "The profile report_regime does not match the bank account "
                    "enterprise_type template hint."
                ),
            }
        )
    return {
        "report_regime": report_regime,
        "template_route_enterprise_type": enterprise_type,
        "template_route_expected_report_regime": expected_report_regime,
        "warnings": warnings,
    }


def _normalize_enterprise_type(value: str | None) -> str | None:
    """把可空 enterprise_type 规范成稳定的小写值，空白则视作清空。"""

    if value is None:
        return None
    normalized = value.strip().lower()
    if normalized == "":
        return None
    return normalized
