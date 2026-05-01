"""Main Chat 报表生成编排。

本模块只承接“聊天意图 -> 正式 report_generation job -> worker -> preview”的薄编排：
报表数字仍由 reporting engine 的确定性代码计算，聊天层不读取或推导财务事实。
"""

from __future__ import annotations

import logging
import re
from calendar import monthrange
from dataclasses import dataclass
from datetime import date

from keeya_api.application.chat_result_renderer import render_chat_result_preview
from keeya_api.application.main_chat_language import (
    MainChatLanguageResolution,
    resolve_main_chat_language_for_report,
)
from keeya_api.application.prompt_dispatch import (
    PromptSelectionRequest,
    build_main_chat_prompt_selection_evidence,
)
from keeya_api.application.report_generation_task import create_report_generation_submission
from keeya_api.infra.report_task_store import REPORT_GENERATION_JOB_TYPE
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import ReportGenerateRequestContract
from keeya_domain import SourceChannel, VerificationStatus

logger = logging.getLogger(__name__)

REPORT_PERMISSION_ACTIONS = frozenset({"report.generate", "reports.generate"})

_ENGLISH_MONTHS = {
    "january": 1,
    "jan": 1,
    "february": 2,
    "feb": 2,
    "march": 3,
    "mar": 3,
    "april": 4,
    "apr": 4,
    "may": 5,
    "june": 6,
    "jun": 6,
    "july": 7,
    "jul": 7,
    "august": 8,
    "aug": 8,
    "september": 9,
    "sep": 9,
    "sept": 9,
    "october": 10,
    "oct": 10,
    "november": 11,
    "nov": 11,
    "december": 12,
    "dec": 12,
}


@dataclass(frozen=True, slots=True)
class CopilotReportReply:
    """Main Chat 报表分支返回给上层 orchestrator 的标准形状。"""

    text: str
    result: dict[str, object]


@dataclass(frozen=True, slots=True)
class _ReportPeriod:
    """Main Chat 解析出的报表期间。

    这里等价于 Java 里的小型 value object：只承载 period_from / period_to
    和展示 label，不承载报表类型、模板或生成状态，避免把生命周期语义混进日期解析。
    """

    period_from: str
    period_to: str
    label: str


def handle_report_intent(auth_context: AuthContext, user_message: str) -> CopilotReportReply:
    """生成报表并返回聊天可展示结果。

    关键边界：
    1. 先持久化 `report_generation` job，保证任务和审计真相源存在；
    2. 再复用正式 worker 推进生成、导出和 checker，不在聊天层直接调用计算内核；
    3. 最后只消费 report preview，向前端返回 artifact 引用与可信度状态。
    """

    prompt_selection = _main_chat_prompt_selection(
        auth_context,
        module_hint="reports",
        intent="report",
        tool_request="generate_report",
    )
    # 中文注释：外层聊天回复语言和报表内容语言要分开。用户中文说“英文版报表”时，
    # 说明文字仍用中文；结构化 result 里的 report_content_language 再交给前端卡片
    # 和导出承接。常规中英文由确定性规则处理，规则不确定时才走 Main Agent 大模型
    # 兜底，且模型只产出语言路由和可选 UI copy，不参与报表金额或可信状态计算。
    language_resolution = resolve_main_chat_language_for_report(user_message)
    response_language = language_resolution.response_language
    report_content_language = language_resolution.report_content_language
    if set(auth_context.allowed_actions).isdisjoint(REPORT_PERMISSION_ACTIONS):
        return CopilotReportReply(
            text=_permission_denied_text(response_language),
            result=_base_result(
                auth_context,
                status="blocked",
                reply_kind="permission_denied",
                reason_code="report_generate_not_allowed",
                **_language_result_fields(language_resolution),
                prompt_selection=prompt_selection,
            ),
        )

    period = _extract_report_period(user_message)
    if period is None:
        return CopilotReportReply(
            text=_period_required_text(response_language),
            result=_base_result(
                auth_context,
                status="needs_input",
                reply_kind="report_period_clarification",
                reason_code="period_required",
                **_language_result_fields(language_resolution),
                prompt_selection=prompt_selection,
            ),
        )

    request = ReportGenerateRequestContract(
        report_type=_extract_report_type(user_message),
        export_format="pdf",
        requested_template=_extract_requested_template(user_message),
        report_family="operating",
        strict_mode=False,
        period_from=period.period_from,
        period_to=period.period_to,
    )
    submission = create_report_generation_submission(
        company_id=auth_context.company_id,
        initiator_id=auth_context.actor_id,
        source_channel=_source_channel_from_auth_context(auth_context),
        request=request,
    )
    _process_report_generation_job_for_chat(submission.job_id)
    preview = render_chat_result_preview(
        job_id=submission.job_id,
        job_type=REPORT_GENERATION_JOB_TYPE,
        auth_context=auth_context,
        response_language=response_language,
        report_content_language=report_content_language,
        report_content_copy=language_resolution.report_content_copy,
        language_resolution_source=language_resolution.source,
        language_provider_error_code=language_resolution.provider_error_code,
    )
    result_status = str(preview.payload.get("status") or "accepted")
    verification_status = str(
        preview.payload.get("verification_status") or VerificationStatus.PENDING.value
    )
    return CopilotReportReply(
        text=preview.summary_text
            or _accepted_text(
                job_id=submission.job_id,
                status=result_status,
                language=response_language,
            ),
        result=_base_result(
            auth_context,
            status=result_status,
            reply_kind="report_result",
            job_id=submission.job_id,
            job_type=REPORT_GENERATION_JOB_TYPE,
            task_state=preview.payload.get("task_state") or submission.task_state.value,
            verification_status=verification_status,
            source_version=submission.source_version,
            is_new=submission.is_new,
            business_trustworthy=bool(preview.payload.get("business_trustworthy")),
            **_language_result_fields(language_resolution),
            preview=preview.payload,
            prompt_selection=prompt_selection,
        ),
    )


