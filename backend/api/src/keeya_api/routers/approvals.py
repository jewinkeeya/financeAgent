"""审批 API 路由层。

这个文件只负责 HTTP 协议适配：
1. 绑定 URL、HTTP 方法、请求/响应契约。
2. 通过鉴权依赖限制调用动作。
3. 调用 application 层函数并返回结果。

可类比 Java Web 项目里的 Controller 层：只做参数与协议编排，不承载审批业务决策。
"""

from __future__ import annotations

import json
import logging
from time import perf_counter
from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from pydantic import BaseModel, Field

from keeya_api.application.approval import (
    approve_expense_approval,
    close_expense_approval,
    list_approval_tickets,
    reject_expense_approval,
    return_expense_approval_for_supplement,
    submit_customer_collection_approval,
    submit_expense_approval,
    submit_external_service_purchase_approval,
    supplement_expense_approval,
)
from keeya_api.application.approval_detail_query import get_expense_approval_detail_for_route
from keeya_api.application.approval_realtime import approval_realtime_hub
from keeya_api.application.approval_realtime_access import assert_can_subscribe_approval_events
from keeya_api.application.approval_realtime_config import approval_events_enabled
from keeya_api.application.approval_submission_intake import (
    create_approval_draft_from_ocr,
    delete_approval_draft,
    review_approval_draft_evidence,
    save_approval_draft,
    submit_approval_draft,
)
from keeya_api.auth import auth_guard
from keeya_api.auth.dependencies import (
    AUTH_CONTEXT_DEPENDENCY,
    authorize_secondary_access,
    resolve_approval_policy_target,
)
from keeya_api.auth.service import AuthContextError, resolve_session_auth_context
from keeya_api.memory.short_term_runtime import safe_record_action_memory_context
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import (
    ApprovalApproveRequestContract,
    ApprovalCloseRequestContract,
    ApprovalDraftIntakeRequestContract,
    ApprovalDraftIntakeResponseContract,
    ApprovalListScope,
    ApprovalRejectRequestContract,
    ApprovalReturnRequestContract,
    ApprovalSubmitCustomerCollectionRequestContract,
    ApprovalSubmitDraftRequestContract,
    ApprovalSubmitExpenseRequestContract,
    ApprovalSubmitExternalServicePurchaseRequestContract,
    ApprovalSupplementRequestContract,
    ApprovalTicketDetailResponseContract,
    ApprovalTicketListResponseContract,
    ApprovalWorkflowResponseContract,
)
from keeya_domain import LlmViewScope, MaskingPolicy, RequestSource

router = APIRouter(prefix="/api/approvals", tags=["approvals"])
logger = logging.getLogger(__name__)
REQUEST_ID_HEADER = "X-Request-Id"


class ApprovalDraftEvidenceReviewRequestModel(BaseModel):
    """Main Chat Review 弹窗保存的单张凭证复核字段。"""

    ticket_version: int = Field(..., ge=1)
    reviewed_fields: dict[str, object] = Field(default_factory=dict)

# 审批相关路由统一禁止 share session，避免外部分享链路直接触发业务状态变更。
SUBMIT_AUTH = Depends(
    auth_guard(
        required_actions=("expense.submit",),
        allowed_llm_scopes=(LlmViewScope.SUMMARY_ONLY, LlmViewScope.AUTHORIZED_DETAIL),
        allowed_masking_policies=(MaskingPolicy.NONE, MaskingPolicy.PARTIAL_MASK),
        share_mode="deny",
    )
)
SUPPLEMENT_AUTH = Depends(
    auth_guard(
        required_actions=("expense.supplement",),
        allowed_llm_scopes=(LlmViewScope.SUMMARY_ONLY, LlmViewScope.AUTHORIZED_DETAIL),
        allowed_masking_policies=(MaskingPolicy.NONE, MaskingPolicy.PARTIAL_MASK),
        share_mode="deny",
    )
)
LIST_AUTH = Depends(
    auth_guard(
        required_actions=(
            "task.view_self",
            "approval.approve",
            "approval.reject",
            "approval.return",
            "expense.supplement",
        ),
        share_mode="deny",
    )
)
APPROVAL_POLICY_AUTH = AUTH_CONTEXT_DEPENDENCY


