"""Main Chat 报表结果 preview 渲染。"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.engine import RowMapping

from keeya_api.application.report_generation_task import report_generation_request_from_job
from keeya_api.infra.database import get_engine
from keeya_api.infra.report_task_store import (
    REPORT_GENERATION_JOB_TYPE,
    ReportGenerationTaskJobRecord,
    get_report_generation_task_job,
)
from keeya_contracts.auth import AuthContext
from keeya_domain import TaskState, VerificationStatus
from migrations.schema import export_files, report_artifacts

from .chat_result_renderer import ResultPreview

_TERMINAL_TASK_STATES = {"succeeded", "failed", "cancelled", "expired"}
_REPORT_TYPE_LABELS = {
    "zh": {
        "pnl": "利润表",
        "bilan": "资产负债表",
        "cash_flow": "现金流量表",
    },
    "en": {
        "pnl": "profit and loss report",
        "bilan": "balance sheet",
        "cash_flow": "cash flow statement",
    },
}
_REPORT_DETAIL_ROUTE_PREFIX = "/app/artifacts/reports"
_FAILURE_MESSAGES = {
    "zh": {
        "no_data": "当前期间没有可用于报表的交易数据，请先导入银行流水及凭证并完成分类。",
        "no_classifications": "当前期间没有已分类交易，请先导入银行流水及凭证并完成分类。",
        "incomplete_classifications": "当前期间仍有未分类交易，严格口径下不能生成报表。",
        "strict_source_not_ready": "尚无可用于报表的正式业务结果，请先完成分类、对账或过账。",
        "pending_postings": "当前期间仍有待处理过账事项，暂不能生成严格口径报表。",
        "trial_balance_unbalanced": "当前期间试算不平衡，暂不能生成严格口径报表。",
        "artifact_missing": "报表任务已执行，但正式 artifact 缺失，请联系管理员复核。",
        "export_file_missing": "报表已生成，但正式导出文件缺失，请重新生成或联系管理员。",
        "export_file_inaccessible": "报表已生成，但导出文件当前不可访问，请重新生成或联系管理员。",
    },
    "en": {
        "no_data": (
            "There are no transactions available for this reporting period. "
            "Import bank statements and vouchers, then complete classification first."
        ),
        "no_classifications": (
            "There are no classified transactions for this reporting period. "
            "Import bank statements and vouchers, then complete classification first."
        ),
        "incomplete_classifications": (
            "This period still has unclassified transactions, "
            "so strict reports cannot be generated."
        ),
        "strict_source_not_ready": (
            "There is no formal business result ready for reports yet. "
            "Complete classification, reconciliation, or posting first."
        ),
        "pending_postings": (
            "This period still has pending posting work, so strict reports cannot be generated."
        ),
        "trial_balance_unbalanced": (
            "The trial balance for this period is not balanced, "
            "so strict reports cannot be generated."
        ),
        "artifact_missing": (
            "The report task ran, but the formal artifact is missing. "
            "Ask an administrator to review it."
        ),
        "export_file_missing": (
            "The report was generated, but the formal export file is missing. "
            "Regenerate it or ask an administrator to review it."
        ),
        "export_file_inaccessible": (
            "The report was generated, but the export file is not accessible right now. "
            "Regenerate it or ask an administrator to review it."
        ),
    },
}


def render_report_result_preview(
    *,
    job_id: str,
    auth_context: AuthContext,
    response_language: str | None = None,
    report_content_language: str | None = None,
    report_content_copy: Mapping[str, object] | None = None,
    language_resolution_source: str | None = None,
    language_provider_error_code: str | None = None,
) -> ResultPreview:
    """按正式任务和 artifact 行渲染 Main Chat 报表结果。

    这里等价于 Java 项目里的只读 ViewModel 组装：
    - job/checker 表达任务执行与可信度；
    - report_artifacts 表达正式业务结果；
    - export_files 只用于证明下载文件已经物化，不在聊天层重算报表。
    """

    # 中文注释：历史调用没有用户消息上下文时保持中文摘要，避免改动旧测试和
    # 手工诊断脚本；Main Chat 新链路会显式传入 response/report content 两种语言。
    language = _normalize_summary_language(response_language, default="zh")
    # 中文注释：聊天摘要模板目前只内置中英文，但报表卡片 copy 可以由 i18n 字典
    # 或模型兜底承接更多语言。因此 content_language 允许保留合法语言码，前端再按
    # “内置字典优先，无字典才用模型 copy”的规则展示产品关键 UI。
    content_language = _normalize_report_content_language(report_content_language, default=language)

    try:
        job = get_report_generation_task_job(job_id)
    except Exception:
        return _preview(
            {
                "status": "unavailable",
                "task_state": None,
                "verification_status": None,
                "business_trustworthy": False,
                "business_result_generated": False,
                "reason_code": "preview_record_unavailable",
            },
            _generic_unavailable_message(language),
        )
    if job.company_id != auth_context.company_id:
        return _preview(
            {
                "status": "access_denied",
                "task_state": None,
                "verification_status": None,
                "business_trustworthy": False,
                "business_result_generated": False,
                "reason_code": "preview_unavailable",
            },
            _access_denied_message(language),
        )

    task_state = job.task_state.value
    verification_status = job.verification_status.value
    if task_state not in _TERMINAL_TASK_STATES:
        return _preview(
            {
                "status": "in_progress",
                "task_state": task_state,
                "verification_status": verification_status,
                "business_trustworthy": False,
                "business_result_generated": False,
            },
            _in_progress_message(language),
        )
    if task_state != TaskState.SUCCEEDED.value:
        return _failed_preview(job=job, reason_code=_job_failure_reason(job), language=language)

    artifact_rows = _load_artifacts_for_job(job)
    computed_status = _compute_artifact_verification_status(
        job_status=verification_status,
        artifact_rows=artifact_rows,
    )
    if not artifact_rows:
        return _failed_preview(job=job, reason_code="artifact_missing", language=language)

    export_rows = _load_export_rows(
        auth_context.company_id,
        [str(row["id"]) for row in artifact_rows],
    )
    payload = _completed_payload(
        job=job,
        artifact_rows=artifact_rows,
        export_rows=export_rows,
        verification_status=computed_status,
        response_language=language,
        report_content_language=content_language,
        report_content_copy=report_content_copy,
        language_resolution_source=language_resolution_source,
        language_provider_error_code=language_provider_error_code,
    )
    return _preview(payload, _completed_summary(payload, language=language))


def _failed_preview(
    *,
    job: ReportGenerationTaskJobRecord,
    reason_code: str,
    language: str,
) -> ResultPreview:
    payload = {
        "status": "failed",
        "task_state": job.task_state.value,
        "verification_status": VerificationStatus.FAIL.value,
        "business_trustworthy": False,
        "business_result_generated": False,
        "reason_code": reason_code,
        "primary_reason_code": reason_code,
        "job_id": job.job_id,
        "job_type": job.job_type,
    }
    return _preview(
        payload,
        _FAILURE_MESSAGES[language].get(reason_code, _generic_failure_message(language)),
    )


def _completed_payload(
    *,
    job: ReportGenerationTaskJobRecord,
    artifact_rows: Sequence[RowMapping],
    export_rows: Sequence[RowMapping],
    verification_status: str,
    response_language: str,
    report_content_language: str,
    report_content_copy: Mapping[str, object] | None,
    language_resolution_source: str | None,
    language_provider_error_code: str | None,
) -> dict[str, object]:
    request = report_generation_request_from_job(job)
    artifact_ids = [str(row["id"]) for row in artifact_rows]
    export_counts = _export_count_by_artifact(export_rows)
    warnings = _collect_issues(artifact_rows, key="warnings_json")
    errors = _collect_issues(artifact_rows, key="errors_json")
    payload: dict[str, object] = {
        "status": "completed" if verification_status != VerificationStatus.FAIL.value else "failed",
        "task_state": job.task_state.value,
        "verification_status": verification_status,
        "business_trustworthy": verification_status == VerificationStatus.PASS.value,
        "business_result_generated": True,
        "response_language": response_language,
        "report_content_language": report_content_language,
        "job_id": job.job_id,
        "job_type": REPORT_GENERATION_JOB_TYPE,
        "artifact_id": artifact_ids[0],
        "artifact_ids": artifact_ids,
        "detail_url": _report_detail_url(artifact_ids[0]),
        "detail_urls": [_report_detail_url(artifact_id) for artifact_id in artifact_ids],
        "period_from": request.period_from,
        "period_to": request.period_to,
        "report_type": request.report_type,
        "report_family": request.report_family,
        "strict_mode": request.strict_mode,
        "template_used": _join_unique(row["template_used"] for row in artifact_rows),
        "source_mode": _join_unique(row["source_mode"] for row in artifact_rows),
        "reports": [
            _artifact_summary(
                row,
                export_counts.get(str(row["id"]), 0),
                language=response_language,
            )
            for row in artifact_rows
        ],
        "warnings": warnings,
        "errors": errors,
        "disclaimer": _first_nonempty(row["disclaimer_text"] for row in artifact_rows),
    }
    if report_content_copy is not None:
        payload["report_content_copy"] = dict(report_content_copy)
    if language_resolution_source is not None:
        payload["language_resolution_source"] = language_resolution_source
    if language_provider_error_code is not None:
        payload["language_provider_error_code"] = language_provider_error_code
    return payload


def _completed_summary(payload: Mapping[str, object], *, language: str) -> str:
    reports = [item for item in payload.get("reports", []) if isinstance(item, Mapping)]
    report_names = _join_report_names(reports, language=language)
    status = str(payload.get("verification_status") or VerificationStatus.PENDING.value)
    first_artifact_id = str(payload.get("artifact_id") or "")
    if language == "en":
        lines = [
            (
                f"Generated {report_names or 'financial reports'} for "
                f"{payload.get('period_from')} to {payload.get('period_to')}. "
                f"Verification status: {status}."
            ),
            f"Formal artifact_id: {first_artifact_id}.",
        ]
    else:
        lines = [
            (
                f"已生成 {payload.get('period_from')} 至 {payload.get('period_to')} 的"
                f"{report_names or '财务报表'}，校验状态：{status}。"
            ),
            f"正式 artifact_id：{first_artifact_id}。",
        ]
    lines.extend(_report_detail_link_lines(reports, language=language))
    for item in reports:
        metric_text = _report_metric_text(item, language=language)
        if metric_text:
            delimiter = ": " if language == "en" else "："
            lines.append(f"- {item.get('label')}{delimiter}{metric_text}")
    warnings = payload.get("warnings")
    if isinstance(warnings, list) and warnings:
        lines.append(_warning_summary_text(len(warnings), language=language))
    disclaimer = payload.get("disclaimer")
    if isinstance(disclaimer, str) and disclaimer.strip():
        lines.append(_disclaimer_summary_text(language))
    return "\n".join(lines)


def _artifact_summary(row: RowMapping, export_count: int, *, language: str) -> dict[str, object]:
    report_type = str(row["report_type"])
    snapshot = _mapping(row["snapshot_json"])
    reports = _mapping(snapshot.get("reports"))
    report_payload = _mapping(reports.get(report_type))
    summary: dict[str, object] = {
        "artifact_id": str(row["id"]),
        "detail_url": _report_detail_url(str(row["id"])),
        "report_type": report_type,
        "label": _REPORT_TYPE_LABELS[language].get(report_type, report_type),
        "template_used": str(row["template_used"]),
        "version_no": int(row["version_no"]),
        "verification_status": str(row["verification_status"]),
        "export_count": export_count,
    }
    for key in (
        "revenue_minor",
        "expense_minor",
        "net_income_minor",
        "assets_minor",
        "liabilities_minor",
        "equity_minor",
        "net_cash_minor",
        "closing_cash_minor",
    ):
        if key in report_payload:
            summary[key] = int(report_payload[key] or 0)
    return summary


def _report_detail_url(artifact_id: str) -> str:
    """生成前端报表详情页路由。

    等效于前端从正式 report_artifacts.id 拼出 /app/artifacts/reports/:id。
    这里不读取聊天上下文，也不重算报表，只把正式 artifact 身份转换成可点击路由。
    """

    return f"{_REPORT_DETAIL_ROUTE_PREFIX}/{artifact_id}"


def _report_detail_link_lines(
    reports: Sequence[Mapping[str, object]],
    *,
    language: str,
) -> list[str]:
    """把正式报表 artifact 转成聊天窗口可渲染的 Markdown 链接行。"""

    links: list[tuple[str, str]] = []
    for item in reports:
        detail_url = str(item.get("detail_url") or "")
        if not detail_url:
            continue
        label = str(item.get("label") or "报表")
        links.append((label, detail_url))
    if not links:
        return []
    if len(links) == 1:
        label, detail_url = links[0]
        if language == "en":
            return [f"Report detail page: [View {label} details]({detail_url})."]
        return [f"报表详情页：[查看{label}详情]({detail_url})。"]
    if language == "en":
        return [
            "Report detail pages:",
            *[f"- [{label} details]({detail_url})" for label, detail_url in links],
        ]
    return [
        "报表详情页：",
        *[f"- [{label}详情]({detail_url})" for label, detail_url in links],
    ]


def _report_metric_text(item: Mapping[str, object], *, language: str) -> str:
    report_type = str(item.get("report_type") or "")
    if report_type == "pnl":
        if language == "en":
            return (
                f"revenue {_format_money(item.get('revenue_minor'))}, "
                f"expenses {_format_money(item.get('expense_minor'))}, "
                f"net profit {_format_money(item.get('net_income_minor'))}"
            )
        return (
            f"收入 {_format_money(item.get('revenue_minor'))}，"
            f"费用 {_format_money(item.get('expense_minor'))}，"
            f"净利润 {_format_money(item.get('net_income_minor'))}"
        )
    if report_type == "bilan":
        if language == "en":
            return (
                f"assets {_format_money(item.get('assets_minor'))}, "
                f"liabilities {_format_money(item.get('liabilities_minor'))}, "
                f"equity {_format_money(item.get('equity_minor'))}"
            )
        return (
            f"资产 {_format_money(item.get('assets_minor'))}，"
            f"负债 {_format_money(item.get('liabilities_minor'))}，"
            f"权益 {_format_money(item.get('equity_minor'))}"
        )
    if report_type == "cash_flow":
        if language == "en":
            return (
                f"net cash movement {_format_money(item.get('net_cash_minor'))}, "
                f"closing cash {_format_money(item.get('closing_cash_minor'))}"
            )
        return (
            f"现金净变动 {_format_money(item.get('net_cash_minor'))}，"
            f"期末现金 {_format_money(item.get('closing_cash_minor'))}"
        )
    return ""


def _load_artifacts_for_job(job: ReportGenerationTaskJobRecord) -> list[RowMapping]:
    request = report_generation_request_from_job(job)
    requested_types = (
        ("pnl", "bilan", "cash_flow") if request.report_type == "all" else (request.report_type,)
    )
    with get_engine().begin() as connection:
        rows = (
            connection.execute(
                select(report_artifacts)
                .where(
                    report_artifacts.c.company_id == job.company_id,
                    report_artifacts.c.period_from == str(request.period_from),
                    report_artifacts.c.period_to == str(request.period_to),
                    report_artifacts.c.report_type.in_(requested_types),
                )
                .order_by(
                    report_artifacts.c.generated_at.desc(),
                    report_artifacts.c.version_no.desc(),
                    report_artifacts.c.report_type.asc(),
                )
            )
            .mappings()
            .all()
        )
    latest_by_type: dict[str, RowMapping] = {}
    for row in rows:
        report_type = str(row["report_type"])
        if report_type not in latest_by_type:
            latest_by_type[report_type] = row
    return [latest_by_type[item] for item in requested_types if item in latest_by_type]


def _load_export_rows(company_id: str, artifact_ids: Sequence[str]) -> list[RowMapping]:
    if not artifact_ids:
        return []
    with get_engine().begin() as connection:
        return list(
            connection.execute(
                select(export_files).where(
                    export_files.c.company_id == company_id,
                    export_files.c.artifact_id.in_(artifact_ids),
                )
            )
            .mappings()
            .all()
        )


def _compute_artifact_verification_status(
    *,
    job_status: str,
    artifact_rows: Sequence[RowMapping],
) -> str:
    if job_status == VerificationStatus.FAIL.value:
        return VerificationStatus.FAIL.value
    if any(_collect_issues([row], key="errors_json") for row in artifact_rows):
        return VerificationStatus.FAIL.value
    if job_status == VerificationStatus.WARN.value or any(
        _collect_issues([row], key="warnings_json") for row in artifact_rows
    ):
        return VerificationStatus.WARN.value
    return VerificationStatus.PASS.value


def _job_failure_reason(job: ReportGenerationTaskJobRecord) -> str:
    raw_reason = job.failure_reason or job.timeout_reason or "report_generation_failed"
    reason = raw_reason.split(":", 1)[0]
    return reason.strip() or "report_generation_failed"


def _collect_issues(rows: Sequence[RowMapping], *, key: str) -> list[dict[str, str]]:
    issues: list[dict[str, str]] = []
    for row in rows:
        raw_value = row[key]
        if not isinstance(raw_value, list):
            continue
        for item in raw_value:
            if not isinstance(item, Mapping):
                continue
            issues.append(
                {
                    "code": str(item.get("code") or ""),
                    "message": str(item.get("message") or item.get("msg") or ""),
                    "severity": str(item.get("severity") or ""),
                }
            )
    return issues


def _export_count_by_artifact(rows: Sequence[RowMapping]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in rows:
        artifact_id = str(row["artifact_id"])
        counts[artifact_id] = counts.get(artifact_id, 0) + 1
    return counts


def _preview(payload: dict[str, object], summary_text: str | None) -> ResultPreview:
    return ResultPreview(payload=payload, summary_text=summary_text)


def _mapping(value: object) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return {str(key): item for key, item in value.items()}
    return {}


def _join_unique(values: Iterable[object]) -> str:
    seen: list[str] = []
    for value in values:
        text = str(value)
        if text not in seen:
            seen.append(text)
    return ", ".join(seen)


def _first_nonempty(values: Iterable[object]) -> str | None:
    for value in values:
        if isinstance(value, str) and value.strip():
            return value
    return None


def _format_money(value: object) -> str:
    amount_minor = int(value or 0)
    return f"{amount_minor / 100:,.2f} EUR".replace(",", " ")


def _normalize_summary_language(value: str | None, *, default: str) -> str:
    # 中文注释：聊天摘要模板目前只承接英语/中文两类展示需求；未知值保守回到
    # 调用方默认值，不把浏览器 locale、报表语言或模型自由文本继续扩散成摘要枚举。
    return value if value in {"en", "zh"} else default


def _normalize_report_content_language(value: str | None, *, default: str) -> str:
    if value is None:
        return default
    normalized = value.strip().lower().replace("_", "-")
    if not normalized:
        return default
    if normalized == "other":
        return normalized
    parts = normalized.split("-")
    if len(parts) in {1, 2} and all(part.isalpha() and len(part) == 2 for part in parts):
        return normalized
    return default


def _join_report_names(reports: Sequence[Mapping[str, object]], *, language: str) -> str:
    labels = [str(item.get("label")) for item in reports if item.get("label")]
    return ", ".join(labels) if language == "en" else "、".join(labels)


def _generic_unavailable_message(language: str) -> str:
    if language == "en":
        return "The report task result is temporarily unavailable. Check the report center later."
    return "报表任务结果暂不可用，请稍后在报表中心查看。"


def _access_denied_message(language: str) -> str:
    if language == "en":
        return "This session is not allowed to view that report task result."
    return "当前会话无权查看这个报表任务结果。"


def _in_progress_message(language: str) -> str:
    if language == "en":
        return "Report generation is still processing. You can check the report center later."
    return "报表生成正在处理中，可稍后在报表中心查看。"


def _generic_failure_message(language: str) -> str:
    if language == "en":
        return "Report generation failed. Please try again later."
    return "报表生成失败，请稍后重试。"


def _warning_summary_text(count: int, *, language: str) -> str:
    if language == "en":
        suffix = "" if count == 1 else "s"
        return f"Note: this result has {count} warning{suffix}; review the report detail page."
    return f"提示：本次结果有 {count} 条 warning，请在报表详情页查看。"


def _disclaimer_summary_text(language: str) -> str:
    if language == "en":
        return (
            "Disclaimer: reports generated from bank statements use a cash-basis route "
            "and are not formal accrual annual statements."
        )
    return "免责声明：仅凭流水生成的报表是现金基础口径，不等同正式权责发生制年报。"