def _process_report_generation_job_for_chat(job_id: str) -> None:
    """用正式 worker 推进当前 job；已终态复用时不做额外处理。"""

    try:
        from keeya_worker.runtime.report_generation import process_queued_report_generation_job

        process_queued_report_generation_job(job_id)
    except Exception:
        # worker 会在可恢复失败路径先把 job 标成 failed；这里吞掉异常是为了让
        # Main Chat 继续通过 preview 返回结构化失败原因，而不是把 SSE 流变成 500。
        logger.exception("main chat report generation worker failed job_id=%s", job_id)


def _extract_report_type(user_message: str) -> str:
    """从自然语言里抽取报表类型，抽不到时按三表一起生成。"""

    lowered = user_message.lower()
    if "现金流" in user_message or "cash flow" in lowered or "cashflow" in lowered:
        return "cash_flow"
    if "资产负债" in user_message or "bilan" in lowered or "balance sheet" in lowered:
        return "bilan"
    if (
        "利润表" in user_message
        or "利润报表" in user_message
        or "利润报告" in user_message
        or "损益表" in user_message
        or "p&l" in lowered
        or "profit report" in lowered
        or "profit statement" in lowered
        or "profit and loss" in lowered
        or "income statement" in lowered
    ):
        return "pnl"
    return "all"


def _extract_requested_template(user_message: str) -> str | None:
    """识别用户显式模板要求；未指定时交给后端 enterprise_type 路由。"""

    lowered = user_message.lower()
    if "标准版" in user_message or "base" in lowered or "système de base" in lowered:
        return "base"
    if (
        "简化版" in user_message
        or "abrege" in lowered
        or "abrégé" in lowered
        or "systeme abrege" in lowered
        or "système abrégé" in lowered
    ):
        return "abrege"
    return None


def _extract_report_period(user_message: str) -> _ReportPeriod | None:
    """按 PRD 12.2 从自然语言抽取月/季/半年/年/自定义期间。

    解析顺序从“最具体”到“最宽泛”：显式日期范围优先，其次季度、半年、月份，
    最后才是年度。这样 `2026-04` 不会被误判成 2026 全年。
    """

    explicit_range = _extract_explicit_date_range(user_message)
    if explicit_range is not None:
        return explicit_range

    quarter_period = _extract_quarter_period(user_message)
    if quarter_period is not None:
        return quarter_period

    half_year_period = _extract_half_year_period(user_message)
    if half_year_period is not None:
        return half_year_period

    iso_match = re.search(r"(?P<year>20\d{2})[-/.年](?P<month>0?[1-9]|1[0-2])", user_message)
    if iso_match is not None:
        return _month_period_from_numbers(
            year=int(iso_match.group("year")),
            month=int(iso_match.group("month")),
        )

    lowered = user_message.lower()
    for month_name, month in _ENGLISH_MONTHS.items():
        month_match = re.search(rf"\b{re.escape(month_name)}\b\s+(?P<year>20\d{{2}})", lowered)
        if month_match is not None:
            return _month_period_from_numbers(
                year=int(month_match.group("year")),
                month=month,
            )

    return _extract_year_period(user_message)