@router.get("", response_model=ApprovalTicketListResponseContract)
def list_approval_tickets_route(
    scope: Annotated[ApprovalListScope, Query()] = "all",
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    search: Annotated[str | None, Query()] = None,
    auth_context: AuthContext = LIST_AUTH,
) -> ApprovalTicketListResponseContract:
    """查询审批单列表。

    AI 编辑注释：列表页只读取审批单摘要，不能在 HTTP handler 里拼状态机逻辑。
    scope、分页、搜索和行级可见性都交给 application/read model 处理，保证
    `/api/approvals` 与 `/api/approvals/{ticket_id}` 使用同一套审批对象边界。
    """
    return list_approval_tickets(
        auth_context=auth_context,
        page=page,
        page_size=page_size,
        scope=scope,
        search=search,
    )


@router.post("/expense/submit", response_model=ApprovalWorkflowResponseContract)
def submit_expense_route(
    request: ApprovalSubmitExpenseRequestContract,
    auth_context: AuthContext = SUBMIT_AUTH,
) -> ApprovalWorkflowResponseContract:
    """提交报销申请。
    Args:
        request: 报销提交流程的请求体。
        auth_context: 鉴权上下文，由框架依赖注入。
    Returns:
        ApprovalWorkflowResponseContract: 审批状态机处理结果。
    """
    response = submit_expense_approval(auth_context=auth_context, request=request)
    # 审批提交通常会立刻触发“下一步做什么”的追问，因此这里把提交摘要
    # 写进短期记忆，保证主聊天能读取到最新 ticket 状态而不是上一次旧快照。
    safe_record_action_memory_context(
        auth_context=auth_context,
        route_name="approval.submit",
        request_payload=request.model_dump(mode="json"),
        response_payload=response.model_dump(mode="json"),
        submit_result="accepted",
    )
    return response


@router.post("/external-service/submit", response_model=ApprovalWorkflowResponseContract)
def submit_external_service_purchase_route(
    request: ApprovalSubmitExternalServicePurchaseRequestContract,
    auth_context: AuthContext = SUBMIT_AUTH,
) -> ApprovalWorkflowResponseContract:
    """提交外部服务购买申请。
    Args:
        request: 外部服务购买提交流程请求体。
        auth_context: 鉴权上下文，由框架依赖注入。
    Returns:
        ApprovalWorkflowResponseContract: 审批状态机处理结果。
    """
    response = submit_external_service_purchase_approval(auth_context=auth_context, request=request)
    # 外采提交通道复用同一套短期摘要结构，避免不同 submit route 写出
    # 不一致的 session-memory 字段，影响后续 recall / explain 行为。
    safe_record_action_memory_context(
        auth_context=auth_context,
        route_name="approval.submit",
        request_payload=request.model_dump(mode="json"),
        response_payload=response.model_dump(mode="json"),
        submit_result="accepted",
    )
    return response


@router.post("/collection/submit", response_model=ApprovalWorkflowResponseContract)
def submit_customer_collection_route(
    request: ApprovalSubmitCustomerCollectionRequestContract,
    auth_context: AuthContext = SUBMIT_AUTH,
) -> ApprovalWorkflowResponseContract:
    """提交回款审批申请。
    Args:
        request: 回款审批提交流程的请求体。
        auth_context: 鉴权上下文，由框架依赖注入。
    Returns:
        ApprovalWorkflowResponseContract: 审批状态机处理结果。
    """
    response = submit_customer_collection_approval(auth_context=auth_context, request=request)
    safe_record_action_memory_context(
        auth_context=auth_context,
        route_name="approval.submit",
        request_payload=request.model_dump(mode="json"),
        response_payload=response.model_dump(mode="json"),
        submit_result="accepted",
    )
    return response


@router.post("/drafts/from-ocr", response_model=ApprovalDraftIntakeResponseContract)
def create_approval_draft_from_ocr_route(
    request: ApprovalDraftIntakeRequestContract,
    auth_context: AuthContext = SUBMIT_AUTH,
) -> ApprovalDraftIntakeResponseContract:
    """从 confirmed OCR 凭证创建审批草稿。
    Args:
        request: OCR 凭证草稿 intake 请求。
        auth_context: 当前申请人鉴权上下文。
    Returns:
        ApprovalDraftIntakeResponseContract: 幂等创建/更新后的草稿。
    """
    response = create_approval_draft_from_ocr(auth_context=auth_context, request=request)
    # 中文注释：draft intake 只写草稿和上下文，不进入正式审批状态机。
    # 这里仍刷新短期记忆，方便主聊天下一步引导用户点击“提交审批”。
    safe_record_action_memory_context(
        auth_context=auth_context,
        route_name="approval.draft_intake",
        request_payload=request.model_dump(mode="json"),
        response_payload=response.model_dump(mode="json"),
        submit_result="accepted",
    )
    return response


