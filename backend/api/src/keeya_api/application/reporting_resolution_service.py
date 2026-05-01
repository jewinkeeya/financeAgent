"""Reporting source/template/snapshot resolution helpers.

这些函数从原 `reporting.py` 拆出，保持原有算法和错误语义不变；生成服务只消费
这里输出的结构化结果，避免 facade 再承担取数和快照构建职责。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy.engine import Connection

from keeya_api.application import ledger_control
from keeya_api.application.reporting_engine import (
    DEFAULT_RULE_VERSION,
    ReportingError,
    _apply_template_override,
    _build_account_rollup,
    _build_bilan_report,
    _build_cash_flow_report,
    _build_pnl_report,
    _build_snapshot_id,
    _extract_global_fallback,
    _extract_issues_from_report_result,
    _is_report_regime_conflict,
    _journal_rows_unbalanced,
    _load_enterprise_rules,
    _normalize_json_object,
    _normalize_requested_template,
    _resolve_enterprise_template_pair,
    _resolve_template_used_label,
    _run_cross_report_checks,
    _warning,
)
from keeya_api.application.reporting_version_service import (
    ALL_REPORT_TYPES,
    DEFAULT_REPORT_LANGUAGE,
    HTTP_422_STATUS,
    OPERATING_DISCLAIMER,
    REPORT_ENGINE_VERSION,
)
from keeya_api.infra.reporting_store import (
    count_pending_accounting_events_for_period,
    count_pending_postings_for_period,
    count_untraceable_clearing_lines_for_period,
    get_period_transaction_classification_counts,
    list_classified_transaction_rows_through_period_end,
    list_ledger_rows_for_period,
    list_posted_journal_rows_through_period_end,
    to_utc_datetime,
)
from keeya_contracts.shared import ReportGenerateRequestContract, ReportIssueContract


@dataclass(frozen=True, slots=True)
class _TemplateResolution:
    """模板解析结果。"""

    template_used: str
    pnl_template: str
    bilan_template: str
    enterprise_type: str
    default_format_used: bool
    rule_version: str
    warnings: tuple[ReportIssueContract, ...]


@dataclass(frozen=True, slots=True)
class _SourceResolution:
    """取数结果与 fallback 元数据。"""

    source_mode: str
    rows: tuple[dict[str, Any], ...]
    warnings: tuple[ReportIssueContract, ...]
    disclaimer: str | None


@dataclass(frozen=True, slots=True)
class _SnapshotBuildResult:
    """报表快照构建结果。"""

    snapshot: dict[str, object]
    warnings: tuple[ReportIssueContract, ...]
    errors: tuple[ReportIssueContract, ...]

def _resolve_template(
    *,
    request: ReportGenerateRequestContract,
    enterprise_types: list[str],
    report_regime: str | None,
) -> _TemplateResolution:
    """解析最终模板与模板冲突 warning/error。

    关键边界：
    1. `enterprise_type` 是模板主真相源；
    2. `report_regime` 只参与 fallback/context，不覆盖真相源；
    3. `requested_template` 仅在显式指定且不违法法定下限时生效。
    """

    rules = _load_enterprise_rules()
    requested_template = _normalize_requested_template(request.requested_template)
    warnings: list[ReportIssueContract] = []
    default_format_used = False
    rule_version = str(rules.get("rule_version", DEFAULT_RULE_VERSION))
    enterprise_type: str | None = None
    if len(enterprise_types) > 1:
        if request.report_family == "operating" and not request.strict_mode:
            warnings.append(
                _warning(
                    "enterprise_profile_conflict",
                    "存在多个 enterprise_type，已回退到最保守模板。",
                )
            )
            enterprise_type = "grande"
        else:
            raise ReportingError(
                status_code=HTTP_422_STATUS,
                detail="enterprise_profile_conflict",
            )
    elif enterprise_types:
        enterprise_type = enterprise_types[0]

    if enterprise_type is None:
        fallback = _extract_global_fallback(rules)
        enterprise_type = fallback["default_enterprise_type"]
        default_format_used = True
        warnings.append(
            _warning(
                "missing_enterprise_type_fallback_used",
                "enterprise_type 缺失，已按 petite -> abrege 兜底。",
            )
        )

    resolved = _resolve_enterprise_template_pair(rules, enterprise_type)
    pnl_template = resolved["pnl"]
    bilan_template = resolved["bilan"]
    if requested_template is not None and requested_template not in {"auto"}:
        if requested_template not in {"base", "abrege"}:
            raise ReportingError(
                status_code=HTTP_422_STATUS,
                detail="unsupported_template",
            )
        if default_format_used:
            # 当 enterprise_type 缺失时无法做法定等级校验，信任用户显式意图。
            # 这可以让首次报表生成直接出结果，同时保留后续补全企业规模的对话引导。
            pnl_template = requested_template
            bilan_template = requested_template
        else:
            pnl_template, pnl_warn = _apply_template_override(
                legal_template=resolved["pnl"],
                requested_template=requested_template,
                report_label="pnl",
            )
            bilan_template, bilan_warn = _apply_template_override(
                legal_template=resolved["bilan"],
                requested_template=requested_template,
                report_label="bilan",
            )
            if pnl_warn is not None:
                warnings.append(pnl_warn)
            if bilan_warn is not None:
                warnings.append(bilan_warn)

    regime_conflict = _is_report_regime_conflict(
        report_regime=report_regime,
        report_type=request.report_type,
        pnl_template=pnl_template,
        bilan_template=bilan_template,
    )
    if regime_conflict:
        if request.report_family == "operating" and not request.strict_mode:
            warnings.append(
                _warning(
                    "enterprise_profile_conflict",
                    "enterprise_type 与 report_regime 不一致，已以 enterprise_type 为准。",
                )
            )
        else:
            raise ReportingError(
                status_code=HTTP_422_STATUS,
                detail="enterprise_profile_conflict",
            )

    template_used = _resolve_template_used_label(
        report_type=request.report_type,
        pnl_template=pnl_template,
        bilan_template=bilan_template,
    )
    return _TemplateResolution(
        template_used=template_used,
        pnl_template=pnl_template,
        bilan_template=bilan_template,
        enterprise_type=enterprise_type,
        default_format_used=default_format_used,
        rule_version=rule_version,
        warnings=tuple(warnings),
    )


def _resolve_source_rows(
    *,
    connection: Connection,
    company_id: str,
    period_key: str,
    period_from: date,
    period_to: date,
    report_type: str,
    report_family: str,
    strict_mode: bool,
    template_warnings: tuple[ReportIssueContract, ...],
) -> _SourceResolution:
    """按固定优先级解析报表计算真相源。

    优先级固定为：
    1. `ledger_account_balances`
    2. `posted_journal_entries`
    3. `classifications + transactions` 的 operating fallback
    一旦进入 fallback，必须同时附带 warning 与 disclaimer，避免调用方误认为是法定口径。
    """

    period_from_dt = to_utc_datetime(period_from, end_of_day=False)
    period_to_dt = to_utc_datetime(period_to, end_of_day=True)
    readiness = ledger_control.describe_control_layer_readiness(
        report_family=report_family,
        strict_mode=strict_mode,
    )

    control_layer_warning: ReportIssueContract | None = None
    if strict_mode or report_family != "operating":
        # 这里按 PRD 12/16 的“当前阶段 best-effort 严格口径”执行：
        # 1) `accounting_period / trial_balance_snapshot / fiscal_close_run` 还未完整启用时，
        #    不能直接宣称“法定可报送”；
        # 2) 但只要正式数据源（ledger 或 posted journal）可用，仍允许继续生成，
        #    并显式返回 warning 告知控制层未闭环；
        # 3) 真正阻断条件保留在后续 source 解析：没有正式数据源、存在 pending posting、
        #    或 strict 口径下借贷不平衡时仍会 fail。
        if (not readiness.supports_statutory_reporting) or (
            strict_mode and not readiness.supports_strict_reporting
        ):
            control_layer_warning = _warning(
                "statutory_controls_not_enabled",
                (
                    "当前仍是 best-effort 严格口径：尚未启用完整的期间关闭、"
                    "试算快照与关账控制层，结果不应直接视为法定报送闭环。"
                ),
            )

    pending_posting_count = count_pending_postings_for_period(
        connection,
        company_id=company_id,
        period_from=period_from_dt,
        period_to=period_to_dt,
    )
    pending_event_count = count_pending_accounting_events_for_period(
        connection,
        company_id=company_id,
        period_from=period_from_dt,
        period_to=period_to_dt,
    )
    if (strict_mode or report_family != "operating") and (
        pending_posting_count > 0 or pending_event_count > 0
    ):
        raise ReportingError(
            status_code=HTTP_422_STATUS,
            detail="pending_postings",
        )
    if strict_mode or report_family != "operating":
        classification_counts = get_period_transaction_classification_counts(
            connection,
            company_id=company_id,
            period_from=period_from_dt,
            period_to=period_to_dt,
        )
        if int(classification_counts["unclassified_tx_count"] or 0) > 0:
            raise ReportingError(
                status_code=HTTP_422_STATUS,
                detail="unexplained_bank_transactions",
            )
        if (
            count_untraceable_clearing_lines_for_period(
                connection,
                company_id=company_id,
                period_from=period_from_dt,
                period_to=period_to_dt,
            )
            > 0
        ):
            raise ReportingError(
                status_code=HTTP_422_STATUS,
                detail="untraceable_clearing_balance",
            )

    ledger_rows = list_ledger_rows_for_period(
        connection,
        company_id=company_id,
        period_key=period_key,
    )
    if ledger_rows:
        warnings: list[ReportIssueContract] = [*template_warnings]
        if control_layer_warning is not None:
            warnings.append(control_layer_warning)
        return _SourceResolution(
            source_mode="ledger_account_balances",
            rows=tuple({**dict(row), "source_kind": "ledger"} for row in ledger_rows),
            warnings=tuple(warnings),
            disclaimer=OPERATING_DISCLAIMER if report_family == "operating" else None,
        )

    journal_rows = list_posted_journal_rows_through_period_end(
        connection,
        company_id=company_id,
        period_to=period_to_dt,
    )
    if journal_rows:
        if (strict_mode or report_family != "operating") and _journal_rows_unbalanced(
            journal_rows=journal_rows,
            period_from=period_from_dt,
            period_to=period_to_dt,
        ):
            raise ReportingError(
                status_code=HTTP_422_STATUS,
                detail="trial_balance_unbalanced",
            )
        warnings = [*template_warnings]
        if control_layer_warning is not None:
            warnings.append(control_layer_warning)
        return _SourceResolution(
            source_mode="posted_journal_entries",
            rows=tuple({**dict(row), "source_kind": "journal"} for row in journal_rows),
            warnings=tuple(warnings),
            disclaimer=OPERATING_DISCLAIMER if report_family == "operating" else None,
        )

    if strict_mode:
        raise ReportingError(
            status_code=HTTP_422_STATUS,
            detail="strict_source_not_ready",
        )

    if report_family != "operating":
        raise ReportingError(
            status_code=HTTP_422_STATUS,
            detail="strict_source_not_ready",
        )

    classification_rows = list_classified_transaction_rows_through_period_end(
        connection,
        company_id=company_id,
        period_to=period_to_dt,
    )
    if not classification_rows:
        raise ReportingError(
            status_code=HTTP_422_STATUS,
            detail="strict_source_not_ready",
        )

    warnings = [
        *template_warnings,
        _warning(
            "operating_source_fallback_used",
            "正式 ledger/journal 不可用，已回退到 classifications + transactions 的经营口径。",
        ),
    ]
    return _SourceResolution(
        source_mode="classifications_transactions",
        rows=tuple({**dict(row), "source_kind": "classification"} for row in classification_rows),
        warnings=tuple(warnings),
        disclaimer=OPERATING_DISCLAIMER + " 本次结果包含现金基础 fallback。",
    )


def _build_snapshot(
    *,
    report_type: str,
    source_mode: str,
    source_version: str,
    rows: tuple[dict[str, Any], ...],
    period_from: date,
    period_to: date,
    template_resolution: _TemplateResolution,
) -> _SnapshotBuildResult:
    """基于映射规则生成结构化报表快照。"""

    rollup = _build_account_rollup(
        rows=rows,
        period_from=period_from,
        period_to=period_to,
    )
    snapshot_warnings: list[ReportIssueContract] = []
    snapshot_errors: list[ReportIssueContract] = []
    reports: dict[str, object] = {}
    pnl_result: dict[str, object] | None = None
    if report_type in {"pnl", "all", "bilan"}:
        pnl_result = _build_pnl_report(
            rollup=rollup,
            template=template_resolution.pnl_template,
            language=DEFAULT_REPORT_LANGUAGE,
        )
        snapshot_warnings.extend(_extract_issues_from_report_result(pnl_result, "warnings"))
        snapshot_errors.extend(_extract_issues_from_report_result(pnl_result, "errors"))
        if report_type in {"pnl", "all"}:
            reports["pnl"] = pnl_result["data"]
    if report_type in {"bilan", "all"}:
        bilan_result = _build_bilan_report(
            rollup=rollup,
            template=template_resolution.bilan_template,
            language=DEFAULT_REPORT_LANGUAGE,
            pnl_result=pnl_result,
        )
        snapshot_warnings.extend(_extract_issues_from_report_result(bilan_result, "warnings"))
        snapshot_errors.extend(_extract_issues_from_report_result(bilan_result, "errors"))
        reports["bilan"] = bilan_result["data"]
    if report_type in {"cash_flow", "all"}:
        cash_flow_result = _build_cash_flow_report(
            rollup=rollup,
            language=DEFAULT_REPORT_LANGUAGE,
        )
        snapshot_warnings.extend(_extract_issues_from_report_result(cash_flow_result, "warnings"))
        snapshot_errors.extend(_extract_issues_from_report_result(cash_flow_result, "errors"))
        reports["cash_flow"] = cash_flow_result["data"]

    cross_result = _run_cross_report_checks(reports=reports)
    snapshot_warnings.extend(cross_result["warnings"])
    snapshot_errors.extend(cross_result["errors"])
    snapshot = {
        "report_type": report_type,
        "source_mode": source_mode,
        "engine_version": REPORT_ENGINE_VERSION,
        "rule_version": template_resolution.rule_version,
        "snapshot_id": _build_snapshot_id(
            source_mode=source_mode,
            source_version=source_version,
            rule_version=template_resolution.rule_version,
            period_from=period_from,
            period_to=period_to,
        ),
        "enterprise_type": template_resolution.enterprise_type,
        "default_format_used": template_resolution.default_format_used,
        "template_plan": {
            "template_used": template_resolution.template_used,
            "pnl_template": template_resolution.pnl_template,
            "bilan_template": template_resolution.bilan_template,
        },
        "reports": reports,
    }
    return _SnapshotBuildResult(
        snapshot=snapshot,
        warnings=tuple(snapshot_warnings),
        errors=tuple(snapshot_errors),
    )


def _resolve_artifact_report_types(requested_report_type: str) -> tuple[str, ...]:
    """把请求类型映射为需要输出的 artifact 类型集合。

    - `all`：按 PRD 12.9 要求拆成三份独立 artifact（pnl/bilan/cash_flow）；
    - 其他类型：保持单 artifact 输出，兼容既有调用方语义。
    """

    if requested_report_type == "all":
        return ALL_REPORT_TYPES
    return (requested_report_type,)


def _build_artifact_snapshot_for_report_type(
    *,
    base_snapshot: dict[str, object],
    report_type: str,
    template_used: str,
) -> dict[str, object]:
    """从一次全量计算结果中裁剪单报表快照。

    `report_type=all` 时我们只计算一次，再按类型拆分输出。
    这里保留共同元信息（snapshot_id/source/rule/engine），只裁剪 `reports` 节点，
    保证三份 artifact 既共享同一输入快照，又各自对应单表内容。
    """

    base_reports = _normalize_json_object(base_snapshot.get("reports"))
    selected_report = base_reports.get(report_type)
    snapshot = {
        **base_snapshot,
        "report_type": report_type,
        "reports": (
            {}
            if selected_report is None
            else {
                report_type: selected_report,
            }
        ),
    }
    template_plan = _normalize_json_object(base_snapshot.get("template_plan"))
    if template_plan:
        snapshot["template_plan"] = {
            **template_plan,
            "template_used": template_used,
        }
    comparison = _normalize_json_object(base_snapshot.get("comparison"))
    if comparison:
        previous_reports = _normalize_json_object(comparison.get("previous_reports"))
        previous_selected_report = previous_reports.get(report_type)
        # comparison 节点也要跟随单报表 artifact 裁剪：
        # 否则 `report_type=all` 拆分后的单表 detail 会携带其它报表的前期数据，
        # 破坏“一个 artifact 对应一类报表”的读取边界。
        snapshot["comparison"] = {
            **comparison,
            "previous_reports": (
                {}
                if previous_selected_report is None
                else {
                    report_type: previous_selected_report,
                }
            ),
        }
    return snapshot
