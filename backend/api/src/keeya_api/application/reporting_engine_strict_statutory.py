from __future__ import annotations

from fastapi import status

from keeya_api.application.reporting_engine import (
    BILAN_MAPPING_FILE_BY_TEMPLATE,
    CASH_ACCOUNT_PREFIXES,
    PNL_MAPPING_FILE_BY_TEMPLATE,
    ReportingError,
    _account_matches_any_prefix,
    _evaluate_formula,
    _extract_pnl_key_figures,
    _find_best_prefix_match,
    _flatten_section_lines,
    _load_mapping_json,
    _normalize_prefixes,
    _normalize_section,
    _nullable_str,
    _render_bilan_actif_sections,
    _render_bilan_passif_sections,
    _render_pnl_sections,
    _resolve_balance_amount,
    _resolve_cash_flow_bucket,
    _resolve_side_amount,
    _sum_pnl_expense_minor,
    _sum_pnl_revenue_minor,
    _validate_bilan_line_values,
    _validation_tolerance_minor,
    _warning,
)
from keeya_contracts.shared import ReportIssueContract


def _build_pnl_report(
    *,
    rollup: dict[str, dict[str, int]],
    template: str,
    language: str,
) -> dict[str, object]:
    # 法定 P&L 渲染逻辑从 facade 拆出，仍只消费确定性 rollup
    # 和只读映射 JSON，不读取聊天文本或临时页面状态。
    file_name = PNL_MAPPING_FILE_BY_TEMPLATE.get(template, "pnl_abrege.json")
    mapping = _load_mapping_json(file_name)
    raw_sections = mapping.get("sections")
    if not isinstance(raw_sections, list):
        raise ReportingError(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="report_mapping_invalid",
        )
    sections: list[dict[str, object]] = [_normalize_section(item) for item in raw_sections]
    line_definitions = _flatten_section_lines(sections)
    account_line_prefixes: list[tuple[str, tuple[str, ...]]] = []
    line_by_id: dict[str, dict[str, object]] = {}
    for line in line_definitions:
        line_id = str(line["id"])
        line_by_id[line_id] = line
        if str(line.get("line_type")) != "account_sum":
            continue
        prefixes = _normalize_prefixes(line.get("pcg_accounts"))
        if prefixes:
            account_line_prefixes.append((line_id, prefixes))

    line_values_minor: dict[str, int] = {str(line["id"]): 0 for line in line_definitions}
    warnings: list[ReportIssueContract] = []
    errors: list[ReportIssueContract] = []
    for account_code, amount_set in rollup.items():
        matched_line_id = _find_best_prefix_match(
            account_code=account_code,
            line_prefixes=account_line_prefixes,
        )
        period_debit_minor = int(amount_set["period_debit"])
        period_credit_minor = int(amount_set["period_credit"])
        if matched_line_id is None:
            if period_debit_minor != 0 or period_credit_minor != 0:
                warnings.append(
                    _warning(
                        "unmapped_pcg_account",
                        f"科目 {account_code} 在 P&L 映射中未命中，已从本次汇总中排除。",
                    )
                )
            continue
        line = line_by_id[matched_line_id]
        side = str(line.get("side", "credit"))
        sign = str(line.get("sign", "positive"))
        value_minor = _resolve_side_amount(
            side=side,
            debit_minor=period_debit_minor,
            credit_minor=period_credit_minor,
        )
        if sign == "negative":
            value_minor = -value_minor
        line_values_minor[matched_line_id] += value_minor

    for line in line_definitions:
        line_id = str(line["id"])
        line_type = str(line.get("line_type", "account_sum"))
        if line_type in {"formula", "subtotal"}:
            formula = _nullable_str(line.get("formula"))
            line_values_minor[line_id] = _evaluate_formula(
                formula=formula,
                line_values_minor=line_values_minor,
            )

    revenue_minor = _sum_pnl_revenue_minor(rollup)
    expense_minor = _sum_pnl_expense_minor(rollup)
    net_income_minor = line_values_minor.get("benefice_ou_perte", revenue_minor - expense_minor)
    if line_values_minor.get("chiffre_affaires_net", 0) < 0:
        warnings.append(
            _warning(
                "no_negative_revenue",
                "Montant net du chiffre d'affaires 为负值，建议复核分类口径。",
            )
        )
    if line_values_minor.get("total_charges_exploitation", 0) < 0:
        warnings.append(
            _warning(
                "charges_positive",
                "Total des charges d'exploitation 为负值，建议检查收入/费用科目方向。",
            )
        )

    rendered_sections = _render_pnl_sections(
        sections=sections,
        line_values_minor=line_values_minor,
        language=language,
    )
    key_figures = _extract_pnl_key_figures(line_values_minor)
    data = {
        "template": template,
        "language": language,
        "sections": rendered_sections,
        "line_values_minor": line_values_minor,
        "key_figures": key_figures,
        "revenue_minor": revenue_minor,
        "expense_minor": expense_minor,
        "net_income_minor": net_income_minor,
    }
    return {
        "data": data,
        "warnings": warnings,
        "errors": errors,
    }