@router.post(
    "/drafts/{ticket_id}/evidence/{source_file_id}/review",
    response_model=ApprovalDraftIntakeResponseContract,
)
def review_approval_draft_evidence_route(
    ticket_id: str,
    source_file_id: str,
    request: ApprovalDraftEvidenceReviewRequestModel,
    auth_context: AuthContext = SUBMIT_AUTH,
) -> ApprovalDraftIntakeResponseContract:
    """保存审批草稿里单张 OCR 凭证的 Review 字段。"""

    response = review_approval_draft_evidence(
        auth_context=auth_context,
        ticket_id=ticket_id,
        source_file_id=source_file_id,
        ticket_version=request.ticket_version,
        reviewed_fields=request.reviewed_fields,
    )
    # 中文注释：Review 只更新草稿证据字段和金额重算，不推进审批状态机；
    # 仍写短期记忆，避免主聊天继续展示旧版本 OCR 风险卡。
    safe_record_action_memory_context(
        auth_context=auth_context,
        route_name="approval.draft_evidence_review",
        request_payload={
            "ticket_id": ticket_id,
            "source_file_id": source_file_id,
            **request.model_dump(mode="json"),
        },
        response_payload=response.model_dump(mode="json"),
        submit_result="accepted",
    )
    return response


@router.post("/drafts/{ticket_id}/submit", response_model=ApprovalWorkflowResponseContract)
def submit_approval_draft_route(
    ticket_id: str,
    request: ApprovalSubmitDraftRequestContract,
    auth_context: AuthContext = SUBMIT_AUTH,
) -> ApprovalWorkflowResponseContract:
    """提交审批草稿并进入既有审批状态机。
    Args:
        ticket_id: 草稿审批单 ID。
        request: 草稿提交请求。
        auth_context: 当前申请人鉴权上下文。
    Returns:
        ApprovalWorkflowResponseContract: 既有审批状态机响应。
    """
    response = submit_approval_draft(
        auth_context=auth_context,
        ticket_id=ticket_id,
        request=request,
    )
    # 中文注释：草稿提交后才算正式审批动作，短期记忆使用 approval.submit
    # 口径，避免主聊天把 draft 与 pending_finance 状态混淆。
    safe_record_action_memory_context(
        auth_context=auth_context,
        route_name="approval.submit",
        request_payload={"ticket_id": ticket_id, **request.model_dump(mode="json")},
        response_payload=response.model_dump(mode="json"),
        submit_result="accepted",
    )
    return response


@router.post("/drafts/{ticket_id}/save", response_model=ApprovalDraftIntakeResponseContract)
def save_approval_draft_route(
    ticket_id: str,
    request: ApprovalSubmitDraftRequestContract,
    auth_context: AuthContext = SUBMIT_AUTH,
) -> ApprovalDraftIntakeResponseContract:
    """保存审批草稿但不进入正式审批流程。
    Args:
        ticket_id: 草稿审批单 ID。
        request: 草稿保存请求，复用提交草稿里的可编辑字段。
        auth_context: 当前申请人鉴权上下文。
    Returns:
        ApprovalDraftIntakeResponseContract: 保存后的草稿与最新 OCR 上下文。
    """
    response = save_approval_draft(
        auth_context=auth_context,
        ticket_id=ticket_id,
        request=request,
    )
    # 保存草稿只表示用户确认页的临时保存，不等同于审批提交。
    # route_name 单独区分为 draft_save，避免短期记忆把它当作正式 approval.submit。
    safe_record_action_memory_context(
        auth_context=auth_context,
        route_name="approval.draft_save",
        request_payload={"ticket_id": ticket_id, **request.model_dump(mode="json")},
        response_payload=response.model_dump(mode="json"),
        submit_result="accepted",
    )
    return response


