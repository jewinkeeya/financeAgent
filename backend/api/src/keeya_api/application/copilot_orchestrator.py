"""CopilotKit 主 Agent 最小后端编排器。

本模块是 20260417-26 的主 Agent 循环落点。它仍然是单 Agent runtime，
但不再只返回 canned reply；每轮输入都会先恢复 AuthContext，再按受控意图路由到
已有 application service。这里不能创造新的财务事实，也不能把聊天文本当业务真相源。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from keeya_api.application import chat_attachment_context as _attachment_context
from keeya_api.application import copilot_auto_processing as _auto_processing
from keeya_api.application.analysis_query import AnalysisQueryRequest, AnalysisQueryService
from keeya_api.application.approval_intake_background_ocr import (
    schedule_approval_intake_auto_dispatched_jobs,
)
from keeya_api.application.approval_intake_routing import (
    APPROVAL_INTAKE_MODULE_HINT,
    APPROVAL_INTAKE_PROMPT_ID,
    PREPARE_APPROVAL_SUBMISSION_CARD_TOOL,
    ApprovalIntakeRoute,
    approval_intake_text,
    prepare_approval_submission_card,
)
from keeya_api.application.chat_attachment_context import bind_attachment_context as _bind_ctx
from keeya_api.application.chat_result_renderer import render_chat_result_preview as _render_preview
from keeya_api.application.chat_text_composer import compose as _compose_chat_text
from keeya_api.application.copilot_report_generation import (
    handle_report_intent as _handle_report_generation_intent,
)
from keeya_api.application.copilot_workspace_context import (
    InvoiceArtifactContext,
    build_invoice_category_context_explanation,
    build_workspace_artifact_context_explanation,
    build_workspace_artifact_context_result,
    extract_current_workspace_artifact_context,
    is_invoice_category_context_question,
    is_workspace_artifact_context_question,
)
from keeya_api.application.main_chat_intent_context import (
    count_previous_ocr_context,
    current_page_hint,
    has_previous_approval_draft_context,
)
from keeya_api.application.main_chat_intent_router import (
    MainChatIntentRoute,
    approval_intake_route_for_main_chat_route,
    classify_main_chat_intent,
)
from keeya_api.application.prompt_dispatch import (
    AttachmentIntakeContext as _AttachmentIntakeContext,
)
from keeya_api.application.prompt_dispatch import (
    AutoProcessedOcrTask as _AutoProcessedOcrTask,
)
from keeya_api.application.prompt_dispatch import (
    PromptSelectionRequest,
    build_main_chat_prompt_selection_evidence,
)
from keeya_api.application.prompt_dispatch import (
    extract_attachment_intake_context as _extract_attachment_intake_context,
)
from keeya_api.application.prompt_dispatch import (
    extract_latest_user_message as _extract_latest_user_message,
)
from keeya_api.infra.ingestion_pipeline_telemetry import record_chat_link_event as _cl
from keeya_contracts.auth import AuthContext
from keeya_domain import VerificationStatus

MAX_MESSAGE_SNIPPET_LENGTH = 80
_process_auto_dispatched_bank_statement_job_once = (
    _auto_processing.process_auto_dispatched_bank_statement_job_once
)
_run_auto_dispatched_ocr_job_once = _auto_processing.process_auto_dispatched_ocr_job_once


@dataclass(frozen=True, slots=True)
class CopilotOrchestratorReply:
    """Copilot runtime 回给路由层的标准消息与结构化结果。"""

    text: str
    result: dict[str, object]


def run_copilot_orchestrator(
    *,
    auth_context: AuthContext,
    request_payload: Mapping[str, object],
) -> CopilotOrchestratorReply:
    """执行一轮主 Agent 后端编排。

    这是当前系统的“主循环”最小形态：extract message -> classify intent ->
    call existing service -> emit safe text/result。它没有启动多 Agent DAG，也不会直接
    执行未受控的工具调用；所有可写入或可查询的动作都继续走既有服务与权限边界。
    """

    user_message = _extract_latest_user_message(request_payload)
    current_artifact = extract_current_workspace_artifact_context(request_payload)
    current_invoice_artifact = (
        current_artifact
        if current_artifact is not None and current_artifact.artifact_type == "invoice"
        else None
    )
    # 中文注释：侧边栏详情页追问“为什么没有分类”时，用户指的是当前凭证卡片，
    # 不是发起一轮批量交易分类。这里先消费前端注入的只读 artifact context，
    # 避免把有对象上下文的问题误路由成“缺少 period/scope”的工具执行请求。
    if (
        current_invoice_artifact is not None
        and is_invoice_category_context_question(user_message)
    ):
        return _handle_invoice_category_context_question(
            auth_context,
            current_invoice_artifact,
        )
    attachment_context = _extract_attachment_intake_context(request_payload)
    previous_ocr_count = count_previous_ocr_context(request_payload)
    intent_route = classify_main_chat_intent(
        user_message,
        has_source_file=attachment_context.source_file_id is not None,
        has_recent_upload=_has_recent_upload_context(request_payload, auth_context),
        has_previous_ocr_context=previous_ocr_count > 0,
        previous_ocr_count=previous_ocr_count,
        has_previous_approval_draft=has_previous_approval_draft_context(request_payload),
        current_page=current_page_hint(request_payload),
    )
    if current_artifact is not None and is_workspace_artifact_context_question(user_message):
        # AI 编辑注释：当前详情页追问要先消耗前端注入的只读 artifact context。
        # 这里使用意图路由的 module_hint 只决定解释文案类型，不执行分类、对账或报表工具，
        # 避免“这条流水为什么没有分类”被误判为缺少 period/scope 的写入请求。
        context_intent = (
            intent_route.module_hint
            if intent_route.module_hint not in {"general", "safety"}
            else current_artifact.module_hint or "plain_text"
        )
        return CopilotOrchestratorReply(
            text=build_workspace_artifact_context_explanation(
                current_artifact,
                intent=context_intent,
            ),
            result=_base_result(
                auth_context,
                status="completed",
                **build_workspace_artifact_context_result(
                    current_artifact,
                    intent=context_intent,
                ),
            ),
        )
    if intent_route.route_kind == "context_question":
        return _build_plain_text_reply(auth_context, user_message, intent_route=intent_route)
    if intent_route.route_kind == "navigation":
        return _build_navigation_reply(auth_context, intent_route)
    if intent_route.route_kind == "data_query":
        return _with_intent_route_evidence(
            _handle_analysis_intent(auth_context, user_message),
            intent_route,
        )
    if intent_route.route_kind == "business_operation":
        if intent_route.module_hint == "reports":
            report_reply = _handle_report_generation_intent(auth_context, user_message)
            return _with_intent_route_evidence(
                CopilotOrchestratorReply(text=report_reply.text, result=report_reply.result),
                intent_route,
            )
        if intent_route.module_hint == "forecast":
            return _with_intent_route_evidence(
                _build_forecast_handoff_reply(auth_context),
                intent_route,
            )
        if intent_route.module_hint == "approval":
            return _with_intent_route_evidence(
                _handle_approval_intent(auth_context),
                intent_route,
            )
        if intent_route.module_hint == APPROVAL_INTAKE_MODULE_HINT:
            attachment_context = _bind_ctx(
                attachment_context,
                request_payload,
                auth_context,
                intent=APPROVAL_INTAKE_MODULE_HINT,
            )
            approval_intake_route = approval_intake_route_for_main_chat_route(
                intent_route,
                user_message,
                has_source_file=attachment_context.source_file_id is not None,
            )
            return _with_intent_route_evidence(
                _handle_approval_intake_intent(
                    auth_context,
                    request_payload,
                    user_message,
                    attachment_context,
                    approval_intake_route,
                ),
                intent_route,
            )
    if intent_route.route_kind == "document_intake":
        attachment_context = _bind_ctx(
            attachment_context,
            request_payload,
            auth_context,
            intent="ocr",
        )
        return _with_intent_route_evidence(
            _handle_ocr_intent(auth_context, attachment_context),
            intent_route,
        )
    if intent_route.route_kind == "clarification_required":
        if intent_route.module_hint == APPROVAL_INTAKE_MODULE_HINT:
            approval_intake_route = approval_intake_route_for_main_chat_route(
                intent_route,
                user_message,
                has_source_file=attachment_context.source_file_id is not None,
            )
            return _with_intent_route_evidence(
                _handle_approval_intake_intent(
                    auth_context,
                    request_payload,
                    user_message,
                    attachment_context,
                    approval_intake_route,
                ),
                intent_route,
            )
        if intent_route.module_hint == "ocr":
            return _with_intent_route_evidence(
                _handle_ocr_intent(auth_context, attachment_context),
                intent_route,
            )
        if intent_route.module_hint == "classification":
            return _with_intent_route_evidence(
                _handle_classification_intent(auth_context),
                intent_route,
            )
        if intent_route.module_hint == "reconciliation":
            return _with_intent_route_evidence(
                _handle_reconciliation_intent(auth_context),
                intent_route,
            )
        return _build_clarification_reply(auth_context, intent_route)
    attachment_context = _bind_ctx(
        attachment_context,
        request_payload,
        auth_context,
        intent="plain_text",
    )
    if attachment_context.source_file_id is not None:
        attachment_context = _bind_ctx(
            attachment_context,
            request_payload,
            auth_context,
            intent="ocr",
        )
        return _with_intent_route_evidence(
            _handle_ocr_intent(auth_context, attachment_context),
            intent_route,
        )

    return _build_plain_text_reply(auth_context, user_message, intent_route=intent_route)

def _with_intent_route_evidence(
    reply: CopilotOrchestratorReply,
    intent_route: MainChatIntentRoute,
) -> CopilotOrchestratorReply:
    result = dict(reply.result)
    result["intent_route_evidence"] = intent_route.as_evidence()
    return CopilotOrchestratorReply(text=reply.text, result=result)


def _build_navigation_reply(
    auth_context: AuthContext,
    intent_route: MainChatIntentRoute,
) -> CopilotOrchestratorReply:
    target_url = (
        "/app/artifacts/reports"
        if intent_route.module_hint == "reports"
        else None
    )
    return _with_intent_route_evidence(
        CopilotOrchestratorReply(
            text="I can open that workspace without generating a new business result.",
            result=_base_result(
                auth_context,
                status="completed",
                reply_kind="navigation_handoff",
                target_url=target_url,
            ),
        ),
        intent_route,
    )


def _build_clarification_reply(
    auth_context: AuthContext,
    intent_route: MainChatIntentRoute,
) -> CopilotOrchestratorReply:
    return _with_intent_route_evidence(
        CopilotOrchestratorReply(
            text=(
                "I need a more specific target before I can route this safely. "
                "No approval, OCR, report, payment, posting, or reconciliation action was run."
            ),
            result=_base_result(
                auth_context,
                status="needs_input",
                reply_kind="intent_clarification_required",
                reason_code=intent_route.clarification_reason or "intent_clarification_required",
            ),
        ),
        intent_route,
    )


def _has_recent_upload_context(
    request_payload: Mapping[str, object],
    auth_context: AuthContext,
) -> bool:
    return bool(
        _attachment_context.extract(
            request_payload,
            auth_context.actor_id,
            allow_fallback=True,
            company_id=auth_context.company_id,
            uploader_id=auth_context.user_id,
            limit=1,
        )
    )


def _handle_analysis_intent(
    auth_context: AuthContext,
    user_message: str,
) -> CopilotOrchestratorReply:
    prompt_selection = _main_chat_prompt_selection(
        auth_context,
        module_hint="analysis",
        intent="analysis",
        tool_request="nl_query",
    )
    if "analysis.query" not in set(auth_context.allowed_actions):
        return _build_permission_denied_reply(
            auth_context,
            reason_code="analysis_query_not_allowed",
            action="analysis.query",
            prompt_selection=prompt_selection,
        )

    response = AnalysisQueryService().execute(
        AnalysisQueryRequest(question=user_message),
        auth_context=auth_context,
    )
    if response.status == "success":
        # 自然语言回复只呈现用户真正关心的答案；是否只读、查询哈希、
        # 护栏状态和业务可信标记继续放在 result 结构化字段中，供前端卡片和审计使用。
        text = response.interpretation or "已返回当前可查询到的结果。"
        status = "completed"
        reason_code = None
    else:
        text = response.interpretation or (
            "我无法按受控查询执行这个问题。"
            f"原因：{response.error_category or response.status}。"
        )
        status = "blocked"
        reason_code = response.error_category or "analysis_query_rejected"

    extra: dict[str, object] = {
        "query_intent": response.query_intent,
        "execution_status": response.execution_status,
        "guardrail_status": response.guardrail_status,
        "guardrail_flags": response.guardrail_flags,
        "row_count": response.row_count,
        "analysis_status": response.status,
        "sql_hash": response.sql_hash,
        "interpretation": response.interpretation,
        "result_data": response.result_data,
        "visualization": response.visualization,
    }
    if reason_code is not None:
        extra["reason_code"] = reason_code

    return CopilotOrchestratorReply(
        text=text,
        result=_base_result(
            auth_context,
            status=status,
            reply_kind="analysis_result",
            prompt_selection=prompt_selection,
            **extra,
        ),
    )


def _handle_classification_intent(auth_context: AuthContext) -> CopilotOrchestratorReply:
    """返回分类 prompt 选择证据，并要求补充正式业务范围。"""

    prompt_selection = _main_chat_prompt_selection(
        auth_context,
        module_hint="reconciliation",
        intent="classification",
        tool_request="classify_transactions",
    )
    return CopilotOrchestratorReply(
        text=(
            "I can route this to the controlled classification prompt, but I need a "
            "transaction scope or period before any tool can run."
        ),
        result=_base_result(
            auth_context,
            status="needs_input",
            reply_kind="classification_scope_required",
            reason_code="classification_scope_required",
            prompt_selection=prompt_selection,
        ),
    )


def _handle_invoice_category_context_question(
    auth_context: AuthContext,
    artifact: InvoiceArtifactContext,
) -> CopilotOrchestratorReply:
    """解释当前凭证详情页的分类空值，不触发分类工具。"""

    return CopilotOrchestratorReply(
        text=build_invoice_category_context_explanation(artifact),
        result=_base_result(
            auth_context,
            status="completed",
            reply_kind="invoice_category_context_explanation",
            reason_code="invoice_category_missing_context",
            artifact_id=artifact.artifact_id,
            source_file_id=artifact.source_file_id,
            category_state=artifact.category_state,
            verification_status=artifact.verification_status,
        ),
    )


def _handle_reconciliation_intent(auth_context: AuthContext) -> CopilotOrchestratorReply:
    """返回对账 prompt 选择证据，并要求补充正式匹配对象。"""

    prompt_selection = _main_chat_prompt_selection(
        auth_context,
        module_hint="reconciliation",
        intent="reconciliation",
        tool_request="match_invoice",
    )
    return CopilotOrchestratorReply(
        text=(
            "I can route this to the controlled reconciliation prompt, but I need the "
            "approval ticket, invoice, or bank transaction reference before any tool can run."
        ),
        result=_base_result(
            auth_context,
            status="needs_input",
            reply_kind="reconciliation_scope_required",
            reason_code="reconciliation_scope_required",
            prompt_selection=prompt_selection,
        ),
    )


def _handle_approval_intent(auth_context: AuthContext) -> CopilotOrchestratorReply:
    """返回审批 prompt 选择证据，并要求补充正式审批对象。"""

    prompt_selection = _main_chat_prompt_selection(
        auth_context,
        module_hint="approval",
        intent="approval",
        tool_request="approve_request",
    )
    return CopilotOrchestratorReply(
        text=(
            "I can route this to the controlled approval prompt, but I need the "
            "approval ticket and current-node action context before any approval tool can run."
        ),
        result=_base_result(
            auth_context,
            status="needs_input",
            reply_kind="approval_scope_required",
            reason_code="approval_scope_required",
            prompt_selection=prompt_selection,
        ),
    )


def _handle_approval_intake_intent(
    auth_context: AuthContext,
    request_payload: Mapping[str, object],
    user_message: str,
    attachment_context: _AttachmentIntakeContext,
    route: ApprovalIntakeRoute,
) -> CopilotOrchestratorReply:
    """把报销/外部服务购买请求路由到审批草稿准备，不执行正式审批或付款。"""

    prompt_selection = _main_chat_prompt_selection(
        auth_context,
        module_hint=APPROVAL_INTAKE_MODULE_HINT,
        intent=None,
        tool_request=PREPARE_APPROVAL_SUBMISSION_CARD_TOOL,
        prompt_id=APPROVAL_INTAKE_PROMPT_ID,
    )
    source_file_id = attachment_context.source_file_id
    request_source_file_ids = _attachment_context.extract(
        request_payload,
        auth_context.actor_id,
        allow_fallback=False,
    )
    # AI 编辑注释：审批类意图必须先返回审批草稿/提交卡，不在这一轮聊天请求里
    # 同步等待 invoice OCR。否则单个或多个凭证都会卡到 OCR 全部结束后才出现卡片，
    # 用户看不到行级「处理中」状态；后台 job 完成后的事实仍由 canonical detail 轮询回填。
    payload = prepare_approval_submission_card(
        auth_context=auth_context,
        request_payload=request_payload,
        arguments={
            "approval_route": route.approval_route,
            "purpose_description": user_message,
        },
        route=route,
        bound_source_file_id=source_file_id,
    )
    result_payload = dict(payload)
    payload_status = str(result_payload.pop("status", "blocked"))
    reply_kind = str(result_payload.pop("reply_kind", "approval_preparation_blocked"))
    if payload_status != "blocked":
        # 中文注释：只有已经进入审批准备链路的请求，才允许审批入口后台推进 OCR。
        # 收入确认 Future Reserved、权限阻断等 blocked 场景不能再启动 OCR 并把用户
        # 带回“task 输出”，否则会把产品范围门禁和普通文件解析混在一起。
        schedule_approval_intake_auto_dispatched_jobs(
            auth_context,
            fallback_source_file_id=source_file_id,
            fallback_job=attachment_context.auto_dispatched_job,
            request_source_file_ids=request_source_file_ids,
            process_auto_dispatched_ocr_job_once=_process_auto_dispatched_ocr_job_once,
        )
    if payload_status == "success":
        result_status = "accepted"
    elif payload_status == "needs_input":
        result_status = "needs_input"
    else:
        result_status = "blocked"
    return CopilotOrchestratorReply(
        text=approval_intake_text(payload),
        result=_base_result(
            auth_context,
            status=result_status,
            reply_kind=reply_kind,
            prompt_selection=prompt_selection,
            **result_payload,
        ),
    )


def _handle_ocr_intent(
    auth_context: AuthContext,
    attachment_context: _AttachmentIntakeContext,
) -> CopilotOrchestratorReply:
    prompt_selection = _main_chat_prompt_selection(
        auth_context,
        module_hint="ocr",
        intent="upload",
        tool_request=None,
    )
    source_file_id = attachment_context.source_file_id
    if source_file_id is None:
        return CopilotOrchestratorReply(
            text=(
                "Please upload or select a source file first. "
                "I will not start OCR without a source_file_id from the file workflow."
            ),
            result=_base_result(
                auth_context,
                status="needs_input",
                reply_kind="needs_source_file",
                reason_code="source_file_required",
                prompt_selection=prompt_selection,
            ),
        )

    if attachment_context.auto_dispatched_job is not None:
        return _build_auto_dispatched_job_reply(
            auth_context,
            source_file_id=source_file_id,
            job=attachment_context.auto_dispatched_job,
        )

    if attachment_context.auto_dispatch_skipped_reason is not None:
        return CopilotOrchestratorReply(
            text=(
                "The file was uploaded, but automatic finance intake did not start. "
                f"Reason: {attachment_context.auto_dispatch_skipped_reason}."
            ),
            result=_base_result(
                auth_context,
                status="blocked",
                reply_kind="file_intake_not_started",
                reason_code=attachment_context.auto_dispatch_skipped_reason,
                source_file_id=source_file_id,
                prompt_selection=prompt_selection,
            ),
        )

    # 当前任务不接 OCR job 受理，避免在缺少 08->09 上下文时伪造已提交。
    # 有 source_file_id 也只返回明确阻断结果，后续应由 ingestion/OCR 任务另行接入。
    return CopilotOrchestratorReply(
        text=(
            "I found the selected source file, but OCR submission is not enabled in main chat yet. "
            "Please use the Invoices workspace for the formal OCR workflow."
        ),
        result=_base_result(
            auth_context,
            status="blocked",
            reply_kind="ocr_not_supported_yet",
            reason_code="ocr_agent_submission_not_enabled",
            source_file_id=source_file_id,
            prompt_selection=prompt_selection,
        ),
    )


def _build_auto_dispatched_job_reply(
    auth_context: AuthContext,
    *,
    source_file_id: str,
    job: dict[str, str],
) -> CopilotOrchestratorReply:
    """对刚由上传链路自动派发的任务生成主聊天回复。"""

    job_type = job["job_type"]
    job_id = job["job_id"]
    prompt_selection = _main_chat_prompt_selection(
        auth_context,
        module_hint="ocr",
        intent="upload",
        tool_request=None,
    )
    reply_kind = _reply_kind_for_auto_dispatched_job(job_type)
    _cl(auth_context.company_id, auth_context.session_id.raw, source_file_id, job_id, job_type)
    auto_processed_task = _process_auto_dispatched_ocr_job_once(auth_context, job)
    if auto_processed_task is None:
        return CopilotOrchestratorReply(
            text=(
                f"OCR intake accepted for the attached file. "
                f"Job {job['job_id']} is {job['task_state']}."
            ),
            result=_base_result(
                auth_context,
                status="accepted",
                reply_kind=reply_kind,
                job_id=job["job_id"],
                job_type=job_type,
                source_file_id=source_file_id,
                task_state=job["task_state"],
                verification_status=VerificationStatus.PENDING.value,
                auto_processing_status="not_supported",
                auto_processed=False,
                prompt_selection=prompt_selection,
            ),
        )

    preview = _render_preview(job_id=job["job_id"], job_type=job_type, auth_context=auth_context)
    # renderer 仍负责结构化 preview 与 L6 摘要，orchestrator 只把这些
    # 已收口输入交给 composer 生成聊天文本。这里不能继续用旧的 job 状态短句覆盖
    # `TEXT_MESSAGE_CONTENT`，否则前端主聊天看不到待复核字段；同时 result.preview
    # 继续原样透传，保持 RUN_FINISHED 契约不变。
    chat_text = _compose_chat_text(reply_kind, preview.payload, preview.summary_text)
    return CopilotOrchestratorReply(
        text=chat_text,
        result=_base_result(
            auth_context,
            status=_status_for_auto_processed_ocr_task(auto_processed_task),
            reply_kind=reply_kind,
            job_id=job["job_id"],
            job_type=job_type,
            source_file_id=source_file_id,
            task_state=auto_processed_task.task_state,
            verification_status=auto_processed_task.verification_status,
            required_action_type=auto_processed_task.required_action_type,
            business_ref_type=auto_processed_task.business_ref_type,
            business_ref_id=auto_processed_task.business_ref_id,
            current_job_item_id=auto_processed_task.current_job_item_id,
            action_token=auto_processed_task.action_token,
            action_expires_at=auto_processed_task.action_expires_at,
            object_version=auto_processed_task.object_version,
            required_actor_role=auto_processed_task.required_actor_role,
            auto_processing_status=auto_processed_task.auto_processing_status,
            auto_processed=auto_processed_task.auto_processed,
            auto_processing_error_code=auto_processed_task.error_code,
            preview=preview.payload,
            prompt_selection=prompt_selection,
        ),
    )


def _status_for_auto_processed_ocr_task(task: _AutoProcessedOcrTask) -> str:
    if task.task_state == "requires_user_action":
        return "action_required"
    if task.task_state == "succeeded":
        return "completed"
    if task.task_state == "failed":
        return "failed"
    return "accepted"


def _process_auto_dispatched_ocr_job_once(
    auth_context: AuthContext,
    job: dict[str, str],
) -> _AutoProcessedOcrTask | None:
    # 中文注释：保留 orchestrator 层薄 wrapper，使既有测试和调用方
    # monkeypatch bank/ocr 同步推进入口时仍命中本模块命名空间。
    if job["job_type"] == "bank_statement_parse":
        return _process_auto_dispatched_bank_statement_job_once(auth_context, job)
    return _run_auto_dispatched_ocr_job_once(auth_context, job)


def _build_forecast_handoff_reply(auth_context: AuthContext) -> CopilotOrchestratorReply:
    prompt_selection = _main_chat_prompt_selection(
        auth_context,
        module_hint="forecast",
        intent="forecast",
        tool_request=None,
    )
    return CopilotOrchestratorReply(
        text=(
            "Forecasting is not included in this public distribution. "
            "I will not run NL2SQL or produce a forecast calculation from chat text."
        ),
        result=_base_result(
            auth_context,
            status="blocked",
            reply_kind="forecast_handoff",
            reason_code="forecast_gateway_required",
            prompt_selection=prompt_selection,
        ),
    )


def _build_permission_denied_reply(
    auth_context: AuthContext,
    *,
    reason_code: str,
    action: str,
    prompt_selection: dict[str, object] | None = None,
) -> CopilotOrchestratorReply:
    extra: dict[str, object] = {"reason_code": reason_code}
    if prompt_selection is not None:
        extra["prompt_selection"] = prompt_selection
    return CopilotOrchestratorReply(
        text=f"I cannot perform this action because your session lacks {action} permission.",
        result=_base_result(
            auth_context,
            status="blocked",
            reply_kind="permission_denied",
            **extra,
        ),
    )


def _build_plain_text_reply(
    auth_context: AuthContext,
    user_message: str,
    *,
    intent_route: MainChatIntentRoute | None = None,
) -> CopilotOrchestratorReply:
    normalized_message = user_message.strip()
    if intent_route is not None and intent_route.route_kind == "context_question":
        text = _context_question_fallback_text(intent_route)
    elif normalized_message:
        snippet = _truncate_message(normalized_message)
        text = (
            f'I received your message: "{snippet}". '
            "I'm connected to the finance assistant runtime and can help with invoices, "
            "controlled transaction analysis and report generation tasks."
        )
    else:
        text = (
            "I'm connected to the finance assistant runtime. "
            "Ask about invoices, controlled transaction analysis, or reports."
        )
    reply = CopilotOrchestratorReply(
        text=text,
        result=_base_result(
            auth_context,
            status="completed",
            reply_kind="plain_text",
        ),
    )
    if intent_route is not None:
        return _with_intent_route_evidence(reply, intent_route)
    return reply


def _context_question_fallback_text(intent_route: MainChatIntentRoute) -> str:
    # AI 编辑注释：provider 不可用时仍要返回“解释类问题不会触发副作用”的安全答复。
    # 真正的自然语言长解释可由外部模型生成；这里不编造审批结果、付款、到账或入账事实。
    if intent_route.module_hint == "approvals":
        return (
            "This is a process or policy question, so I did not create an approval draft. "
            "I can explain the approval flow, required evidence, review steps, and boundaries; "
            "approval does not by itself mean payment, collection settlement, posting, "
            "or revenue recognition."
        )
    if intent_route.module_hint == "ocr":
        return (
            "This is a question about OCR or evidence review, so I did not start a new OCR job "
            "or confirm any field from chat text. Use the review/detail entry to inspect "
            "or propose corrections."
        )
    if intent_route.module_hint == "forecast":
        return (
            "This is a forecast workflow question. Forecasting is not included in this "
            "public distribution, and I will not generate forecast values from chat text."
        )
    return (
        "This is an explanatory question. I did not run any approval, OCR, report, payment, "
        "posting, or reconciliation action."
    )


def _base_result(
    auth_context: AuthContext,
    *,
    status: str,
    reply_kind: str,
    **extra: object,
) -> dict[str, object]:
    """构造 RUN_FINISHED.result 稳定字段，避免各分支返回形状漂移。"""

    result: dict[str, object] = {
        "status": status,
        "reply_kind": reply_kind,
        "business_trustworthy": False,
        "company_id": auth_context.company_id,
        "role": auth_context.role.value,
    }
    result.update(extra)
    return result


def _main_chat_prompt_selection(
    auth_context: AuthContext,
    *,
    module_hint: str,
    intent: str | None,
    tool_request: str | None,
    prompt_id: str | None = None,
) -> dict[str, object]:
    return build_main_chat_prompt_selection_evidence(
        auth_context=auth_context,
        request=PromptSelectionRequest(
            module_hint=module_hint,
            intent=intent,
            tool_request=tool_request,
            prompt_id=prompt_id,
        ),
    )


def _reply_kind_for_auto_dispatched_job(job_type: str) -> str:
    if job_type == "invoice_ocr":
        return "ocr_task"
    if job_type == "bank_statement_parse":
        return "bank_statement_task"
    return "file_intake_task"


def _truncate_message(message: str) -> str:
    """避免把超长自由输入完整回显到聊天消息里。"""

    if len(message) <= MAX_MESSAGE_SNIPPET_LENGTH:
        return message
    return f"{message[:MAX_MESSAGE_SNIPPET_LENGTH].rstrip()}..."
