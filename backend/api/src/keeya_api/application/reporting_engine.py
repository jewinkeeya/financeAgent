"""报表计算引擎与映射加载工具。

该模块承载报表计算的纯逻辑：
1. 映射规则与校验规则加载；
2. 试算平衡与期间汇总计算；
3. P&L/Bilan/CashFlow 三表生成与跨表校验。

将大体量计算逻辑从 application orchestration 层拆出，
是为了满足单文件行数治理要求（<=1500 行），并保持路由/编排与计算解耦。
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, date, datetime
from functools import lru_cache
from importlib import resources
from typing import Any
from uuid import uuid4

from fastapi import status

from keeya_contracts.shared import ReportIssueContract

HTTP_422_STATUS = status.HTTP_422_UNPROCESSABLE_CONTENT
DEFAULT_RULE_VERSION = "fr_pcg_2026_v1"
MAPPING_RESOURCE_PACKAGE = "keeya_skills.reports.mappings"
CASH_ACCOUNT_PREFIXES = ("512", "514", "53")
PNL_MAPPING_FILE_BY_TEMPLATE = {
    "base": "pnl_base.json",
    "abrege": "pnl_abrege.json",
}
BILAN_MAPPING_FILE_BY_TEMPLATE = {
    "base": "bilan_base.json",
    "abrege": "bilan_abrege.json",
}
FORMULA_TOKEN_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|[+-]")
ENTERPRISE_TEMPLATE_BY_TYPE = {
    "micro": "abrege",
    "petite": "abrege",
    "moyenne": "base",
    "grande": "base",
}


class ReportingError(Exception):
    """应用服务内部使用的可映射 HTTP 错误。"""

    def __init__(self, *, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _load_enterprise_rules() -> dict[str, object]:
    return _load_mapping_json("enterprise_rules.json")


@lru_cache(maxsize=1)
def _load_validation_rules() -> dict[str, object]:
    return _load_mapping_json("validation_rules.json")


@lru_cache(maxsize=16)
def _load_mapping_json(file_name: str) -> dict[str, object]:
    """加载映射 JSON。

    映射规则属于“确定性配置真相源”，因此使用只读资源文件 + 进程内缓存。
    这样可以避免每次报表都重复 I/O，同时保持变更可审计（走 Git 版本）。
    """

    try:
        content = resources.files(MAPPING_RESOURCE_PACKAGE).joinpath(file_name).read_text(
            encoding="utf-8"
        )
    except (FileNotFoundError, ModuleNotFoundError) as exc:
        raise ReportingError(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="report_mapping_not_found",
        ) from exc
    raw = json.loads(content)
    if isinstance(raw, dict):
        return raw
    raise ReportingError(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="report_mapping_invalid",
    )


def _extract_global_fallback(rules: dict[str, object]) -> dict[str, str]:
    raw = rules.get("global_fallback")
    if not isinstance(raw, dict):
        return {"default_enterprise_type": "petite"}
    enterprise_type = str(raw.get("default_enterprise_type", "petite"))
    return {"default_enterprise_type": enterprise_type}


def _resolve_enterprise_template_pair(
    rules: dict[str, object],
    enterprise_type: str,
) -> dict[str, str]:
    format_rules = rules.get("format_rules")
    if not isinstance(format_rules, dict):
        fallback_template = ENTERPRISE_TEMPLATE_BY_TYPE.get(enterprise_type, "abrege")
        return {"pnl": fallback_template, "bilan": fallback_template}
    raw_entry = format_rules.get(enterprise_type)
    if not isinstance(raw_entry, dict):
        fallback_template = ENTERPRISE_TEMPLATE_BY_TYPE.get(enterprise_type, "abrege")
        return {"pnl": fallback_template, "bilan": fallback_template}
    pnl = str(raw_entry.get("pnl", ENTERPRISE_TEMPLATE_BY_TYPE.get(enterprise_type, "abrege")))
    bilan = str(raw_entry.get("bilan", ENTERPRISE_TEMPLATE_BY_TYPE.get(enterprise_type, "abrege")))
    if pnl not in {"base", "abrege"}:
        pnl = "abrege"
    if bilan not in {"base", "abrege"}:
        bilan = "abrege"
    return {"pnl": pnl, "bilan": bilan}


def _apply_template_override(
    *,
    legal_template: str,
    requested_template: str,
    report_label: str,
) -> tuple[str, ReportIssueContract | None]:
    # 法定要求为 base 时不允许显式降级到 abrege。
    # 但为了保持请求可执行性，我们不会硬失败，而是自动回退到 legal template 并返回 warning。
    if legal_template == "base" and requested_template == "abrege":
        return legal_template, _warning(
            "template_override_rejected",
            f"{report_label} 不能降级到 abrege，已按法定要求使用 base。",
        )
    return requested_template, None


def _is_report_regime_conflict(
    *,
    report_regime: str | None,
    report_type: str,
    pnl_template: str,
    bilan_template: str,
) -> bool:
    if report_regime is None:
        return False
    normalized = report_regime.strip().lower()
    if normalized not in {"base", "abrege"}:
        return False
    if report_type == "pnl":
        return normalized != pnl_template
    if report_type == "bilan":
        return normalized != bilan_template
    if report_type == "all":
        return normalized not in {pnl_template, bilan_template}
    return False


def _resolve_template_used_label(
    *,
    report_type: str,
    pnl_template: str,
    bilan_template: str,
) -> str:
    if report_type == "cash_flow":
        return "direct"
    if report_type == "pnl":
        return pnl_template
    if report_type == "bilan":
        return bilan_template
    if pnl_template == bilan_template:
        return pnl_template
    return "mixed"


def _journal_rows_unbalanced(
    *,
    journal_rows: list[Any],
    period_from: datetime,
    period_to: datetime,
) -> bool:
    debit_total_minor = 0
    credit_total_minor = 0
    for row in journal_rows:
        row_mapping = dict(row)
        entry_date = _to_datetime(row_mapping.get("entry_date"))
        if entry_date is None:
            continue
        if entry_date < period_from or entry_date > period_to:
            continue
        debit_total_minor += int(row_mapping.get("debit_amount_minor", 0))
        credit_total_minor += int(row_mapping.get("credit_amount_minor", 0))
    tolerance_minor = _validation_tolerance_minor("minor_unit", default=1)
    return abs(debit_total_minor - credit_total_minor) > tolerance_minor


def _build_account_rollup(
    *,
    rows: tuple[dict[str, Any], ...],
    period_from: date,
    period_to: date,
) -> dict[str, dict[str, int]]:
    """把不同 source_kind 行统一归并成“科目借贷发生额 + 截至期末余额”视图。"""

    rollup: dict[str, dict[str, int]] = {}
    for row in rows:
        pcg_code = str(row.get("pcg_code", "")).strip()
        if not pcg_code:
            continue
        slot = rollup.setdefault(
            pcg_code,
            {
                "period_debit": 0,
                "period_credit": 0,
                "balance_debit": 0,
                "balance_credit": 0,
                "opening_debit": 0,
                "opening_credit": 0,
            },
        )
        source_kind = str(row.get("source_kind", ""))
        if source_kind == "ledger":
            slot["period_debit"] += int(row.get("period_debit_minor", 0))
            slot["period_credit"] += int(row.get("period_credit_minor", 0))
            slot["balance_debit"] += int(row.get("closing_debit_minor", 0))
            slot["balance_credit"] += int(row.get("closing_credit_minor", 0))
            slot["opening_debit"] += int(row.get("opening_debit_minor", 0))
            slot["opening_credit"] += int(row.get("opening_credit_minor", 0))
            continue
        if source_kind == "journal":
            debit_minor = int(row.get("debit_amount_minor", 0))
            credit_minor = int(row.get("credit_amount_minor", 0))
            entry_date = _to_datetime(row.get("entry_date"))
            if entry_date is None:
                slot["period_debit"] += debit_minor
                slot["period_credit"] += credit_minor
                slot["balance_debit"] += debit_minor
                slot["balance_credit"] += credit_minor
                continue
            if period_from <= entry_date.date() <= period_to:
                slot["period_debit"] += debit_minor
                slot["period_credit"] += credit_minor
            if entry_date.date() <= period_to:
                slot["balance_debit"] += debit_minor
                slot["balance_credit"] += credit_minor
            continue
        if source_kind == "classification":
            amount_minor = int(row.get("amount_minor", 0))
            debit_minor = abs(amount_minor) if amount_minor < 0 else 0
            credit_minor = amount_minor if amount_minor > 0 else 0
            booked_at = _to_datetime(row.get("booked_at"))
            if booked_at is None:
                slot["period_debit"] += debit_minor
                slot["period_credit"] += credit_minor
                slot["balance_debit"] += debit_minor
                slot["balance_credit"] += credit_minor
                continue
            if period_from <= booked_at.date() <= period_to:
                slot["period_debit"] += debit_minor
                slot["period_credit"] += credit_minor
            if booked_at.date() <= period_to:
                slot["balance_debit"] += debit_minor
                slot["balance_credit"] += credit_minor
    return rollup


def _run_cross_report_checks(*, reports: dict[str, object]) -> dict[str, list[ReportIssueContract]]:
    warnings: list[ReportIssueContract] = []
    errors: list[ReportIssueContract] = []
    pnl_data = reports.get("pnl")
    bilan_data = reports.get("bilan")
    cash_flow_data = reports.get("cash_flow")
    tolerance_minor = _validation_tolerance_minor("cross_report_minor", default=1)
    if isinstance(pnl_data, dict) and isinstance(bilan_data, dict):
        pnl_net_income_minor = int(pnl_data.get("net_income_minor", 0))
        bilan_result_minor = int(bilan_data.get("resultat_exercice_minor", 0))
        if abs(pnl_net_income_minor - bilan_result_minor) > tolerance_minor:
            errors.append(
                _error(
                    "pnl_bilan_result_mismatch",
                    "P&L 与 Bilan 的 resultat_exercice 不一致，需人工复核映射与口径。",
                )
            )
    if isinstance(cash_flow_data, dict) and isinstance(bilan_data, dict):
        cash_flow_closing_minor = int(cash_flow_data.get("closing_cash_minor", 0))
        bilan_line_values = bilan_data.get("actif_line_values_minor")
        if isinstance(bilan_line_values, dict):
            bilan_cash_minor = int(bilan_line_values.get("disponibilites", 0))
            if abs(cash_flow_closing_minor - bilan_cash_minor) > tolerance_minor:
                warnings.append(
                    _warning(
                        "cash_matches_bank",
                        (
                            "现金流期末现金与 Bilan disponibilites 存在差异，"
                            "可能由映射或数据覆盖范围造成。"
                        ),
                    )
                )
    return {"warnings": warnings, "errors": errors}


def _extract_issues_from_report_result(
    report_result: dict[str, object],
    issue_key: str,
) -> list[ReportIssueContract]:
    raw_issues = report_result.get(issue_key)
    if not isinstance(raw_issues, list):
        return []
    issues: list[ReportIssueContract] = []
    for issue in raw_issues:
        if isinstance(issue, ReportIssueContract):
            issues.append(issue)
    return issues


def _normalize_section(raw_section: object) -> dict[str, object]:
    if not isinstance(raw_section, dict):
        raise ReportingError(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="report_mapping_invalid",
        )
    section_id = str(raw_section.get("id", ""))
    label_fr = str(raw_section.get("label_fr", section_id))
    raw_lines = raw_section.get("lines")
    if not isinstance(raw_lines, list):
        raise ReportingError(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="report_mapping_invalid",
        )
    normalized_lines: list[dict[str, object]] = []
    for line in raw_lines:
        if not isinstance(line, dict):
            continue
        line_id = str(line.get("id", ""))
        if not line_id:
            continue
        normalized_lines.append(line)
    return {
        "id": section_id,
        "label_fr": label_fr,
        "label_en": _nullable_str(raw_section.get("label_en")),
        "lines": normalized_lines,
    }


def _flatten_section_lines(sections: list[dict[str, object]]) -> list[dict[str, object]]:
    lines: list[dict[str, object]] = []
    for section in sections:
        raw_lines = section.get("lines")
        if not isinstance(raw_lines, list):
            continue
        for line in raw_lines:
            if isinstance(line, dict):
                lines.append(line)
    return lines


def _normalize_prefixes(raw_value: object) -> tuple[str, ...]:
    if not isinstance(raw_value, list):
        return ()
    prefixes: list[str] = []
    for item in raw_value:
        prefix = str(item).strip()
        if prefix:
            prefixes.append(prefix)
    return tuple(prefixes)


def _find_best_prefix_match(
    *,
    account_code: str,
    line_prefixes: list[tuple[str, tuple[str, ...]]],
) -> str | None:
    best_line_id: str | None = None
    best_prefix_length = -1
    for line_id, prefixes in line_prefixes:
        for prefix in prefixes:
            if not account_code.startswith(prefix):
                continue
            prefix_length = len(prefix)
            if prefix_length > best_prefix_length:
                best_prefix_length = prefix_length
                best_line_id = line_id
    return best_line_id


def _resolve_side_amount(*, side: str, debit_minor: int, credit_minor: int) -> int:
    if side == "debit":
        return debit_minor
    if side == "balance":
        return credit_minor - debit_minor
    return credit_minor


def _resolve_balance_amount(
    *,
    balance_side: str,
    debit_balance_minor: int,
    credit_balance_minor: int,
) -> int:
    if balance_side == "debit":
        return debit_balance_minor
    if balance_side == "balance":
        return credit_balance_minor - debit_balance_minor
    return credit_balance_minor


def _evaluate_formula(
    *,
    formula: str | None,
    line_values_minor: dict[str, int],
) -> int:
    if formula is None:
        return 0
    tokens = FORMULA_TOKEN_PATTERN.findall(formula)
    if not tokens:
        return 0
    sign = 1
    result_minor = 0
    for token in tokens:
        if token == "+":
            sign = 1
            continue
        if token == "-":
            sign = -1
            continue
        result_minor += sign * int(line_values_minor.get(token, 0))
    return result_minor


def _render_pnl_sections(
    *,
    sections: list[dict[str, object]],
    line_values_minor: dict[str, int],
    language: str,
) -> list[dict[str, object]]:
    rendered_sections: list[dict[str, object]] = []
    for section in sections:
        raw_lines = section.get("lines")
        if not isinstance(raw_lines, list):
            continue
        rendered_lines: list[dict[str, object]] = []
        for line in raw_lines:
            if not isinstance(line, dict):
                continue
            line_id = str(line.get("id", ""))
            rendered_lines.append(
                {
                    "id": line_id,
                    "label": _line_label(line=line, language=language),
                    "line_type": str(line.get("line_type", "account_sum")),
                    "value_minor": int(line_values_minor.get(line_id, 0)),
                    "display_level": int(line.get("display_level", 1)),
                    "bold": bool(line.get("bold", False)),
                }
            )
        rendered_sections.append(
            {
                "id": str(section.get("id", "")),
                "label": _line_label(line=section, language=language),
                "lines": rendered_lines,
            }
        )
    return rendered_sections


def _render_bilan_actif_sections(
    *,
    sections: list[dict[str, object]],
    actif_brut_minor: dict[str, int],
    actif_amort_minor: dict[str, int],
    actif_net_minor: dict[str, int],
    language: str,
) -> list[dict[str, object]]:
    rendered_sections: list[dict[str, object]] = []
    for section in sections:
        raw_lines = section.get("lines")
        if not isinstance(raw_lines, list):
            continue
        rendered_lines: list[dict[str, object]] = []
        for line in raw_lines:
            if not isinstance(line, dict):
                continue
            line_id = str(line.get("id", ""))
            rendered_lines.append(
                {
                    "id": line_id,
                    "label": _line_label(line=line, language=language),
                    "line_type": str(line.get("line_type", "account_sum")),
                    "brut_minor": int(actif_brut_minor.get(line_id, 0)),
                    "amort_minor": int(actif_amort_minor.get(line_id, 0)),
                    "net_minor": int(actif_net_minor.get(line_id, 0)),
                }
            )
        rendered_sections.append(
            {
                "id": str(section.get("id", "")),
                "label": _line_label(line=section, language=language),
                "lines": rendered_lines,
            }
        )
    return rendered_sections


def _render_bilan_passif_sections(
    *,
    sections: list[dict[str, object]],
    passif_values_minor: dict[str, int],
    language: str,
) -> list[dict[str, object]]:
    rendered_sections: list[dict[str, object]] = []
    for section in sections:
        raw_lines = section.get("lines")
        if not isinstance(raw_lines, list):
            continue
        rendered_lines: list[dict[str, object]] = []
        for line in raw_lines:
            if not isinstance(line, dict):
                continue
            line_id = str(line.get("id", ""))
            rendered_lines.append(
                {
                    "id": line_id,
                    "label": _line_label(line=line, language=language),
                    "line_type": str(line.get("line_type", "account_sum")),
                    "value_minor": int(passif_values_minor.get(line_id, 0)),
                }
            )
        rendered_sections.append(
            {
                "id": str(section.get("id", "")),
                "label": _line_label(line=section, language=language),
                "lines": rendered_lines,
            }
        )
    return rendered_sections


def _line_label(*, line: dict[str, object], language: str) -> str:
    if language == "en":
        label_en = _nullable_str(line.get("label_en"))
        if label_en:
            return label_en
    label_fr = _nullable_str(line.get("label_fr"))
    if label_fr:
        return label_fr
    return str(line.get("id", ""))


def _sum_pnl_revenue_minor(rollup: dict[str, dict[str, int]]) -> int:
    total_minor = 0
    for account_code, amount_set in rollup.items():
        if account_code.startswith("7"):
            total_minor += int(amount_set["period_credit"]) - int(amount_set["period_debit"])
    return total_minor


def _sum_pnl_expense_minor(rollup: dict[str, dict[str, int]]) -> int:
    total_minor = 0
    for account_code, amount_set in rollup.items():
        if account_code.startswith("6"):
            total_minor += int(amount_set["period_debit"]) - int(amount_set["period_credit"])
    return total_minor


def _extract_pnl_key_figures(line_values_minor: dict[str, int]) -> dict[str, int]:
    key_ids = (
        "chiffre_affaires_net",
        "total_produits_exploitation",
        "total_charges_exploitation",
        "resultat_exploitation",
        "resultat_financier",
        "resultat_courant_avant_impots",
        "resultat_exceptionnel",
        "benefice_ou_perte",
    )
    return {key_id: int(line_values_minor.get(key_id, 0)) for key_id in key_ids}


def _validate_bilan_line_values(
    actif_brut_minor: dict[str, int],
    actif_amort_minor: dict[str, int],
) -> list[ReportIssueContract]:
    warnings: list[ReportIssueContract] = []
    tolerance_minor = _validation_tolerance_minor("bilan_balance_minor", default=1)
    for line_id, brut_minor in actif_brut_minor.items():
        amort_minor = int(actif_amort_minor.get(line_id, 0))
        if brut_minor < 0:
            warnings.append(
                _warning(
                    "actif_brut_positive",
                    f"{line_id} 的 brut 为负值，建议复核分类或科目映射。",
                )
            )
        if amort_minor - brut_minor > tolerance_minor:
            warnings.append(
                _warning(
                    "amort_not_exceeds_brut",
                    f"{line_id} 的 amort 大于 brut，可能存在折旧映射异常。",
                )
            )
    return warnings


def _resolve_cash_flow_bucket(account_code: str) -> str:
    if account_code.startswith(("20", "21", "26", "27")):
        return "investing"
    if account_code.startswith(("10", "11", "12", "13", "14", "16", "17", "18", "455", "519")):
        return "financing"
    return "operating"


def _account_matches_any_prefix(account_code: str, prefixes: tuple[str, ...]) -> bool:
    return any(account_code.startswith(prefix) for prefix in prefixes)


def _validation_tolerance_minor(field_name: str, *, default: int) -> int:
    rules = _load_validation_rules()
    raw_tolerances = rules.get("tolerances")
    if not isinstance(raw_tolerances, dict):
        return default
    raw_value = raw_tolerances.get(field_name)
    if isinstance(raw_value, int):
        return raw_value
    return default


def _to_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)
    return None


def _build_snapshot_id(
    *,
    source_mode: str,
    source_version: str,
    rule_version: str,
    period_from: date,
    period_to: date,
) -> str:
    #     # snapshot_id 需要同时编码“输入数据版本 + 规则版本 + 期间”。
    # 这样当同一期间发生重新分类、补录分录或规则升级时，
    # 可以在版本追溯中明确区分“数据变化”与“规则变化”。
    digest = hashlib.sha256(
        (
            f"{source_mode}|{source_version}|{rule_version}|"
            f"{period_from.isoformat()}|{period_to.isoformat()}"
        ).encode()
    ).hexdigest()[:24]
    return f"snapshot_{period_from.strftime('%Y%m%d')}_{period_to.strftime('%Y%m%d')}_{digest}"


def _error(code: str, message: str) -> ReportIssueContract:
    return ReportIssueContract(code=code, message=message, severity="error")


def _warning(code: str, message: str) -> ReportIssueContract:
    return ReportIssueContract(code=code, message=message, severity="warning")


def _normalize_requested_template(requested_template: str | None) -> str | None:
    if requested_template is None:
        return None
    value = requested_template.strip().lower()
    return value or None


def _normalize_json_object(raw_value: Any) -> dict[str, object]:
    return raw_value if isinstance(raw_value, dict) else {}


def _nullable_str(value: Any) -> str | None:
    return str(value) if isinstance(value, str) else None


def _require_date(raw_value: str | None, *, field_name: str) -> date:
    if raw_value is None:
        raise ReportingError(status_code=HTTP_422_STATUS, detail=field_name)
    return date.fromisoformat(raw_value)


def _build_artifact_id(*, report_type: str, period_key: str, version_no: int) -> str:
    return f"report_{report_type}_{period_key.replace('-', '')}_v{version_no}_{uuid4().hex[:8]}"


def _datetime_to_iso(raw_value: Any) -> str | None:
    if raw_value is None:
        return None
    if hasattr(raw_value, "isoformat"):
        return str(raw_value.isoformat())
    return str(raw_value)


def _first_existing_string(row: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        value = row.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


from keeya_api.application.reporting_engine_strict_statutory import (  # noqa: E402
    _build_bilan_report,
    _build_cash_flow_report,
    _build_pnl_report,
)

__all__ = (
    "DEFAULT_RULE_VERSION",
    "ReportingError",
    "_build_account_rollup",
    "_build_artifact_id",
    "_build_bilan_report",
    "_build_cash_flow_report",
    "_build_pnl_report",
    "_build_snapshot_id",
    "_datetime_to_iso",
    "_load_enterprise_rules",
)