@router.post("/drafts/{ticket_id}/delete", response_model=ApprovalDraftIntakeResponseContract)
def delete_approval_draft_route(
    ticket_id: str,
    request: ApprovalSubmitDraftRequestContract,
    auth_context: AuthContext = SUBMIT_AUTH,
) -> ApprovalDraftIntakeResponseContract:
    """软删除审批草稿。
    Args:
        ticket_id: 草稿审批单 ID。
        request: 删除请求，使用 ticket_version 做并发保护。
        auth_context: 当前申请人鉴权上下文。
    Returns:
        ApprovalDraftIntakeResponseContract: 被软删除的草稿快照。
    """
    response = delete_approval_draft(
        auth_context=auth_context,
        ticket_id=ticket_id,
        request=request,
    )
    # 删除草稿是申请人对提交前对象的软删除，不进入正式审批状态机。
    # 仍写入短期记忆，避免主聊天继续提示用户提交一个已经删除的草稿。
    safe_record_action_memory_context(
        auth_context=auth_context,
        route_name="approval.draft_delete",
        request_payload={"ticket_id": ticket_id, **request.model_dump(mode="json")},
        response_payload=response.model_dump(mode="json"),
        submit_result="accepted",
    )
    return response


@router.post("/{ticket_id}/supplement", response_model=ApprovalWorkflowResponseContract)
def supplement_expense_route(
    ticket_id: str,
    request: ApprovalSupplementRequestContract,
    auth_context: AuthContext = SUPPLEMENT_AUTH,
) -> ApprovalWorkflowResponseContract:
    """提交补充材料。
    Args:
        ticket_id: 审批单 ID。
        request: 补件请求体。
        auth_context: 鉴权上下文。
    Returns:
        ApprovalWorkflowResponseContract: 补件后的审批状态结果。
    """
    response = supplement_expense_approval(
        auth_context=auth_context,
        ticket_id=ticket_id,
        request=request,
    )
    # 补件成功后，短期记忆必须同步更新 ticket_id 与 pending_fields，
    # 否则“还缺什么材料”的后续问答会继续引用旧状态。
    safe_record_action_memory_context(
        auth_context=auth_context,
        route_name="approval.supplement",
        request_payload={"ticket_id": ticket_id, **request.model_dump(mode="json")},
        response_payload=response.model_dump(mode="json"),
        submit_result="accepted",
    )
    return response


@router.post("/{ticket_id}/approve", response_model=ApprovalWorkflowResponseContract)
def approve_expense_route(
    http_request: Request,
    ticket_id: str,
    request: ApprovalApproveRequestContract,
    auth_context: AuthContext = APPROVAL_POLICY_AUTH,
) -> ApprovalWorkflowResponseContract:
    """执行审批通过动作。
    Args:
        ticket_id: 审批单 ID。
        request: 审批通过请求体（可附 comment、规则参数）。
        auth_context: 鉴权上下文。
    Returns:
        ApprovalWorkflowResponseContract: 节点推进后的状态结果。
    """
    guarded_context = authorize_secondary_access(
        request=http_request,
        auth_context=auth_context,
        intent="approval.approve",
        required_actions=("approval.approve",),
        target=resolve_approval_policy_target(
            company_id=auth_context.company_id,
            ticket_id=ticket_id,
        ),
    )
    response = approve_expense_approval(
        auth_context=guarded_context,
        ticket_id=ticket_id,
        request=request,
    )
    # 审批动作已经先经过 secondary access 校验，这里只负责把最终
    # accepted 结果写入 working set，不再反向影响正式审批状态机。
    safe_record_action_memory_context(
        auth_context=guarded_context,
        route_name="approval.approve",
        request_payload={"ticket_id": ticket_id, **request.model_dump(mode="json")},
        response_payload=response.model_dump(mode="json"),
        submit_result="accepted",
    )
    return response


@router.post("/{ticket_id}/reject", response_model=ApprovalWorkflowResponseContract)
def reject_expense_route(
    http_request: Request,
    ticket_id: str,
    request: ApprovalRejectRequestContract,
    auth_context: AuthContext = APPROVAL_POLICY_AUTH,
) -> ApprovalWorkflowResponseContract:
    """执行审批驳回动作。
    Args:
        ticket_id: 审批单 ID。
        request: 驳回请求体（需包含驳回原因）。
        auth_context: 鉴权上下文。
    Returns:
        ApprovalWorkflowResponseContract: 驳回后的状态结果。
    """
    guarded_context = authorize_secondary_access(
        request=http_request,
        auth_context=auth_context,
        intent="approval.reject",
        required_actions=("approval.reject",),
        target=resolve_approval_policy_target(
            company_id=auth_context.company_id,
            ticket_id=ticket_id,
        ),
    )
    response = reject_expense_approval(
        auth_context=guarded_context,
        ticket_id=ticket_id,
        request=request,
    )
    # reject/return/close 都复用同一份短期记忆写入口，确保审批会话里
    # 最近一次动作、最新 ticket 状态和下一步动作字段保持统一口径。
    safe_record_action_memory_context(
        auth_context=guarded_context,
        route_name="approval.reject",
        request_payload={"ticket_id": ticket_id, **request.model_dump(mode="json")},
        response_payload=response.model_dump(mode="json"),
        submit_result="accepted",
    )
    return response


