from __future__ import annotations

from dataclasses import dataclass

from fastapi import HTTPException

from keeya_api.application.approval import (
    approve_expense_approval,
    reject_expense_approval,
    return_expense_approval_for_supplement,
)
from keeya_api.application.approval_action_dispatcher_router import (
    REQUEST_MORE_INFO_ACTIONS,
    ApprovalActionRequest,
)
from keeya_api.application.approval_action_dispatcher_validator import (
    failed_from_http_error,
    invalid_payload,
)
from keeya_api.application.approval_state_machine import apply_approval_action_transition
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import (
    ApprovalApproveRequestContract,
    ApprovalRejectRequestContract,
    ApprovalReturnRequestContract,
)
from keeya_teams_bot.action_callback import TeamsActionHandlerResult

_ACTION_EVENT_BY_TYPE = {
    "approval.approve": "approve",
    "approval.reject": "reject",
    "approval.request_more_info": "system_override",
    "approval.return": "system_override",
}


@dataclass(frozen=True, slots=True)
class ApprovalActionExecutionResult:
    """审批服务执行结果；failure 非空时调用方必须恢复预占 token。"""

    response: object | None
    failure: TeamsActionHandlerResult | None = None


def execute_approval_action(
    *,
    auth_context: AuthContext,
    request: ApprovalActionRequest,
) -> ApprovalActionExecutionResult:
    """执行真实审批应用服务调用，并在写入前断言本地状态机事件。

    中文说明：
    request_more_info/return 是历史审批服务动作，本地 7x6 矩阵没有同名产品事件。
    这里用 `system_override` 做只读断言，确保所有 dispatcher 写入都经过同一个
    state_machine 入口，但不把该事件暴露为 Teams payload 或持久化业务动作。
    """

    action_event = _ACTION_EVENT_BY_TYPE.get(request.action_type)
    if action_event is None:
        return ApprovalActionExecutionResult(
            response=None,
            failure=invalid_payload(["action_type"]),
        )
    apply_approval_action_transition(
        current_state="APPROVING",
        event=action_event,
        actor_id=auth_context.actor_id,
        channel=str(auth_context.channel.value),
        reason_code=request.action_type,
    )

    try:
        if request.action_type == "approval.approve":
            response = approve_expense_approval(
                auth_context=auth_context,
                ticket_id=request.ticket_id,
                request=ApprovalApproveRequestContract(comment=request.comment),
            )
        elif request.action_type == "approval.reject":
            response = reject_expense_approval(
                auth_context=auth_context,
                ticket_id=request.ticket_id,
                request=ApprovalRejectRequestContract(comment=request.comment),
            )
        elif request.action_type in REQUEST_MORE_INFO_ACTIONS:
            if request.action_type == "approval.request_more_info" and not request.missing_fields:
                return ApprovalActionExecutionResult(
                    response=None,
                    failure=invalid_payload(["resolution_payload.missing_fields"]),
                )
            response = return_expense_approval_for_supplement(
                auth_context=auth_context,
                ticket_id=request.ticket_id,
                request=ApprovalReturnRequestContract(
                    comment=request.comment,
                    missing_fields=request.missing_fields or None,
                ),
            )
        else:
            return ApprovalActionExecutionResult(
                response=None,
                failure=invalid_payload(["action_type"]),
            )
    except HTTPException as error:
        return ApprovalActionExecutionResult(
            response=None,
            failure=failed_from_http_error(
                error=error,
                action_type=request.action_type,
                ticket_id=request.ticket_id,
            ),
        )

    return ApprovalActionExecutionResult(response=response)


__all__ = [
    "ApprovalActionExecutionResult",
    "execute_approval_action",
]