def _extract_explicit_date_range(user_message: str) -> _ReportPeriod | None:
    range_match = re.search(
        r"(?P<start>20\d{2}(?:[-/.]\d{1,2}[-/.]\d{1,2}|年\d{1,2}月\d{1,2}日?))"
        r"\s*(?:至|到|~|--?|—|to|through)\s*"
        r"(?P<end>20\d{2}(?:[-/.]\d{1,2}[-/.]\d{1,2}|年\d{1,2}月\d{1,2}日?))",
        user_message,
        flags=re.IGNORECASE,
    )
    if range_match is None:
        return None

    period_start = _parse_date_token(range_match.group("start"))
    period_end = _parse_date_token(range_match.group("end"))
    if period_start is None or period_end is None or period_start > period_end:
        return None
    return _ReportPeriod(
        period_from=period_start.isoformat(),
        period_to=period_end.isoformat(),
        label=f"{period_start.isoformat()}_{period_end.isoformat()}",
    )


def _extract_quarter_period(user_message: str) -> _ReportPeriod | None:
    lowered = user_message.lower()
    quarter_patterns = (
        r"(?P<year>20\d{2})\s*(?:[-年]\s*)?q(?P<quarter>[1-4])",
        r"\bq(?P<quarter>[1-4])\s*(?P<year>20\d{2})\b",
        r"(?P<year>20\d{2})\s*年?\s*(?P<quarter>[一二三四1234])\s*季度",
    )
    for pattern in quarter_patterns:
        match = re.search(pattern, lowered)
        if match is not None:
            return _quarter_period_from_numbers(
                year=int(match.group("year")),
                quarter=_parse_ordinal_number(match.group("quarter")),
            )
    return None


def _extract_half_year_period(user_message: str) -> _ReportPeriod | None:
    lowered = user_message.lower()
    half_patterns = (
        r"(?P<year>20\d{2})\s*(?:[-年]\s*)?h(?P<half>[12])",
        r"\bh(?P<half>[12])\s*(?P<year>20\d{2})\b",
    )
    for pattern in half_patterns:
        match = re.search(pattern, lowered)
        if match is not None:
            return _half_year_period_from_numbers(
                year=int(match.group("year")),
                half=int(match.group("half")),
            )

    chinese_match = re.search(r"(?P<year>20\d{2})\s*年?\s*(?P<half>上半年|下半年)", user_message)
    if chinese_match is None:
        return None
    return _half_year_period_from_numbers(
        year=int(chinese_match.group("year")),
        half=1 if chinese_match.group("half") == "上半年" else 2,
    )


def _extract_year_period(user_message: str) -> _ReportPeriod | None:
    lowered = user_message.lower()
    explicit_year_match = re.search(
        r"(?:fy|financial year|year)\s*(?P<year>20\d{2})|(?P<year_cn>20\d{2})\s*(?:全年|年度|年报)",
        lowered,
    )
    if explicit_year_match is not None:
        raw_year = explicit_year_match.group("year") or explicit_year_match.group("year_cn")
        return _year_period_from_number(int(raw_year))

    # AI 编辑注释：只有已经命中“生成报表”意图后，才允许把单独年份解释为年度报表期间；
    # 该函数不会被普通分析/查询意图调用，避免把聊天里的任意年份都扩展成报表请求。
    standalone_year_match = re.search(r"\b(?P<year>20\d{2})\b", lowered)
    if standalone_year_match is None:
        return None
    return _year_period_from_number(int(standalone_year_match.group("year")))


def _parse_date_token(value: str) -> date | None:
    normalized = value.strip()
    chinese_match = re.fullmatch(
        r"(?P<year>20\d{2})年(?P<month>\d{1,2})月(?P<day>\d{1,2})日?",
        normalized,
    )
    if chinese_match is not None:
        return _safe_date(
            year=int(chinese_match.group("year")),
            month=int(chinese_match.group("month")),
            day=int(chinese_match.group("day")),
        )

    date_match = re.fullmatch(
        r"(?P<year>20\d{2})[-/.](?P<month>\d{1,2})[-/.](?P<day>\d{1,2})",
        normalized,
    )
    if date_match is None:
        return None
    return _safe_date(
        year=int(date_match.group("year")),
        month=int(date_match.group("month")),
        day=int(date_match.group("day")),
    )


