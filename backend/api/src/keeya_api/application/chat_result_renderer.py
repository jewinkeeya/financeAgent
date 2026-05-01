"""主聊天长任务结果 preview 渲染入口。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.engine import RowMapping

from keeya_api.infra.database import get_engine
from keeya_api.infra.prompt_layers import build_result_summary_layer
from keeya_contracts.auth import AuthContext
from migrations.schema import job_check_results, jobs  # type: ignore[import-untyped]

_RESULT_SUMMARY_PAYLOAD_STATUSES = frozenset({"completed", "failed"})
_RESULT_SUMMARY_VERIFICATION_STATUSES = frozenset({"PASS", "WARN", "FAIL"})


@dataclass(frozen=True, slots=True)
class ResultPreview:
    """主聊天可同时消费的结构化 preview 和短文本摘要。"""

    payload: dict[str, object]
    summary_text: str | None

    def append_to_text(self, base_text: str) -> str:
        """用渲染器摘要替换结果态主回复；无摘要时保留原状态说明。"""

        if self.summary_text is None:
            return base_text
        return self.summary_text


def render_chat_result_preview(
    *,
    job_id: str,
    job_type: str,
    auth_context: AuthContext,
    response_language: str | None = None,
    report_content_language: str | None = None,
    report_content_copy: Mapping[str, object] | None = None,
    language_resolution_source: str | None = None,
    language_provider_error_code: str | None = None,
) -> ResultPreview:
    """按任务类型分流生成 preview。

    本入口只做类型分发与不支持类型的安全降级；发票/流水字段读取由
    独立 renderer 承担。这样 orchestrator 只接收已收口的 preview，不能在聊天层
    直接拼装财务字段，也避免未来新增任务类型时修改主流程状态机。
    """

    if job_type == "invoice_ocr":
        from keeya_api.application.chat_result_renderer_invoice import (
            render_invoice_result_preview,
        )

        return _with_result_summary_layer(
            render_invoice_result_preview(job_id=job_id, auth_context=auth_context),
            task_kind="ocr",
        )
    if job_type == "bank_statement_parse":
        from keeya_api.application.chat_result_renderer_bank import (
            render_bank_result_preview,
        )

        return _with_result_summary_layer(
            render_bank_result_preview(job_id=job_id, auth_context=auth_context),
            task_kind="bank_statement",
        )
    if job_type == "report_generation":
        from keeya_api.application.chat_result_renderer_report import (
            render_report_result_preview,
        )

        # 报表 preview 直接读取正式 report_artifacts / checker 结果；
        # 这里不走 OCR/流水的 L6 摘要模板，避免把报表金额塞进上传任务文案模型。
        # 中文注释：报表聊天摘要需要跟随“本轮用户提问语言”，而报表卡片/导出语境
        # 可能被用户显式指定成另一种语言。这里仅把语言判定结果透传给报表 renderer，
        # 不改变任务、artifact 或 checker 的正式业务结果。
        return render_report_result_preview(
            job_id=job_id,
            auth_context=auth_context,
            response_language=response_language,
            report_content_language=report_content_language,
            report_content_copy=report_content_copy,
            language_resolution_source=language_resolution_source,
            language_provider_error_code=language_provider_error_code,
        )

    return ResultPreview(
        payload={
            "status": "unsupported",
            "task_state": None,
            "verification_status": None,
            "business_trustworthy": False,
            "reason_code": "unsupported_job_type",
        },
        summary_text=None,
    )


def render(job_id: str, job_type: str, auth_context: AuthContext) -> ResultPreview:
    """兼容任务卡指定的公开入口名，实际逻辑仍集中在具名主入口。"""

    return render_chat_result_preview(
        job_id=job_id,
        job_type=job_type,
        auth_context=auth_context,
    )


def _with_result_summary_layer(
    preview: ResultPreview,
    *,
    task_kind: str,
) -> ResultPreview:
    """把结构化 preview 的最终用户可见摘要切到 L6 result_summary 模板。

    invoice/bank renderer 仍负责读取 company-scoped 结构化字段，本 helper
    只在 completed/failed 且 checker 已给出 PASS/WARN/FAIL 时替换 summary_text。
    非交付态继续保留 orchestrator 的状态说明，避免 WARN 的待人工动作被误写成结果回放。
    """

    payload_status = str(preview.payload.get("status") or "")
    verification_status = str(preview.payload.get("verification_status") or "")
    if (
        payload_status not in _RESULT_SUMMARY_PAYLOAD_STATUSES
        or verification_status not in _RESULT_SUMMARY_VERIFICATION_STATUSES
    ):
        return preview

    return ResultPreview(
        payload=preview.payload,
        summary_text=build_result_summary_layer(
            task_kind,
            verification_status,
            preview.payload,
        ),
    )


def access_denied_preview() -> ResultPreview:
    """返回不含业务字段的拒绝态，供跨 company 或记录不可见场景共用。"""

    return ResultPreview(
        payload={
            "status": "access_denied",
            "task_state": None,
            "verification_status": None,
            "business_trustworthy": False,
            "reason_code": "preview_unavailable",
        },
        summary_text=None,
    )


def in_progress_preview(*, task_state: str, verification_status: str) -> ResultPreview:
    """未完成任务只暴露控制字段，不泄漏候选业务值。"""

    return ResultPreview(
        payload={
            "status": "in_progress",
            "task_state": task_state,
            "verification_status": verification_status,
            "business_trustworthy": False,
        },
        summary_text=None,
    )


def unavailable_preview(*, task_state: str, verification_status: str) -> ResultPreview:
    """同 company 任务可见但结果记录缺失时的安全降级。"""

    return ResultPreview(
        payload={
            "status": "unavailable",
            "task_state": task_state,
            "verification_status": verification_status,
            "business_trustworthy": False,
            "reason_code": "preview_record_unavailable",
        },
        summary_text=None,
    )


def should_render_failure_preview(*, task_state: str, verification_status: str) -> bool:
    """判断是否只能输出 failure_reasons，避免终态失败泄漏候选业务字段。"""

    return verification_status == "FAIL" or task_state in {"failed", "cancelled", "expired"}


def load_latest_company_check_result(
    *,
    company_id: str,
    job_id: str,
    job_type: str,
) -> RowMapping | None:
    """读取当前 job_version 最新 checker 行，所有读取必须由 company scope 约束。

    `job_check_results` 自身没有 `company_id`，所以这里强制 join `jobs`
    并同时限制 `company_id + job_id + job_type + checked_version`。禁止先按 job_id
    读取 checker 再在 Python 层过滤，否则跨租户场景会在错误路径泄漏验证摘要。
    """

    engine = get_engine()
    with engine.begin() as connection:
        return (
            connection.execute(
                select(job_check_results)
                .select_from(job_check_results.join(jobs, job_check_results.c.job_id == jobs.c.id))
                .where(
                    jobs.c.company_id == company_id,
                    jobs.c.id == job_id,
                    jobs.c.job_type == job_type,
                    job_check_results.c.checked_version == jobs.c.job_version,
                )
                .order_by(
                    job_check_results.c.checked_at.desc(),
                    job_check_results.c.created_at.desc(),
                    job_check_results.c.id.desc(),
                )
                .limit(1)
            )
            .mappings()
            .one_or_none()
        )


def issue_items_from_check_result(
    check_result: RowMapping | None,
    *,
    fallback_code: str,
    fallback_message: str,
) -> list[dict[str, str]]:
    """把 checker reason codes 收口为聊天 preview 可展示的稳定列表。"""

    summary = _nonempty_string(check_result["summary"]) if check_result is not None else None
    details = check_result["details_json"] if check_result is not None else None
    reason_codes = _reason_codes_from_details(details)
    if check_result is not None:
        row_reason_code = _nonempty_string(check_result["reason_code"])
        if row_reason_code is not None and row_reason_code not in reason_codes:
            reason_codes.insert(0, row_reason_code)
    if not reason_codes:
        reason_codes = [fallback_code]

    message = summary or fallback_message
    return [{"code": code, "msg": message or code} for code in reason_codes]


def enum_value(value: object, *, default: str | None = None) -> str:
    raw_value = getattr(value, "value", value)
    if raw_value is None:
        return default or "unknown"
    return str(raw_value)


def mapping_value(value: object) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return {str(key): item for key, item in value.items()}
    return {}


def _reason_codes_from_details(value: object) -> list[str]:
    details = mapping_value(value)
    raw_codes = details.get("reason_codes")
    if isinstance(raw_codes, Sequence) and not isinstance(raw_codes, (str, bytes, bytearray)):
        return [str(code) for code in raw_codes if str(code).strip()]
    return []


def _nonempty_string(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None