@router.post("/{ticket_id}/return", response_model=ApprovalWorkflowResponseContract)
def return_expense_route(
    http_request: Request,
    ticket_id: str,
    request: ApprovalReturnRequestContract,
    auth_context: AuthContext = APPROVAL_POLICY_AUTH,
) -> ApprovalWorkflowResponseContract:
    """执行退回补件动作。
    Args:
        ticket_id: 审批单 ID。
        request: 退回补件请求体（原因与缺失项）。
        auth_context: 鉴权上下文。
    Returns:
        ApprovalWorkflowResponseContract: 退回补件后的状态结果。
    """
    guarded_context = authorize_secondary_access(
        request=http_request,
        auth_context=auth_context,
        intent="approval.return",
        required_actions=("approval.return",),
        target=resolve_approval_policy_target(
            company_id=auth_context.company_id,
            ticket_id=ticket_id,
        ),
    )
    response = return_expense_approval_for_supplement(
        auth_context=guarded_context,
        ticket_id=ticket_id,
        request=request,
    )
    # 退回补件会改变 next_required_action，因此需要立即刷新短期记忆，
    # 后续聊天才能给出准确的补件提示。
    safe_record_action_memory_context(
        auth_context=guarded_context,
        route_name="approval.return",
        request_payload={"ticket_id": ticket_id, **request.model_dump(mode="json")},
        response_payload=response.model_dump(mode="json"),
        submit_result="accepted",
    )
    return response


@router.post("/{ticket_id}/close", response_model=ApprovalWorkflowResponseContract)
def close_expense_route(
    http_request: Request,
    ticket_id: str,
    request: ApprovalCloseRequestContract,
    auth_context: AuthContext = APPROVAL_POLICY_AUTH,
) -> ApprovalWorkflowResponseContract:
    """执行审批归档动作。
    Args:
        ticket_id: 审批单 ID。
        request: 归档请求体。
        auth_context: 鉴权上下文。
    Returns:
        ApprovalWorkflowResponseContract: 归档后的状态结果。
    """
    guarded_context = authorize_secondary_access(
        request=http_request,
        auth_context=auth_context,
        intent="approval.close",
        required_actions=("approval.close", "expense.supplement"),
        target=resolve_approval_policy_target(
            company_id=auth_context.company_id,
            ticket_id=ticket_id,
        ),
    )
    response = close_expense_approval(
        auth_context=guarded_context,
        ticket_id=ticket_id,
        request=request,
    )
    # close 是审批链路的收尾动作，写回短期记忆后，后续追问能稳定读到
    # “已关闭”这一最终状态，而不是残留在上一个待处理节点。
    safe_record_action_memory_context(
        auth_context=guarded_context,
        route_name="approval.close",
        request_payload={"ticket_id": ticket_id, **request.model_dump(mode="json")},
        response_payload=response.model_dump(mode="json"),
        submit_result="accepted",
    )
    return response