def _build_bilan_report(
    *,
    rollup: dict[str, dict[str, int]],
    template: str,
    language: str,
    pnl_result: dict[str, object] | None,
) -> dict[str, object]:
    file_name = BILAN_MAPPING_FILE_BY_TEMPLATE.get(template, "bilan_abrege.json")
    mapping = _load_mapping_json(file_name)
    raw_actif_sections = mapping.get("actif_sections")
    raw_passif_sections = mapping.get("passif_sections")
    if not isinstance(raw_actif_sections, list) or not isinstance(raw_passif_sections, list):
        raise ReportingError(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="report_mapping_invalid",
        )
    actif_sections = [_normalize_section(item) for item in raw_actif_sections]
    passif_sections = [_normalize_section(item) for item in raw_passif_sections]
    actif_lines = _flatten_section_lines(actif_sections)
    passif_lines = _flatten_section_lines(passif_sections)

    passif_line_by_id: dict[str, dict[str, object]] = {
        str(line["id"]): line for line in passif_lines
    }
    actif_brut_prefixes: list[tuple[str, tuple[str, ...]]] = []
    actif_amort_prefixes: list[tuple[str, tuple[str, ...]]] = []
    for line in actif_lines:
        line_id = str(line["id"])
        if str(line.get("line_type")) != "account_sum":
            continue
        brut_prefixes = _normalize_prefixes(line.get("pcg_brut"))
        amort_prefixes = _normalize_prefixes(line.get("pcg_amort"))
        if brut_prefixes:
            actif_brut_prefixes.append((line_id, brut_prefixes))
        if amort_prefixes:
            actif_amort_prefixes.append((line_id, amort_prefixes))

    passif_prefixes: list[tuple[str, tuple[str, ...]]] = []
    for line in passif_lines:
        if str(line.get("line_type")) != "account_sum":
            continue
        prefixes = _normalize_prefixes(line.get("pcg_accounts"))
        if prefixes:
            passif_prefixes.append((str(line["id"]), prefixes))

    actif_brut_minor: dict[str, int] = {str(line["id"]): 0 for line in actif_lines}
    actif_amort_minor: dict[str, int] = {str(line["id"]): 0 for line in actif_lines}
    actif_net_minor: dict[str, int] = {str(line["id"]): 0 for line in actif_lines}
    passif_values_minor: dict[str, int] = {str(line["id"]): 0 for line in passif_lines}
    warnings: list[ReportIssueContract] = []
    errors: list[ReportIssueContract] = []
    for account_code, amount_set in rollup.items():
        balance_debit_minor = int(amount_set["balance_debit"])
        balance_credit_minor = int(amount_set["balance_credit"])
        debit_balance_minor = max(balance_debit_minor - balance_credit_minor, 0)
        credit_balance_minor = max(balance_credit_minor - balance_debit_minor, 0)
        matched_brut_line = _find_best_prefix_match(
            account_code=account_code,
            line_prefixes=actif_brut_prefixes,
        )
        matched_amort_line = _find_best_prefix_match(
            account_code=account_code,
            line_prefixes=actif_amort_prefixes,
        )
        matched_passif_line = _find_best_prefix_match(
            account_code=account_code,
            line_prefixes=passif_prefixes,
        )
        if matched_brut_line is not None:
            actif_brut_minor[matched_brut_line] += debit_balance_minor
        if matched_amort_line is not None:
            actif_amort_minor[matched_amort_line] += credit_balance_minor
        if matched_passif_line is not None:
            line = passif_line_by_id[matched_passif_line]
            balance_side = str(line.get("balance_side", "credit"))
            passif_values_minor[matched_passif_line] += _resolve_balance_amount(
                balance_side=balance_side,
                debit_balance_minor=debit_balance_minor,
                credit_balance_minor=credit_balance_minor,
            )
        if (
            matched_brut_line is None
            and matched_amort_line is None
            and matched_passif_line is None
            and (balance_debit_minor != 0 or balance_credit_minor != 0)
        ):
            warnings.append(
                _warning(
                    "unmapped_pcg_account",
                    f"科目 {account_code} 在 Bilan 映射中未命中，已从本次汇总中排除。",
                )
            )

    for line in actif_lines:
        line_id = str(line["id"])
        line_type = str(line.get("line_type", "account_sum"))
        if line_type == "account_sum":
            actif_net_minor[line_id] = actif_brut_minor[line_id] - actif_amort_minor[line_id]
            continue
        if line_type in {"formula", "subtotal"}:
            formula = _nullable_str(line.get("formula"))
            actif_net_minor[line_id] = _evaluate_formula(
                formula=formula,
                line_values_minor=actif_net_minor,
            )

    pnl_net_income_minor = 0
    if pnl_result is not None:
        raw_data = pnl_result.get("data")
        if isinstance(raw_data, dict):
            pnl_net_income_minor = int(raw_data.get("net_income_minor", 0))
    for line in passif_lines:
        line_id = str(line["id"])
        line_type = str(line.get("line_type", "account_sum"))
        if line_type == "injected" and line_id == "resultat_exercice":
            passif_values_minor[line_id] = pnl_net_income_minor
            continue
        if line_type in {"formula", "subtotal"}:
            formula = _nullable_str(line.get("formula"))
            passif_values_minor[line_id] = _evaluate_formula(
                formula=formula,
                line_values_minor=passif_values_minor,
            )

    actif_rendered_sections = _render_bilan_actif_sections(
        sections=actif_sections,
        actif_brut_minor=actif_brut_minor,
        actif_amort_minor=actif_amort_minor,
        actif_net_minor=actif_net_minor,
        language=language,
    )
    passif_rendered_sections = _render_bilan_passif_sections(
        sections=passif_sections,
        passif_values_minor=passif_values_minor,
        language=language,
    )
    total_general_actif_minor = actif_net_minor.get("total_general_actif", 0)
    total_general_passif_minor = passif_values_minor.get("total_general_passif", 0)
    tolerance_minor = _validation_tolerance_minor("bilan_balance_minor", default=1)
    ecart_minor = total_general_actif_minor - total_general_passif_minor
    if abs(ecart_minor) > tolerance_minor:
        warnings.append(
            _warning(
                "bilan_balance_ecart",
                (
                    f"Bilan 不平衡，差异 {ecart_minor / 100:.2f} EUR。"
                    "已添加 Ecart non affecte 行用于展示差异。"
                ),
            )
        )
    if abs(ecart_minor) > 0:
        passif_rendered_sections.append(
            {
                "id": "ecart_non_affecte_section",
                "label": "Ecart non affecte",
                "lines": [
                    {
                        "id": "ecart_non_affecte",
                        "label": "Ecart non affecte",
                        "line_type": "formula",
                        "value_minor": ecart_minor,
                    }
                ],
            }
        )
    total_general_passif_adjusted_minor = total_general_passif_minor + ecart_minor
    warnings.extend(_validate_bilan_line_values(actif_brut_minor, actif_amort_minor))
    data = {
        "template": template,
        "language": language,
        "actif_sections": actif_rendered_sections,
        "passif_sections": passif_rendered_sections,
        "actif_line_values_minor": actif_net_minor,
        "passif_line_values_minor": passif_values_minor,
        "total_general_actif_minor": total_general_actif_minor,
        "total_general_passif_minor": total_general_passif_adjusted_minor,
        "ecart_non_affecte_minor": ecart_minor,
        "assets_minor": total_general_actif_minor,
        "liabilities_minor": max(
            total_general_passif_adjusted_minor
            - passif_values_minor.get("total_capitaux_propres", 0),
            0,
        ),
        "equity_minor": passif_values_minor.get("total_capitaux_propres", 0),
        "resultat_exercice_minor": passif_values_minor.get("resultat_exercice", 0),
    }
    return {
        "data": data,
        "warnings": warnings,
        "errors": errors,
    }


