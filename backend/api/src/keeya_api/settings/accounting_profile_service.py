"""会计画像与报表配置页应用服务。"""

from __future__ import annotations

import json
from datetime import UTC, datetime

from sqlalchemy.engine import RowMapping

from keeya_api.auth.repository import insert_audit_log
from keeya_api.infra.database import get_engine
from keeya_api.settings.accounting_profile_repository import (
    insert_accounting_profile_row,
    list_company_enterprise_types,
    load_accounting_profile_company_row,
    load_accounting_profile_row,
    update_accounting_profile_row,
)
from keeya_api.settings.accounting_profile_validation import (
    DEFAULT_ACCOUNTING_STANDARD,
    DEFAULT_CHART_VERSION,
    DEFAULT_COUNTRY_CODE,
    DEFAULT_FISCAL_YEAR_START,
    DEFAULT_FUNCTIONAL_CURRENCY,
    DEFAULT_PROFILE_IS_ACTIVE,
    DEFAULT_REPORT_REGIME,
    build_template_route_diagnostics,
    normalize_industry_type,
    validate_accounting_profile_update,
)
from keeya_api.settings.errors import SettingsFlowError
from keeya_contracts.auth import AuthContext


def get_accounting_profile(auth_context: AuthContext) -> dict[str, object]:
    """返回当前公司会计画像页所需的只读快照。"""

    with get_engine().begin() as connection:
        company_row = load_accounting_profile_company_row(
            connection=connection,
            company_id=auth_context.company_id,
        )
        if company_row is None:
            raise SettingsFlowError(status_code=404, detail="company profile not found")
        profile_row = load_accounting_profile_row(
            connection=connection,
            company_id=auth_context.company_id,
        )
        enterprise_types = list_company_enterprise_types(
            connection=connection,
            company_id=auth_context.company_id,
        )
    return _build_accounting_profile_snapshot(
        company_row=company_row,
        enterprise_types=enterprise_types,
        profile_row=profile_row,
    )