@router.get("/{ticket_id}", response_model=ApprovalTicketDetailResponseContract)
def get_expense_approval_route(
    http_request: Request,
    ticket_id: str,
    auth_context: AuthContext = APPROVAL_POLICY_AUTH,
) -> ApprovalTicketDetailResponseContract:
    """查询审批单详情。
    Args:
        ticket_id: 审批单 ID。
        auth_context: 鉴权上下文。
    Returns:
        ApprovalTicketDetailResponseContract: 审批单详情、动作日志、规则命中。
    """
    started_at = perf_counter()
    _log_approval_detail_debug(
        {
            "event_type": "approval.detail.started",
            "ticket_id": ticket_id,
            "company_id": auth_context.company_id,
            "actor_id": auth_context.actor_id,
            "role": auth_context.role.value,
            "channel": auth_context.channel.value,
            "request_id": http_request.headers.get(REQUEST_ID_HEADER),
            "path": http_request.url.path,
        }
    )
    try:
        # 详情首屏读取要避免“鉴权解析查一遍、详情聚合再查一遍”的串行开销。
        # 新查询函数会先加载最小审批快照，再把同一份 PolicyTarget 交回路由层做二次鉴权；
        # 这样鉴权审计仍集中在 authorize_secondary_access，业务详情也能复用已加载数据。
        response = get_expense_approval_detail_for_route(
            auth_context=auth_context,
            ticket_id=ticket_id,
            authorize=lambda target: authorize_secondary_access(
                request=http_request,
                auth_context=auth_context,
                intent="approval.read",
                required_actions=(
                    "task.view_self",
                    "approval.approve",
                    "approval.reject",
                    "approval.return",
                    "approval.close",
                ),
                target=target,
            ),
        )
    except Exception as exc:
        _log_approval_detail_debug(
            {
                "event_type": "approval.detail.failed",
                "ticket_id": ticket_id,
                "company_id": auth_context.company_id,
                "request_id": http_request.headers.get(REQUEST_ID_HEADER),
                "path": http_request.url.path,
                "duration_ms": _elapsed_ms(started_at),
                "error_type": type(exc).__name__,
            }
        )
        raise

    _log_approval_detail_debug(
        {
            "event_type": "approval.detail.finished",
            "ticket_id": ticket_id,
            "company_id": auth_context.company_id,
            "request_id": http_request.headers.get(REQUEST_ID_HEADER),
            "path": http_request.url.path,
            "ticket_status": response.ticket.status,
            "action_log_count": len(response.action_logs),
            "rule_hit_count": len(response.rule_hits),
            "evidence_count": _approval_detail_evidence_count(response),
            "duration_ms": _elapsed_ms(started_at),
        }
    )
    return response


def _log_approval_detail_debug(payload: dict[str, object]) -> None:
    """输出审批详情接口的克制型性能分析日志。"""

    # AI 编辑注释：详情接口性能排查只需要入口/出口两条轻量日志。
    # 不打印 request/response 全量内容，避免把审批金额、原因、附件 OCR 字段等业务信息
    # 扩散到日志；具体 SQL 仍由 sql_debug_logging 的 request_id/path 负责串联。
    logger.debug(
        "this is debug info %s",
        json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str),
    )


def _approval_detail_evidence_count(response: ApprovalTicketDetailResponseContract) -> int:
    workflow_context = response.workflow_context or {}
    evidence_items = workflow_context.get("ocr_evidence_items")
    if isinstance(evidence_items, list):
        return len(evidence_items)
    return 0


def _elapsed_ms(started_at: float) -> int:
    return int((perf_counter() - started_at) * 1000)


@router.websocket("/events")
async def approval_events_route(websocket: WebSocket) -> None:
    """审批实时事件全局连接入口。"""

    if not approval_events_enabled():
        # 后端开关是最后一道保险：即使旧前端缓存、手工脚本或其它端直接连接，
        # 未启用时也不恢复 session、不查询数据库，直接拒绝实时通道。
        await websocket.close(code=4403, reason="approval events disabled")
        return

    session_id = (
        websocket.query_params.get("session_id")
        or websocket.headers.get("X-Keeya-Session-Id")
        or ""
    ).strip()
    if not session_id:
        await websocket.close(code=4401, reason="missing session id")
        return

    try:
        auth_context = resolve_session_auth_context(
            session_id=session_id,
            request_source=RequestSource.PAGE_ACTION,
        )
    except AuthContextError:
        await websocket.close(code=4401, reason="invalid session")
        return

    await websocket.accept()
    await approval_realtime_hub.register_connection(websocket=websocket)
    try:
        while True:
            # 连接只负责承载订阅消息；具体 ticket 权限在 subscribe 时轻量校验。
            raw_message = await websocket.receive_text()
            await _handle_approval_event_message(
                websocket=websocket,
                auth_context=auth_context,
                raw_message=raw_message,
            )
    except WebSocketDisconnect:
        pass
    finally:
        approval_realtime_hub.unregister_connection(websocket=websocket)


