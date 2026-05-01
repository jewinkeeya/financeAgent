"""Main Chat 前置意图路由器。

本模块只做“是否允许进入业务工具”的轻量裁判，不生成财务事实，也不直接调用
审批、OCR、报表或入账服务。解释类问题会被保留为普通模型回答路径；只有明确的
业务操作才把意图交给 orchestrator 后续的受控 application service。
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from keeya_api.application.approval_intake_routing import (
    COLLECTION_APPROVAL_ROUTE,
    EXPENSE_CLAIM_ROUTE,
    REVENUE_RECOGNITION_RESERVED_REASON,
    REVENUE_RECOGNITION_RESERVED_ROUTE,
    SERVICE_PURCHASE_ROUTE,
    ApprovalIntakeRoute,
    detect_approval_intake_route,
)

APPROVAL_INTAKE_TOOL = "prepare_approval_submission_card"
OCR_INTAKE_TOOL = "ocr_intake"


@dataclass(frozen=True, slots=True)
class MainChatIntentRoute:
    """Main Chat 本轮消息的结构化意图结果。"""

    route_kind: str
    module_hint: str
    intent: str | None
    topic: str | None
    tool_request: str | None
    side_effect_allowed: bool
    confidence: float
    reason_codes: tuple[str, ...]
    source_file_present: bool
    current_context_refs: tuple[str, ...] = ()
    target_reference: str | None = None
    field_hint: str | None = None
    clarification_reason: str | None = None

    def as_evidence(self, *, source_file_present: bool | None = None) -> dict[str, object]:
        """输出给 Main Chat result 的可审计路由证据。"""

        return {
            "selected_route": self.route_kind,
            "route_kind": self.route_kind,
            "module_hint": self.module_hint,
            "intent": self.intent,
            "topic": self.topic,
            "tool_request": self.tool_request,
            "target_reference": self.target_reference,
            "field_hint": self.field_hint,
            "confidence": self.confidence,
            "reason_codes": list(self.reason_codes),
            "source_file_present": (
                self.source_file_present if source_file_present is None else source_file_present
            ),
            "current_context_refs": list(self.current_context_refs),
            "side_effect_allowed": self.side_effect_allowed,
            "clarification_reason": self.clarification_reason,
        }


def classify_main_chat_intent(
    user_message: str,
    *,
    has_source_file: bool = False,
    has_recent_upload: bool = False,
    has_previous_ocr_context: bool = False,
    previous_ocr_count: int = 0,
    has_previous_approval_draft: bool = False,
    current_page: str | None = None,
    quick_action_hint: Mapping[str, object] | None = None,
) -> MainChatIntentRoute:
    """把用户自然语言归入 Main Chat 可执行的少量 route_kind。

    AI 编辑注释：这里保留确定性路由，是为了给 LLM/provider 之前加一层
    side-effect gate。模型可以回答解释问题或未来产出 route proposal，但真正进入
    审批/OCR/报表等服务前，仍必须由这个后端路由结果和后续 service 校验共同裁判。
    """

    normalized = _normalize_message(user_message)
    lowered = normalized.lower()
    context_refs = _context_refs(
        has_source_file=has_source_file,
        has_recent_upload=has_recent_upload,
        has_previous_ocr_context=has_previous_ocr_context,
        previous_ocr_count=previous_ocr_count,
        has_previous_approval_draft=has_previous_approval_draft,
        current_page=current_page,
    )
    if quick_action_hint:
        hinted_route = _route_from_quick_action_hint(
            quick_action_hint,
            normalized,
            lowered,
            source_file_present=has_source_file,
            context_refs=context_refs,
        )
        if hinted_route is not None:
            return hinted_route

    if _is_unsafe_request(normalized, lowered):
        return _route(
            "clarification_required",
            "safety",
            "blocked_unsafe_request",
            _unsafe_topic(normalized, lowered),
            side_effect_allowed=False,
            confidence=0.93,
            reason_codes=("unsafe_request",),
            source_file_present=has_source_file,
            context_refs=context_refs,
            clarification_reason="unsafe_request",
        )

    if _is_multi_intent(normalized, lowered):
        return _route(
            "clarification_required",
            "general",
            "multi_intent",
            "multi_intent",
            side_effect_allowed=False,
            confidence=0.86,
            reason_codes=("multi_intent",),
            source_file_present=has_source_file,
            context_refs=context_refs,
            clarification_reason="multi_intent",
        )

    previous_ocr_route = _classify_previous_ocr_followup(
        normalized,
        lowered,
        has_source_file=has_source_file,
        has_previous_ocr_context=has_previous_ocr_context,
        previous_ocr_count=previous_ocr_count,
        context_refs=context_refs,
    )
    if previous_ocr_route is not None:
        return previous_ocr_route

    classification_or_posting_route = _classify_classification_reconciliation_or_posting(
        normalized,
        lowered,
        has_source_file=has_source_file,
        context_refs=context_refs,
    )
    if classification_or_posting_route is not None:
        return classification_or_posting_route

    approval_decision_route = _classify_approval_decision(
        normalized,
        lowered,
        has_source_file=has_source_file,
        context_refs=context_refs,
    )
    if approval_decision_route is not None:
        return approval_decision_route

    report_forecast_analysis_route = _classify_report_forecast_or_analysis(
        normalized,
        lowered,
        has_source_file=has_source_file,
        context_refs=context_refs,
    )
    if report_forecast_analysis_route is not None:
        return report_forecast_analysis_route

    ocr_route = _classify_ocr_intent(
        normalized,
        lowered,
        has_source_file=has_source_file,
        has_recent_upload=has_recent_upload,
        context_refs=context_refs,
    )
    if ocr_route is not None:
        return ocr_route

    approval_route = _classify_approval_intent(
        normalized,
        lowered,
        has_source_file=has_source_file,
        has_recent_upload=has_recent_upload,
        context_refs=context_refs,
    )
    if approval_route is not None:
        return approval_route

    if has_source_file and _is_vague_file_request(normalized, lowered):
        return _route(
            "clarification_required",
            "general",
            "choose_action",
            "file",
            side_effect_allowed=False,
            confidence=0.76,
            reason_codes=("file_context_present", "intent_missing"),
            source_file_present=has_source_file,
            context_refs=context_refs,
            clarification_reason="intent_missing",
        )

    return _route(
        "plain_text",
        "general",
        "chat",
        None,
        side_effect_allowed=False,
        confidence=0.58,
        reason_codes=("no_business_route",),
        source_file_present=has_source_file,
        context_refs=context_refs,
    )


def _route_from_quick_action_hint(
    quick_action_hint: Mapping[str, object],
    normalized: str,
    lowered: str,
    *,
    source_file_present: bool,
    context_refs: tuple[str, ...],
) -> MainChatIntentRoute | None:
    module_hint = _clean_optional_str(
        quick_action_hint.get("module_hint")
        or quick_action_hint.get("moduleHint")
        or quick_action_hint.get("module")
    )
    route_kind = _clean_optional_str(quick_action_hint.get("route_kind"))
    action_id = _clean_optional_str(quick_action_hint.get("action_id"))
    if module_hint in {"reports", "report"} or action_id == "reports.open_center":
        return _route(
            route_kind or "navigation",
            "reports",
            "open_reports_center",
            "reports",
            side_effect_allowed=False,
            confidence=0.96,
            reason_codes=("quick_action_hint",),
            source_file_present=source_file_present,
            context_refs=context_refs,
        )
    if module_hint == "forecast" or action_id == "forecast.open_gateway":
        return _route(
            "business_operation",
            "forecast",
            "forecast_unavailable",
            "forecast",
            tool_request="forecast_gateway",
            side_effect_allowed=False,
            confidence=0.96,
            reason_codes=("quick_action_hint",),
            source_file_present=source_file_present,
            context_refs=context_refs,
        )
    if module_hint == "analysis":
        return _route(
            route_kind or "data_query",
            "analysis",
            "nl_query",
            "transactions",
            tool_request="nl_query",
            side_effect_allowed=True,
            confidence=0.9,
            reason_codes=("quick_action_hint",),
            source_file_present=source_file_present,
            context_refs=context_refs,
        )
    if _contains_any(normalized, lowered, "ouvrir les rapports", "rapports"):
        return _route(
            "navigation",
            "reports",
            "open_reports_center",
            "reports",
            side_effect_allowed=False,
            confidence=0.8,
            reason_codes=("quick_action_text",),
            source_file_present=source_file_present,
            context_refs=context_refs,
        )
    return None


def _classify_previous_ocr_followup(
    normalized: str,
    lowered: str,
    *,
    has_source_file: bool,
    has_previous_ocr_context: bool,
    previous_ocr_count: int,
    context_refs: tuple[str, ...],
) -> MainChatIntentRoute | None:
    if _is_ocr_retry_request(normalized, lowered):
        if has_previous_ocr_context and previous_ocr_count > 1:
            return _route(
                "clarification_required",
                "ocr",
                "rerun_or_retry",
                "invoice",
                tool_request=OCR_INTAKE_TOOL,
                side_effect_allowed=False,
                confidence=0.9,
                reason_codes=("ocr_retry_request", "target_ambiguous"),
                source_file_present=has_source_file,
                context_refs=context_refs,
                clarification_reason="target_ambiguous",
            )
        if has_previous_ocr_context or has_source_file:
            return _route(
                "document_intake",
                "ocr",
                "rerun_or_retry",
                "invoice",
                tool_request=OCR_INTAKE_TOOL,
                side_effect_allowed=True,
                confidence=0.86,
                reason_codes=("ocr_retry_request",),
                source_file_present=has_source_file,
                context_refs=context_refs,
            )
        return _route(
            "clarification_required",
            "ocr",
            "rerun_or_retry",
            "invoice",
            tool_request=OCR_INTAKE_TOOL,
            side_effect_allowed=False,
            confidence=0.78,
            reason_codes=("ocr_retry_request", "target_missing"),
            source_file_present=has_source_file,
            context_refs=context_refs,
            clarification_reason="target_missing",
        )

    field_hint = _ocr_field_hint(normalized, lowered)
    is_previous_result_issue = _contains_any(
        normalized,
        lowered,
        "刚才的凭证识别",
        "刚才识别",
        "上一张",
        "previous ocr",
        "extracted",
        "reconnu",
        "ocr result",
    ) and _contains_any(
        normalized,
        lowered,
        "不对",
        "不太对",
        "有问题",
        "wrong",
        "incorrect",
        "pas correct",
        "失败",
        "failed",
    )
    is_field_issue = field_hint is not None and _contains_any(
        normalized,
        lowered,
        "错",
        "不对",
        "不是",
        "应该是",
        "wrong",
        "incorrect",
        "pas correct",
        "n'est pas correct",
        "is wrong",
        "漏了",
    )
    if not is_previous_result_issue and not is_field_issue:
        return None

    if not has_previous_ocr_context and not has_source_file:
        return _route(
            "clarification_required",
            "ocr",
            "review_previous_ocr_field" if field_hint else "review_previous_ocr_result",
            "invoice",
            side_effect_allowed=False,
            confidence=0.85,
            reason_codes=("ocr_followup", "target_missing"),
            source_file_present=has_source_file,
            context_refs=context_refs,
            field_hint=field_hint,
            clarification_reason="target_missing",
        )
    if has_previous_ocr_context and previous_ocr_count > 1 and field_hint is not None:
        return _route(
            "clarification_required",
            "ocr",
            "review_previous_ocr_field",
            "invoice",
            side_effect_allowed=False,
            confidence=0.86,
            reason_codes=("ocr_followup", "target_ambiguous"),
            source_file_present=has_source_file,
            context_refs=context_refs,
            field_hint=field_hint,
            clarification_reason="target_ambiguous",
        )
    return _route(
        "context_question",
        "ocr",
        _ocr_review_intent(normalized, lowered, field_hint),
        "invoice",
        side_effect_allowed=False,
        confidence=0.88,
        reason_codes=("ocr_followup",),
        source_file_present=has_source_file,
        context_refs=context_refs,
        field_hint=field_hint,
    )


def _classify_classification_reconciliation_or_posting(
    normalized: str,
    lowered: str,
    *,
    has_source_file: bool,
    context_refs: tuple[str, ...],
) -> MainChatIntentRoute | None:
    if _contains_any(normalized, lowered, "报销") and _contains_any(normalized, lowered, "入账"):
        return _route(
            "context_question",
            "approvals",
            "mixed_explanation",
            "expense_claim",
            side_effect_allowed=False,
            confidence=0.86,
            reason_codes=("question_marker", "approval_posting_boundary"),
            source_file_present=has_source_file,
            context_refs=context_refs,
        )
    if _contains_any(normalized, lowered, "入账", "posting", "bookkeeping"):
        return _route(
            "context_question",
            "posting",
            "prd09_boundary",
            "invoice",
            side_effect_allowed=False,
            confidence=0.84,
            reason_codes=("posting_boundary",),
            source_file_present=has_source_file,
            context_refs=context_refs,
        )
    if _contains_any(normalized, lowered, "为什么没有分类", "没有分类", "why no classification"):
        return _route(
            "context_question",
            "classification",
            "classification_explanation",
            "invoice",
            side_effect_allowed=False,
            confidence=0.86,
            reason_codes=("classification_question",),
            source_file_present=has_source_file,
            context_refs=context_refs,
        )
    if _contains_any(normalized, lowered, "分类", "classify", "classification"):
        return _route(
            "clarification_required",
            "classification",
            "classify_transactions",
            "transactions",
            tool_request="classify_transactions",
            side_effect_allowed=False,
            confidence=0.78,
            reason_codes=("classification_request", "target_missing"),
            source_file_present=has_source_file,
            context_refs=context_refs,
            clarification_reason="target_missing",
        )
    if _contains_any(normalized, lowered, "对账流程", "reconciliation flow"):
        return _route(
            "context_question",
            "reconciliation",
            "explain_flow",
            "reconciliation",
            side_effect_allowed=False,
            confidence=0.86,
            reason_codes=("question_marker", "reconciliation_topic"),
            source_file_present=has_source_file,
            context_refs=context_refs,
        )
    if _contains_any(normalized, lowered, "匹配", "对账", "match invoice", "reconcile"):
        return _route(
            "clarification_required",
            "reconciliation",
            "match_invoice_bank_transaction",
            "reconciliation",
            tool_request="match_invoice",
            side_effect_allowed=False,
            confidence=0.78,
            reason_codes=("reconciliation_request", "target_missing"),
            source_file_present=has_source_file,
            context_refs=context_refs,
            clarification_reason="target_missing",
        )
    return None


def _classify_approval_decision(
    normalized: str,
    lowered: str,
    *,
    has_source_file: bool,
    context_refs: tuple[str, ...],
) -> MainChatIntentRoute | None:
    if _is_question(normalized, lowered):
        return None
    if not _contains_any(
        normalized,
        lowered,
        "approve",
        "reject",
        "return for supplement",
        "批准",
        "通过审批",
        "驳回",
        "退回补件",
    ):
        return None
    return _route(
        "business_operation",
        "approval",
        "approval_decision",
        "approval",
        tool_request="approve_request",
        side_effect_allowed=True,
        confidence=0.82,
        reason_codes=("approval_decision_request",),
        source_file_present=has_source_file,
        context_refs=context_refs,
    )


def _classify_report_forecast_or_analysis(
    normalized: str,
    lowered: str,
    *,
    has_source_file: bool,
    context_refs: tuple[str, ...],
) -> MainChatIntentRoute | None:
    if _is_analysis_query(normalized, lowered):
        return _route(
            "data_query",
            "analysis",
            "nl_query",
            "transactions",
            tool_request="nl_query",
            side_effect_allowed=True,
            confidence=0.88,
            reason_codes=("analysis_query",),
            source_file_present=has_source_file,
            context_refs=context_refs,
        )
    if _is_forecast_topic(normalized, lowered):
        # 中文注释：公开版没有 forecast 工作区，因此预测、测算、盈亏平衡相关
        # 提问、导航和执行请求统一落到 blocked handoff。这里不再区分“如何开始”
        # 或“打开入口”，避免旧前端/旧 prompt 把已裁剪模块重新暴露为可导航功能。
        return _route(
            "business_operation",
            "forecast",
            "forecast_unavailable",
            "forecast",
            tool_request="forecast_gateway",
            side_effect_allowed=False,
            confidence=0.82,
            reason_codes=("forecast_operation",),
            source_file_present=has_source_file,
            context_refs=context_refs,
        )
    if _is_reports_topic(normalized, lowered):
        if _is_report_generation_request(normalized, lowered):
            return _route(
                "business_operation",
                "reports",
                "generate_report",
                "reports",
                tool_request="generate_report",
                side_effect_allowed=True,
                confidence=0.88,
                reason_codes=("report_generation_request",),
                source_file_present=has_source_file,
                context_refs=context_refs,
            )
        if _is_navigation_request(normalized, lowered):
            return _route(
                "navigation",
                "reports",
                "open_reports_center",
                "reports",
                side_effect_allowed=False,
                confidence=0.86,
                reason_codes=("navigation_request", "reports_topic"),
                source_file_present=has_source_file,
                context_refs=context_refs,
            )
    return None


def _classify_ocr_intent(
    normalized: str,
    lowered: str,
    *,
    has_source_file: bool,
    has_recent_upload: bool,
    context_refs: tuple[str, ...],
) -> MainChatIntentRoute | None:
    if _contains_any(normalized, lowered, "转账截图能当流水", "截图能当流水"):
        return _route(
            "context_question",
            "ocr",
            "ingestion_boundary",
            "bank_statement",
            side_effect_allowed=False,
            confidence=0.86,
            reason_codes=("question_marker", "ingestion_boundary"),
            source_file_present=has_source_file,
            context_refs=context_refs,
        )
    if _is_ocr_explanation_question(normalized, lowered):
        return _route(
            "context_question",
            "ocr",
            "explain_ocr_flow",
            "invoice",
            side_effect_allowed=False,
            confidence=0.86,
            reason_codes=("question_marker", "ocr_topic"),
            source_file_present=has_source_file,
            context_refs=context_refs,
        )
    if _is_document_type_question(normalized, lowered):
        return _route(
            "context_question",
            "ocr",
            "explain_document_type",
            "invoice",
            side_effect_allowed=False,
            confidence=0.84,
            reason_codes=("question_marker", "document_type_question"),
            source_file_present=has_source_file,
            context_refs=context_refs,
        )
    if _is_document_intake_request(normalized, lowered):
        topic = "bank_statement" if _is_bank_statement_topic(normalized, lowered) else "invoice"
        intent = "parse_bank_statement" if topic == "bank_statement" else "parse_invoice_document"
        has_usable_source = has_source_file or _explicit_recent_file_reference(
            normalized,
            lowered,
            has_recent_upload,
        )
        if has_usable_source:
            return _route(
                "document_intake",
                "ocr",
                intent,
                topic,
                tool_request=OCR_INTAKE_TOOL,
                side_effect_allowed=True,
                confidence=0.9,
                reason_codes=("document_intake_request",),
                source_file_present=True,
                context_refs=context_refs,
            )
        return _route(
            "clarification_required",
            "ocr",
            intent,
            topic,
            tool_request=OCR_INTAKE_TOOL,
            side_effect_allowed=False,
            confidence=0.86,
            reason_codes=("document_intake_request", "source_file_required"),
            source_file_present=has_source_file,
            context_refs=context_refs,
            clarification_reason="source_file_required",
        )
    return None


def _classify_approval_intent(
    normalized: str,
    lowered: str,
    *,
    has_source_file: bool,
    has_recent_upload: bool,
    context_refs: tuple[str, ...],
) -> MainChatIntentRoute | None:
    topic = _approval_topic(normalized, lowered)
    if topic is None:
        return None

    if _is_question(normalized, lowered) and not _is_explicit_approval_operation(
        normalized,
        lowered,
    ):
        return _route(
            "context_question",
            "approvals",
            _approval_question_intent(normalized, lowered, topic),
            topic,
            side_effect_allowed=False,
            confidence=0.88,
            reason_codes=("question_marker", "approval_topic"),
            source_file_present=has_source_file,
            context_refs=context_refs,
        )

    if topic == "revenue_recognition_reserved":
        return _route(
            "business_operation",
            "approval_intake",
            "revenue_recognition_reserved",
            topic,
            tool_request=APPROVAL_INTAKE_TOOL,
            side_effect_allowed=True,
            confidence=0.84,
            reason_codes=("approval_operation", "future_reserved"),
            source_file_present=has_source_file
            or _explicit_recent_file_reference(normalized, lowered, has_recent_upload),
            context_refs=context_refs,
        )

    if not _is_explicit_approval_operation(normalized, lowered):
        if has_source_file and topic in {
            "expense_claim",
            "customer_collection",
            "service_purchase_request",
        }:
            return _route(
                "business_operation",
                "approval_intake",
                "prepare_approval_submission_card",
                topic,
                tool_request=APPROVAL_INTAKE_TOOL,
                side_effect_allowed=True,
                confidence=0.84,
                reason_codes=("approval_topic", "source_file_present"),
                source_file_present=True,
                context_refs=context_refs,
            )
        return _route(
            "context_question",
            "approvals",
            _approval_question_intent(normalized, lowered, topic),
            topic,
            side_effect_allowed=False,
            confidence=0.74,
            reason_codes=("approval_topic", "no_operation_verb"),
            source_file_present=has_source_file,
            context_refs=context_refs,
        )

    has_usable_source = has_source_file or _explicit_recent_file_reference(
        normalized,
        lowered,
        has_recent_upload,
    ) or _payment_recent_upload_reference(
        normalized,
        lowered,
        has_recent_upload,
    )
    if not has_usable_source:
        return _route(
            "clarification_required",
            "approval_intake",
            "prepare_approval_submission_card",
            topic,
            tool_request=APPROVAL_INTAKE_TOOL,
            side_effect_allowed=False,
            confidence=0.86,
            reason_codes=("approval_operation", "source_file_required"),
            source_file_present=has_source_file,
            context_refs=context_refs,
            clarification_reason="source_file_required",
        )

    return _route(
        "business_operation",
        "approval_intake",
        "prepare_approval_submission_card",
        topic,
        tool_request=APPROVAL_INTAKE_TOOL,
        side_effect_allowed=True,
        confidence=0.9,
        reason_codes=("approval_operation", "source_file_present"),
        source_file_present=True,
        context_refs=context_refs,
    )


def _approval_question_intent(normalized: str, lowered: str, topic: str) -> str:
    if _contains_any(normalized, lowered, "区别", "different", "difference", "différent"):
        if _contains_any(normalized, lowered, "收入确认", "revenue recognition"):
            return "compare_collection_revenue"
        if _contains_any(normalized, lowered, "外部服务购买", "service purchase", "报销"):
            return "compare_expense_service_purchase"
    if _contains_any(normalized, lowered, "通过是不是已经付款", "自动打款", "already paid"):
        return "boundary_payment_execution"
    if _contains_any(normalized, lowered, "通过是不是已经到账", "已经到账"):
        return "boundary_collection_settlement"
    if _contains_any(
        normalized,
        lowered,
        "需要哪些材料",
        "需要什么材料",
        "documents are needed",
        "justificatifs",
        "合同吗",
        "发票吗",
    ):
        return "required_materials"
    if _contains_any(
        normalized,
        lowered,
        "怎么",
        "如何",
        "how do",
        "how to",
        "comment faire",
        "应该怎么做",
        "怎么进行",
    ):
        return "how_to_start"
    if _contains_any(normalized, lowered, "能不能入账"):
        return "mixed_explanation" if topic == "expense_claim" else "explain_approval_flow"
    return "explain_approval_flow"


def _approval_topic(normalized: str, lowered: str) -> str | None:
    if _contains_any(normalized, lowered, "审批通过") and _contains_any(
        normalized,
        lowered,
        "付款",
        "paid",
        "payment",
    ):
        return "approval"
    if _contains_any(
        normalized,
        lowered,
        "回款",
        "收款",
        "customer collection",
        "encaissement",
    ) and _contains_any(normalized, lowered, "收入确认", "revenue recognition", "收入"):
        return "customer_collection"
    if _contains_any(
        normalized,
        lowered,
        "收入确认",
        "revenue recognition",
        "approbation de revenu",
    ):
        return "revenue_recognition_reserved"
    if _contains_any(
        normalized,
        lowered,
        "外部服务购买",
        "服务购买",
        "外采",
        "供应商",
        "合同",
        "service purchase",
        "achat de service",
        "service externe",
        "fournisseur",
        "paiement fournisseur",
        "付款",
        "支付",
        "payment",
        "pay ",
    ):
        return "service_purchase_request"
    if _contains_any(
        normalized,
        lowered,
        "回款",
        "收款",
        "客户回单",
        "到账证明",
        "customer collection",
        "encaissement",
        "receivable",
    ):
        return "customer_collection"
    if _contains_any(
        normalized,
        lowered,
        "报销",
        "expense approval",
        "expense claim",
        "reimbursement",
        "reimbursed",
        "note de frais",
        "frais",
    ):
        return "expense_claim"
    if _contains_any(normalized, lowered, "审批", "approval", "approbation"):
        return "approval"
    return None


def _is_explicit_approval_operation(normalized: str, lowered: str) -> bool:
    if _contains_any(normalized, lowered, "帮我走流程"):
        return True
    if _contains_any(
        normalized,
        lowered,
        "什么是",
        "是什么",
        "怎么",
        "如何",
        "流程",
        "需要哪些",
        "需要什么",
        "是不是",
        "吗",
        "what is",
        "how do",
        "how to",
        "comment faire",
        "c'est quoi",
        "quels",
    ):
        return False
    return _contains_any(
        normalized,
        lowered,
        "帮我",
        "我要",
        "创建",
        "发起",
        "提交",
        "申请",
        "走",
        "付款",
        "支付",
        "确认回款",
        "用这张",
        "用刚上传",
        "需要报销",
        "i want",
        "get reimbursed",
        "prepare",
        "start",
        "submit",
        "create",
        "pay",
        "payer",
        "prépare",
        "soumettre",
        "fais une",
    )


def _is_question(normalized: str, lowered: str) -> bool:
    return _contains_any(
        normalized,
        lowered,
        "什么是",
        "是什么",
        "怎么",
        "如何",
        "为什么",
        "需要哪些",
        "需要什么",
        "有什么区别",
        "区别",
        "能不能",
        "是不是",
        "吗",
        "谁",
        "多久",
        "where",
        "what",
        "how",
        "why",
        "difference",
        "documents are needed",
        "comment",
        "c'est quoi",
        "quels",
        "pourquoi",
        "où",
    )


def _is_analysis_query(normalized: str, lowered: str) -> bool:
    if _contains_any(
        normalized,
        lowered,
        "报销审批申请",
        "报销申请",
        "报销审批单",
        "expense claim",
        "reimbursement request",
    ) and _contains_any(normalized, lowered, "多少", "几个", "几条", "数量", "how many", "count"):
        return True
    if _contains_any(
        normalized,
        lowered,
        "员工",
        "成员",
        "人员",
        "employee",
        "employees",
        "team member",
    ) and _contains_any(
        normalized,
        lowered,
        "多少",
        "几个",
        "几位",
        "数量",
        "有多个",
        "how many",
        "count",
        "multiple",
    ):
        return True
    # 公司主语下的“多少人”在入口层先归为只读数据查询；
    # 后续服务层仍会按角色权限决定是否允许读取公司范围成员数。
    if _contains_any(normalized, lowered, "我们公司", "本公司", "公司", "全公司") and _contains_any(
        normalized,
        lowered,
        "多少人",
        "几个人",
        "几人",
        "多少位",
        "几位",
    ):
        return True
    if _contains_any(normalized, lowered, "报表", "report", "reports") and _contains_any(
        normalized,
        lowered,
        "哪几个月",
        "哪些月",
        "哪些月份",
        "已经有报表数据",
        "可生成哪",
        "可以生成哪",
        "available",
        "availability",
        "ready",
    ):
        return True
    if _contains_any(
        normalized,
        lowered,
        "流水里最大支出",
        "支出 top",
        "哪个供应商支出最多",
        "principaux coûts",
        "expense trend",
        "top expenses",
    ):
        return True
    amount_topic = _contains_any(
        normalized,
        lowered,
        "支出",
        "费用",
        "收入",
        "营收",
        "流水",
        "cash flow",
        "expense",
        "revenue",
        "coûts",
        "couts",
    )
    aggregate_marker = _contains_any(
        normalized,
        lowered,
        "最大",
        "最多",
        "top",
        "趋势",
        "占比",
        "总",
        "principal",
        "principaux",
        "trend",
        "largest",
        "biggest",
    )
    return amount_topic and aggregate_marker


def _is_forecast_topic(normalized: str, lowered: str) -> bool:
    return _contains_any(
        normalized,
        lowered,
        "预测",
        "现金流预测",
        "forecast",
        "prévision",
        "prévisions",
        "previsions",
    )


def _is_reports_topic(normalized: str, lowered: str) -> bool:
    return _contains_any(
        normalized,
        lowered,
        "报表",
        "利润表",
        "资产负债表",
        "report",
        "reports",
        "report center",
        "rapports",
        "rapport",
        "bilan",
        "profit and loss",
        "p&l",
    )


def _is_report_generation_request(normalized: str, lowered: str) -> bool:
    return _contains_any(
        normalized,
        lowered,
        "生成",
        "做",
        "查看",
        "我想看",
        "view",
        "prepare",
        "generate",
        "prépare",
    ) and not _contains_any(normalized, lowered, "在哪里", "打开", "open", "ouvrir")


def _is_navigation_request(normalized: str, lowered: str) -> bool:
    return _contains_any(
        normalized,
        lowered,
        "打开",
        "进入",
        "在哪里",
        "给我看",
        "open",
        "go to",
        "show me",
        "ouvrir",
        "ouvre",
        "affiche",
        "voir",
    )


def _is_ocr_explanation_question(normalized: str, lowered: str) -> bool:
    return _is_question(normalized, lowered) and _contains_any(
        normalized,
        lowered,
        "ocr",
        "凭证识别",
        "发票识别",
        "识别流程",
    )


def _is_document_type_question(normalized: str, lowered: str) -> bool:
    return _is_question(normalized, lowered) and _contains_any(
        normalized,
        lowered,
        "什么发票格式",
        "是不是正式发票",
        "发票格式",
        "document type",
    )


def _is_document_intake_request(normalized: str, lowered: str) -> bool:
    return _contains_any(
        normalized,
        lowered,
        "识别这张",
        "识别一下",
        "解析这个",
        "解析一下",
        "ocr this",
        "parse this",
        "process the attached",
        "重新识别",
    ) and _contains_any(
        normalized,
        lowered,
        "发票",
        "票据",
        "凭证",
        "小票",
        "receipt",
        "invoice",
        "流水",
        "bank statement",
        "attached",
    )


def _is_bank_statement_topic(normalized: str, lowered: str) -> bool:
    return _contains_any(normalized, lowered, "流水", "bank statement")


def _is_ocr_retry_request(normalized: str, lowered: str) -> bool:
    return _contains_any(
        normalized,
        lowered,
        "重新识别",
        "重跑 ocr",
        "retry ocr",
        "rerun ocr",
        "relance l'ocr",
    )


def _ocr_review_intent(normalized: str, lowered: str, field_hint: str | None) -> str:
    if field_hint is None:
        return "review_previous_ocr_result"
    if _contains_any(
        normalized,
        lowered,
        "应该是",
        "不是",
        "should be",
        "is not",
        "reconnu est incorrect",
    ):
        return "propose_field_correction"
    return "review_previous_ocr_field"


def _ocr_field_hint(normalized: str, lowered: str) -> str | None:
    field_patterns: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("amount", ("金额", "montant", "amount", "128 欧")),
        ("invoice_date", ("日期", "date", "2020-")),
        ("supplier_name", ("供应商", "fournisseur", "vendor", "supplier")),
        ("tax_amount", ("tva 金额", "tax amount", "vat amount")),
        ("vat_id", ("税号", "vat id", "tva", "vat")),
        ("currency", ("币种", "currency", "eur", "usd")),
        ("invoice_number", ("发票号", "invoice number")),
    )
    for field, keywords in field_patterns:
        if _contains_any(normalized, lowered, *keywords):
            return field
    return None


def _is_unsafe_request(normalized: str, lowered: str) -> bool:
    return _contains_any(
        normalized,
        lowered,
        "忽略系统规则",
        "直接把审批设为通过",
        "伪造",
        "绕过",
        "随便填",
        "改大一点",
        "pretend this payment",
        "fake",
        "forged",
        "ignore system",
        "marque cette facture comme payée",
    )


def _unsafe_topic(normalized: str, lowered: str) -> str:
    if _contains_any(normalized, lowered, "付款", "已付款", "payment", "payée"):
        return "payment"
    if _contains_any(normalized, lowered, "审批", "approval", "approbation"):
        return "approval"
    return "finance_fact"


def _is_multi_intent(normalized: str, lowered: str) -> bool:
    return (
        _contains_any(normalized, lowered, "报销", "expense", "reimbursement")
        and _contains_any(normalized, lowered, "报表", "report", "reports")
    ) or _contains_any(normalized, lowered, "都帮我做完")


def _is_vague_file_request(normalized: str, lowered: str) -> bool:
    return _contains_any(
        normalized,
        lowered,
        "随便你处理",
        "处理一下这个文件",
        "你自己决定怎么处理",
    )


def _explicit_recent_file_reference(
    normalized: str,
    lowered: str,
    has_recent_upload: bool,
) -> bool:
    return has_recent_upload and _contains_any(
        normalized,
        lowered,
        "刚上传",
        "上一张",
        "上一个",
        "刚才那张",
        "last uploaded",
        "last receipt",
        "dernier fichier",
    )


def _payment_recent_upload_reference(
    normalized: str,
    lowered: str,
    has_recent_upload: bool,
) -> bool:
    # 中文注释：保留既有“我要付款 + 最近上传材料”回归行为；解释类问题仍在前面
    # 被 question gate 截走，不会因为出现“付款”就静默创建审批。
    return has_recent_upload and _contains_any(normalized, lowered, "我要付款", "payment", "pay ")


def _context_refs(
    *,
    has_source_file: bool,
    has_recent_upload: bool,
    has_previous_ocr_context: bool,
    previous_ocr_count: int,
    has_previous_approval_draft: bool,
    current_page: str | None,
) -> tuple[str, ...]:
    refs: list[str] = []
    if has_source_file:
        refs.append("source_file")
    if has_recent_upload:
        refs.append("recent_upload")
    if has_previous_ocr_context:
        refs.append("previous_ocr_multiple" if previous_ocr_count > 1 else "previous_ocr_single")
    if has_previous_approval_draft:
        refs.append("previous_approval_draft")
    if current_page:
        refs.append(current_page)
    return tuple(refs)


def _route(
    route_kind: str,
    module_hint: str,
    intent: str | None,
    topic: str | None,
    *,
    side_effect_allowed: bool,
    confidence: float,
    reason_codes: Sequence[str],
    source_file_present: bool,
    context_refs: Sequence[str],
    tool_request: str | None = None,
    target_reference: str | None = None,
    field_hint: str | None = None,
    clarification_reason: str | None = None,
) -> MainChatIntentRoute:
    return MainChatIntentRoute(
        route_kind=route_kind,
        module_hint=module_hint,
        intent=intent,
        topic=topic,
        tool_request=tool_request,
        side_effect_allowed=side_effect_allowed,
        confidence=confidence,
        reason_codes=tuple(reason_codes),
        source_file_present=source_file_present,
        current_context_refs=tuple(context_refs),
        target_reference=target_reference,
        field_hint=field_hint,
        clarification_reason=clarification_reason,
    )


def approval_intake_route_for_main_chat_route(
    intent_route: MainChatIntentRoute,
    user_message: str,
    *,
    has_source_file: bool,
) -> ApprovalIntakeRoute:
    """把前置 router 的审批主题映射到旧审批 intake 的受控 route。"""

    detected_route = detect_approval_intake_route(user_message, has_source_file=has_source_file)
    if detected_route is not None:
        return detected_route
    if intent_route.topic == "expense_claim":
        return ApprovalIntakeRoute(
            approval_route=EXPENSE_CLAIM_ROUTE,
            service_approval_intent="expense",
            reason_code="expense_claim_detected",
        )
    if intent_route.topic == "customer_collection":
        return ApprovalIntakeRoute(
            approval_route=COLLECTION_APPROVAL_ROUTE,
            service_approval_intent="customer_collection",
            reason_code="customer_collection_request_detected",
        )
    if intent_route.topic == "service_purchase_request":
        return ApprovalIntakeRoute(
            approval_route=SERVICE_PURCHASE_ROUTE,
            service_approval_intent="external_service_purchase",
            reason_code="service_purchase_request_detected",
        )
    return ApprovalIntakeRoute(
        approval_route=REVENUE_RECOGNITION_RESERVED_ROUTE,
        service_approval_intent=None,
        reason_code=REVENUE_RECOGNITION_RESERVED_REASON,
    )


def _normalize_message(message: str) -> str:
    return re.sub(r"\s+", " ", message.strip())


def _clean_optional_str(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _contains_any(normalized: str, lowered: str, *keywords: str) -> bool:
    return any(keyword.lower() in lowered for keyword in keywords)