def patch_accounting_profile(
    *,
    auth_context: AuthContext,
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
    """更新会计画像，并写入 before/after 审计快照。"""

    validated_payload = validate_accounting_profile_update(
        country_code=country_code,
        accounting_standard=accounting_standard,
        chart_version=chart_version,
        report_regime=report_regime,
        industry_type=industry_type,
        functional_currency=functional_currency,
        fiscal_year_start=fiscal_year_start,
        notes=notes,
        is_active=is_active,
    )
    now = datetime.now(UTC)

    with get_engine().begin() as connection:
        company_row = load_accounting_profile_company_row(
            connection=connection,
            company_id=auth_context.company_id,
        )
        if company_row is None:
            raise SettingsFlowError(status_code=404, detail="company profile not found")

        enterprise_types = list_company_enterprise_types(
            connection=connection,
            company_id=auth_context.company_id,
        )
        before_row = load_accounting_profile_row(
            connection=connection,
            company_id=auth_context.company_id,
        )
        before_snapshot = _build_accounting_profile_snapshot(
            company_row=company_row,
            enterprise_types=enterprise_types,
            profile_row=before_row,
        )

        persisted_values = {**validated_payload, "updated_at": now}
        if before_row is None:
            # 中文注释：
            # 缺 profile 行时，PATCH 才允许补写正式行；GET 只返回合成快照，
            # 绝不能在读取链路偷偷创建主表记录。
            insert_accounting_profile_row(
                connection=connection,
                company_id=auth_context.company_id,
                values=persisted_values,
            )
        else:
            update_accounting_profile_row(
                connection=connection,
                company_id=auth_context.company_id,
                values=persisted_values,
            )

        after_row = load_accounting_profile_row(
            connection=connection,
            company_id=auth_context.company_id,
        )
        if after_row is None:
            raise SettingsFlowError(status_code=500, detail="accounting profile was not persisted")

        after_snapshot = _build_accounting_profile_snapshot(
            company_row=company_row,
            enterprise_types=enterprise_types,
            profile_row=after_row,
        )
        insert_audit_log(
            connection=connection,
            company_id=auth_context.company_id,
            actor_id=auth_context.actor_id,
            actor_role=auth_context.role.value,
            action="settings.accounting_profile.updated",
            object_type="company_accounting_profile",
            object_id=auth_context.company_id,
            request_source=auth_context.request_source,
            reason=json.dumps(
                {
                    "after": _build_audit_snapshot(after_snapshot),
                    "before": _build_audit_snapshot(before_snapshot),
                    "before_profile_exists": before_row is not None,
                },
                ensure_ascii=False,
                sort_keys=True,
            ),
        )

    return after_snapshot


def _build_accounting_profile_snapshot(
    *,
    company_row: RowMapping,
    enterprise_types: list[str],
    profile_row: RowMapping | None,
) -> dict[str, object]:
    """把持久化行与兜底 company 上下文收口成页面快照。"""

    if profile_row is None:
        raw_industry_type = _read_text(company_row, "main_business_code", fallback="unknown")
        snapshot = {
            "accounting_standard": DEFAULT_ACCOUNTING_STANDARD,
            "chart_version": DEFAULT_CHART_VERSION,
            "company_id": str(company_row["company_id"]),
            "country_code": _read_text(
                profile_row,
                "country_code",
                fallback=_read_text(company_row, "country_code", fallback=DEFAULT_COUNTRY_CODE),
            ),
            "created_at": None,
            "fiscal_year_start": DEFAULT_FISCAL_YEAR_START,
            "functional_currency": DEFAULT_FUNCTIONAL_CURRENCY,
            "is_active": DEFAULT_PROFILE_IS_ACTIVE,
            "notes": None,
            "profile_exists": False,
            "report_regime": DEFAULT_REPORT_REGIME,
            "updated_at": None,
        }
    else:
        raw_industry_type = _read_text(profile_row, "industry_type", fallback="unknown")
        snapshot = {
            "accounting_standard": _read_text(
                profile_row,
                "accounting_standard",
                fallback=DEFAULT_ACCOUNTING_STANDARD,
            ),
            "chart_version": _read_text(
                profile_row,
                "chart_version",
                fallback=DEFAULT_CHART_VERSION,
            ),
            "company_id": str(company_row["company_id"]),
            "country_code": _read_text(
                profile_row,
                "country_code",
                fallback=_read_text(company_row, "country_code", fallback=DEFAULT_COUNTRY_CODE),
            ),
            "created_at": profile_row["created_at"],
            "fiscal_year_start": _read_text(
                profile_row,
                "fiscal_year_start",
                fallback=DEFAULT_FISCAL_YEAR_START,
            ),
            "functional_currency": _read_text(
                profile_row,
                "functional_currency",
                fallback=DEFAULT_FUNCTIONAL_CURRENCY,
            ),
            "is_active": bool(profile_row["is_active"]),
            "notes": profile_row["notes"],
            "profile_exists": True,
            "report_regime": _read_text(
                profile_row,
                "report_regime",
                fallback=DEFAULT_REPORT_REGIME,
            ),
            "updated_at": profile_row["updated_at"],
        }

    industry = normalize_industry_type(raw_industry_type)
    template_route_enterprise_type, template_route_expected_regime, warnings = (
        build_template_route_diagnostics(
            enterprise_types=enterprise_types,
            report_regime=str(snapshot["report_regime"]),
        )
    )
    snapshot.update(
        {
            "industry_type_canonical": industry.canonical,
            "industry_type_is_legacy": industry.is_legacy,
            "industry_type_raw": industry.raw,
            "template_route_enterprise_type": template_route_enterprise_type,
            "template_route_expected_report_regime": template_route_expected_regime,
            "warnings": warnings,
        }
    )
    return snapshot


def _build_audit_snapshot(snapshot: dict[str, object]) -> dict[str, object]:
    """提取恢复所需的最小 before/after 审计字段。"""

    return {
        "accounting_standard": snapshot["accounting_standard"],
        "chart_version": snapshot["chart_version"],
        "country_code": snapshot["country_code"],
        "fiscal_year_start": snapshot["fiscal_year_start"],
        "functional_currency": snapshot["functional_currency"],
        "industry_type_canonical": snapshot["industry_type_canonical"],
        "industry_type_raw": snapshot["industry_type_raw"],
        "is_active": snapshot["is_active"],
        "notes": snapshot["notes"],
        "profile_exists": snapshot["profile_exists"],
        "report_regime": snapshot["report_regime"],
    }


def _read_text(
    row: RowMapping | None,
    key: str,
    *,
    fallback: str,
) -> str:
    """读取行上的字符串字段并提供稳定兜底。"""

    if row is None:
        return fallback
    value = row[key]
    if isinstance(value, str) and value.strip():
        return value.strip()
    return fallback