def _build_cash_flow_report(
    *,
    rollup: dict[str, dict[str, int]],
    language: str,
) -> dict[str, object]:
    operating_minor = 0
    investing_minor = 0
    financing_minor = 0
    opening_cash_minor = 0
    closing_cash_minor = 0
    has_cash_account_balance = False
    warnings: list[ReportIssueContract] = []
    for account_code, amount_set in rollup.items():
        period_net_minor = int(amount_set["period_credit"]) - int(amount_set["period_debit"])
        bucket = _resolve_cash_flow_bucket(account_code)
        if bucket == "investing":
            investing_minor += period_net_minor
        elif bucket == "financing":
            financing_minor += period_net_minor
        else:
            operating_minor += period_net_minor
        if _account_matches_any_prefix(account_code, CASH_ACCOUNT_PREFIXES):
            has_cash_account_balance = True
            opening_cash_minor += (
                int(amount_set["opening_debit"]) - int(amount_set["opening_credit"])
            )
            closing_cash_minor += (
                int(amount_set["balance_debit"]) - int(amount_set["balance_credit"])
            )
    net_change_minor = operating_minor + investing_minor + financing_minor
    if has_cash_account_balance:
        balance_delta_minor = closing_cash_minor - opening_cash_minor
        tolerance_minor = _validation_tolerance_minor("cross_report_minor", default=1)
        if abs(balance_delta_minor - net_change_minor) > tolerance_minor:
            warnings.append(
                _warning(
                    "cash_flow_reconciliation_gap",
                    "现金流分组净变动与现金账户期初/期末差异不一致，建议复核分组映射。",
                )
            )
        net_change_minor = balance_delta_minor
    else:
        opening_cash_minor = 0
        closing_cash_minor = net_change_minor

    data = {
        "template": "direct",
        "language": language,
        "sections": [
            {
                "id": "operating",
                "label": "Flux de tresorerie d'exploitation",
                "value_minor": operating_minor,
            },
            {
                "id": "investing",
                "label": "Flux de tresorerie d'investissement",
                "value_minor": investing_minor,
            },
            {
                "id": "financing",
                "label": "Flux de tresorerie de financement",
                "value_minor": financing_minor,
            },
        ],
        "net_cash_from_operating_minor": operating_minor,
        "net_cash_from_investing_minor": investing_minor,
        "net_cash_from_financing_minor": financing_minor,
        "net_change_in_cash_minor": net_change_minor,
        "opening_cash_minor": opening_cash_minor,
        "closing_cash_minor": closing_cash_minor,
        "net_cash_minor": net_change_minor,
    }
    return {
        "data": data,
        "warnings": warnings,
        "errors": [],
    }