def _quarter_period_from_numbers(*, year: int, quarter: int) -> _ReportPeriod:
    start_month = (quarter - 1) * 3 + 1
    end_month = start_month + 2
    period_start = date(year, start_month, 1)
    period_end = date(year, end_month, monthrange(year, end_month)[1])
    return _ReportPeriod(
        period_from=period_start.isoformat(),
        period_to=period_end.isoformat(),
        label=f"{year:04d}-Q{quarter}",
    )


def _half_year_period_from_numbers(*, year: int, half: int) -> _ReportPeriod:
    start_month = 1 if half == 1 else 7
    end_month = 6 if half == 1 else 12
    period_start = date(year, start_month, 1)
    period_end = date(year, end_month, monthrange(year, end_month)[1])
    return _ReportPeriod(
        period_from=period_start.isoformat(),
        period_to=period_end.isoformat(),
        label=f"{year:04d}-H{half}",
    )


def _year_period_from_number(year: int) -> _ReportPeriod:
    return _ReportPeriod(
        period_from=date(year, 1, 1).isoformat(),
        period_to=date(year, 12, 31).isoformat(),
        label=f"{year:04d}",
    )


def _month_period_from_numbers(*, year: int, month: int) -> _ReportPeriod:
    month_start = date(year, month, 1)
    month_end = date(year, month, monthrange(year, month)[1])
    label = f"{year:04d}-{month:02d}"
    return _ReportPeriod(
        period_from=month_start.isoformat(),
        period_to=month_end.isoformat(),
        label=label,
    )


def _parse_ordinal_number(value: str) -> int:
    if value in {"一", "1"}:
        return 1
    if value in {"二", "2"}:
        return 2
    if value in {"三", "3"}:
        return 3
    if value in {"四", "4"}:
        return 4
    raise ValueError("unsupported_report_period_ordinal")


def _safe_date(*, year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _source_channel_from_auth_context(auth_context: AuthContext) -> SourceChannel:
    try:
        return SourceChannel(auth_context.channel.value)
    except ValueError as exc:
        raise ValueError("copilot_unsupported_source_channel") from exc


def _main_chat_prompt_selection(
    auth_context: AuthContext,
    *,
    module_hint: str,
    intent: str | None,
    tool_request: str | None,
) -> dict[str, object]:
    return build_main_chat_prompt_selection_evidence(
        auth_context=auth_context,
        request=PromptSelectionRequest(
            module_hint=module_hint,
            intent=intent,
            tool_request=tool_request,
            prompt_id=None,
        ),
    )


def _base_result(
    auth_context: AuthContext,
    *,
    status: str,
    reply_kind: str,
    business_trustworthy: bool = False,
    **extra: object,
) -> dict[str, object]:
    result: dict[str, object] = {
        "status": status,
        "reply_kind": reply_kind,
        "business_trustworthy": business_trustworthy,
        "company_id": auth_context.company_id,
        "role": auth_context.role.value,
    }
    result.update(extra)
    return result


def _language_result_fields(
    language_resolution: MainChatLanguageResolution,
) -> dict[str, object]:
    """把语言解析结果收口成可序列化字段。

    这相当于 Java service 层把 value object 映射成 response DTO：上层可以知道本次
    是确定性规则、模型兜底还是安全 fallback，但不会拿到任何模型生成的财务事实。
    """

    fields: dict[str, object] = {
        "response_language": language_resolution.response_language,
        "report_content_language": language_resolution.report_content_language,
        "language_resolution_source": language_resolution.source,
    }
    if language_resolution.provider_error_code is not None:
        fields["language_provider_error_code"] = language_resolution.provider_error_code
    if language_resolution.provider_response_id is not None:
        fields["language_provider_response_id"] = language_resolution.provider_response_id
    if language_resolution.report_content_copy is not None:
        fields["report_content_copy"] = dict(language_resolution.report_content_copy)
    return fields


def _permission_denied_text(language: str) -> str:
    if language == "en":
        return (
            "This session does not have permission to generate reports. "
            "Use a finance account with report.generate permission."
        )
    return "当前会话没有生成报表权限，请使用具备 report.generate 权限的财务账号。"


def _period_required_text(language: str) -> str:
    if language == "en":
        return (
            "Please tell me which reporting period or month to generate, "
            "for example 2026-04, 2026 Q1, or 2026-01-01 to 2026-03-31."
        )
    return "请告诉我要生成哪个期间/月份的报表，例如 2026-04、2026 Q1 或 2026-01-01 至 2026-03-31。"


def _accepted_text(*, job_id: str, status: str, language: str) -> str:
    if language == "en":
        return f"Report generation was accepted (job_id={job_id}). Current status: {status}."
    return f"报表任务已受理（job_id={job_id}），当前状态：{status}。"
