from __future__ import annotations

from keeya_api.application.approval_action_dispatcher_auth import (
    build_auth_context as _build_auth_context,
)
from keeya_api.application.approval_action_dispatcher_executor import execute_approval_action
from keeya_api.application.approval_action_dispatcher_router import (
    ApprovalActionRequest,
    parse_approval_action_request,
)
from keeya_api.application.approval_action_dispatcher_router import (
    is_owner_request_more_info_forbidden as _is_owner_request_more_info_forbidden,
)
from keeya_api.application.approval_action_dispatcher_token_store import (
    finalize_approval_action_token as _finalize_approval_action_token,
)
from keeya_api.application.approval_action_dispatcher_token_store import (
    reserve_approval_action_token as _reserve_approval_action_token,
)
from keeya_api.application.approval_action_dispatcher_token_store import (
    restore_approval_action_token as _restore_approval_action_token,
)
from keeya_api.application.approval_action_dispatcher_validator import (
    current_action_token_failure_reason as _current_action_token_failure_reason,
)
from keeya_api.application.approval_action_dispatcher_validator import (
    token_failure_reason as _token_failure_reason,
)
from keeya_api.application.approval_action_dispatcher_validator import (
    validate_action_token_payload as _validate_action_token_payload,
)
from keeya_teams_bot.action_callback import (
    TeamsActionDispatchContext,
    TeamsActionHandlerResult,
)


def dispatch_approval_task_action_from_teams(
    context: TeamsActionDispatchContext,
) -> TeamsActionHandlerResult:
    """把 Teams card approval action 分发到审批应用服务。

    中文说明：
    Teams payload 不可信，只能提供动作参数。company/user/role/permission/channel
    必须从 `TeamsActionBinding` 恢复后构造 `AuthContext`；审批状态推进仍复用
    `approval.py` 的应用服务和 skill 状态机，避免 Teams callback 形成第二套状态路径。
    """

    parsed_request = parse_approval_action_request(context.payload)
    if isinstance(parsed_request, TeamsActionHandlerResult):
        return parsed_request
    if _is_owner_request_more_info_forbidden(
        action_type=parsed_request.action_type,
        actor_role=context.binding.role,
    ):
        return _token_failure_reason("actor_role_forbidden")

    token_failure = _validate_action_token_payload(
        actor_user_id=context.binding.user_id,
        company_id=context.binding.company_id,
        payload=context.payload,
        ticket_id=parsed_request.ticket_id,
    )
    if token_failure is not None:
        return token_failure

    reserved_token = _reserve_approval_action_token(
        actor_user_id=context.binding.user_id,
        company_id=context.binding.company_id,
        payload=context.payload,
    )
    if reserved_token is None:
        return _token_failure_reason(
            _current_action_token_failure_reason(
                actor_user_id=context.binding.user_id,
                company_id=context.binding.company_id,
                payload=context.payload,
                ticket_id=parsed_request.ticket_id,
            )
            or "replay_rejected"
        )

    auth_context = _build_auth_context(context)
    execution = execute_approval_action(auth_context=auth_context, request=parsed_request)
    if execution.failure is not None:
        _restore_approval_action_token(reserved_token)
        return execution.failure
    response = execution.response
    if response is None:
        _restore_approval_action_token(reserved_token)
        return _token_failure_reason("approval_action_conflict")

    _finalize_approval_action_token(
        reserved_token,
        actor_user_id=context.binding.user_id,
        payload=context.payload,
    )
    return TeamsActionHandlerResult(
        status="accepted",
        reason_code=None,
        card={
            "type": "approval_action_updated",
            "action_type": parsed_request.action_type,
            "ticket_id": response.ticket.id,
            "ticket_status": response.ticket.status,
            "message": response.message,
        },
    )


__all__ = [
    "ApprovalActionRequest",
    "dispatch_approval_task_action_from_teams",
]