async def _handle_approval_event_message(
    *,
    websocket: WebSocket,
    auth_context: AuthContext,
    raw_message: str,
) -> None:
    payload = _parse_websocket_json(raw_message)
    if payload is None:
        await websocket.send_json(
            {
                "event_type": "approval.events.error",
                "reason": "invalid_message",
            }
        )
        return

    message_type = _optional_str(payload.get("type") or payload.get("event_type"))
    ticket_id = _optional_str(payload.get("ticket_id"))
    if message_type == "approval.subscribe":
        await _handle_approval_subscribe(
            websocket=websocket,
            auth_context=auth_context,
            ticket_id=ticket_id,
        )
        return
    if message_type == "approval.unsubscribe":
        if ticket_id is not None:
            await approval_realtime_hub.unsubscribe(
                websocket=websocket,
                company_id=auth_context.company_id,
                ticket_id=ticket_id,
            )
        return
    if message_type == "ping":
        await websocket.send_json({"event_type": "approval.events.pong"})
        return
    await websocket.send_json(
        {
            "event_type": "approval.events.error",
            "reason": "unsupported_message_type",
        }
    )


async def _handle_approval_subscribe(
    *,
    websocket: WebSocket,
    auth_context: AuthContext,
    ticket_id: str | None,
) -> None:
    if ticket_id is None:
        await websocket.send_json(
            {
                "event_type": "approval.events.subscribe_denied",
                "reason": "missing_ticket_id",
            }
        )
        return

    try:
        # 订阅授权只确认当前用户是否能收到事件，不读取 OCR、发票、凭证详情。
        # 详情页首屏仍由 HTTP detail API 负责完整聚合，避免两条链路重复做重查询。
        assert_can_subscribe_approval_events(
            auth_context=auth_context,
            ticket_id=ticket_id,
        )
    except HTTPException as error:
        await websocket.send_json(
            {
                "event_type": "approval.events.subscribe_denied",
                "ticket_id": ticket_id,
                "status_code": error.status_code,
            }
        )
        return

    await approval_realtime_hub.subscribe(
        websocket=websocket,
        company_id=auth_context.company_id,
        ticket_id=ticket_id,
    )


def _parse_websocket_json(raw_message: str) -> dict[str, object] | None:
    try:
        payload = json.loads(raw_message)
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def _optional_str(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


# 旧实现保留为注释：它把 ticket_id 放在 WebSocket 路径里，并在建连前复用
# 完整详情查询做校验，会和首屏 HTTP detail 请求重复读取相同数据。
# 当前实现改为 `/api/approvals/events` 全局连接 + subscribe 轻量授权。
# @router.websocket("/{ticket_id}/events")
# async def approval_events_route(websocket: WebSocket, ticket_id: str) -> None:
#     """审批详情页实时事件订阅。
#
#     - 浏览器 WebSocket 无法像 fetch 一样自定义 `X-Keeya-Session-Id` header；
#     - 因此这里允许从 query 参数 `session_id` 恢复鉴权上下文；
#     - 连接建立前先做和详情页一致的可见性校验，避免越权监听。
#     """
#
#     session_id = (
#         websocket.query_params.get("session_id")
#         or websocket.headers.get("X-Keeya-Session-Id")
#         or ""
#     )
#     if not session_id:
#         await websocket.close(code=4401, reason="missing session id")
#         return
#
#     try:
#         auth_context = resolve_session_auth_context(
#             session_id=session_id,
#             request_source=RequestSource.PAGE_ACTION,
#         )
#     except AuthContextError:
#         await websocket.close(code=4401, reason="invalid session")
#         return
#
#     try:
#         # 连接前先复用审批详情读取校验，确保节点可见范围与详情页一致。
#         get_expense_approval_detail(auth_context=auth_context, ticket_id=ticket_id)
#     except HTTPException as error:
#         if error.status_code == 404:
#             await websocket.close(code=4404, reason="approval ticket not found")
#             return
#         await websocket.close(code=4403, reason="approval ticket access denied")
#         return
#
#     await websocket.accept()
#     await approval_realtime_hub.register(
#         websocket=websocket,
#         company_id=auth_context.company_id,
#         ticket_id=ticket_id,
#     )
#     try:
#         while True:
#             # 当前只需要保持连接并接收客户端心跳；真正业务事件由服务端单向推送。
#             await websocket.receive_text()
#     except WebSocketDisconnect:
#         pass
#     finally:
#         approval_realtime_hub.unregister(
#             websocket=websocket,
#             company_id=auth_context.company_id,
#             ticket_id=ticket_id,
#         )
