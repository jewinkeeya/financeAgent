from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal

from keeya_teams_bot.action_callback_payload import (
    ACTIVE_BINDING_STATUS,
    APPROVAL_ACTIONS,
    DESKTOP_HANDOFF_ACTIONS,
    EMPLOYEE_TEAMS_ACTIONS,
    TASK_ACTION_PAYLOAD_REQUIRED_FIELDS,
    TASK_ACTION_PAYLOAD_SCHEMA,
    action_is_allowed,
    validate_task_action_payload,
)
from keeya_teams_bot.action_callback_result import http_status_for_reason
from keeya_teams_bot.cards import (
    build_teams_action_error_card,
    build_teams_action_handoff_card,
)

__all__ = [
    "TASK_ACTION_PAYLOAD_REQUIRED_FIELDS",
    "TASK_ACTION_PAYLOAD_SCHEMA",
    "TeamsActionBinding",
    "TeamsActionCallbackRequest",
    "TeamsActionCallbackResult",
    "TeamsActionDispatchContext",
    "TeamsActionHandlerResult",
    "handle_teams_action_callback",
]


@dataclass(frozen=True, slots=True)
class TeamsActionBinding:
    company_id: str
    user_id: str
    teams_user_id: str
    conversation_id: str
    role: str
    allowed_actions: frozenset[str]
    data_scope: str
    binding_status: str
    teams_tenant_id: str | None = None
    teams_object_id: str | None = None


@dataclass(frozen=True, slots=True)
class TeamsActionCallbackRequest:
    teams_user_id: str
    conversation_id: str
    payload: Mapping[str, object]
    teams_tenant_id: str | None = None
    teams_object_id: str | None = None


@dataclass(frozen=True, slots=True)
class TeamsActionDispatchContext:
    binding: TeamsActionBinding
    payload: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class TeamsActionHandlerResult:
    status: str
    card: dict[str, object]
    reason_code: str | None = None


@dataclass(frozen=True, slots=True)
class TeamsActionCallbackResult:
    status: Literal[
        "degraded",
        "dispatched",
        "failed",
        "desktop_handoff",
        "unsupported_formal_action",
    ]
    http_status: int
    reason_code: str | None
    card: dict[str, object]


BindingResolver = Callable[[str, str], TeamsActionBinding | None]
EmployeeActionHandler = Callable[[TeamsActionDispatchContext], TeamsActionHandlerResult]
ApprovalActionHandler = Callable[[TeamsActionDispatchContext], TeamsActionHandlerResult]


def _default_approval_action_handler(
    context: TeamsActionDispatchContext,
) -> TeamsActionHandlerResult:
    # 中文说明：默认分发器用延迟导入，避免 module import 阶段形成
    # action_callback -> approval_action_dispatcher -> action_callback 的循环。
    from keeya_api.application.approval_action_dispatcher import (  # noqa: PLC0415
        dispatch_approval_task_action_from_teams,
    )

    return dispatch_approval_task_action_from_teams(context)


def handle_teams_action_callback(
    request: TeamsActionCallbackRequest,
    *,
    binding_resolver: BindingResolver,
    employee_action_handler: EmployeeActionHandler | None = None,
    approval_action_handler: ApprovalActionHandler | None = None,
) -> TeamsActionCallbackResult:
    """处理 SDK-less Teams card callback，并保持业务状态写入外置。

    中文说明：
    - Teams payload 只能作为“提交内容”，不能作为身份、租户或权限真相源；
    - 身份必须由 teams_user_id + conversation_id 通过 resolver 恢复；
    - 本 facade 只允许 employee 轻动作或显式注入的 approval handler 分发；正式财务
      动作返回 handoff，不直接调用 API store 或修改业务状态；
    - http_status 是 SDK-less facade 给未来真实 HTTP endpoint 的稳定透传语义，
      不是当前任务新增的 FastAPI endpoint；
    - 错误卡不回显 raw action token 或原始 payload，避免泄漏一次性凭证。
    """

    binding = binding_resolver(request.teams_user_id, request.conversation_id)
    if binding is None:
        return _error_result(
            reason_code="teams_binding_missing",
            title="Teams identity is not linked",
            body="Open desktop or Personal Tab to link your Teams account before retrying.",
        )

    payload_check = _validate_payload(request.payload)
    if payload_check is not None:
        return payload_check

    binding_error = _validate_binding(request=request, binding=binding)
    if binding_error is not None:
        return binding_error

    action_type = str(request.payload["action_type"])
    if not _is_action_allowed(action_type=action_type, binding=binding):
        return _error_result(
            reason_code="teams_action_permission_denied",
            title="Action is not allowed",
            body="Your current Teams identity is not allowed to perform this action.",
        )

    if action_type in DESKTOP_HANDOFF_ACTIONS:
        return TeamsActionCallbackResult(
            status="desktop_handoff",
            http_status=409,
            reason_code="desktop_handoff",
            card=build_teams_action_handoff_card(
                reason_code="desktop_handoff",
                action_type=action_type,
                title="Open desktop to continue",
                body="This action needs the desktop workspace before any business state changes.",
            ),
        )

    if action_type in APPROVAL_ACTIONS:
        if approval_action_handler is None:
            approval_action_handler = _default_approval_action_handler
        return _dispatch_handler_result(
            approval_action_handler(
                TeamsActionDispatchContext(binding=binding, payload=request.payload)
            )
        )

    if action_type not in EMPLOYEE_TEAMS_ACTIONS:
        return _error_result(
            reason_code="teams_action_unsupported",
            title="Action is not supported",
            body="Open desktop or Personal Tab to process the latest task state.",
        )

    if employee_action_handler is None:
        return _error_result(
            reason_code="teams_action_handler_missing",
            title="Action cannot be completed",
            body="The Teams action handler is not configured for this environment.",
        )

    handler_result = employee_action_handler(
        TeamsActionDispatchContext(binding=binding, payload=request.payload)
    )
    return _dispatch_handler_result(handler_result)


def _validate_payload(payload: Mapping[str, object]) -> TeamsActionCallbackResult | None:
    validation = validate_task_action_payload(payload)
    if validation is None:
        return None
    return _error_result(
        reason_code=validation.reason_code,
        title="Action payload is invalid",
        body="Open the latest task in desktop or Personal Tab before retrying.",
        details=validation.details,
    )


def _validate_binding(
    *,
    request: TeamsActionCallbackRequest,
    binding: TeamsActionBinding,
) -> TeamsActionCallbackResult | None:
    if binding.binding_status != ACTIVE_BINDING_STATUS:
        return _error_result(
            reason_code="teams_binding_inactive",
            title="Teams identity needs review",
            body="This Teams binding is not active. Open desktop or contact an administrator.",
        )

    if request.payload.get("actor_id") != binding.teams_user_id:
        return _error_result(
            reason_code="teams_actor_mismatch",
            title="Action actor does not match",
            body="This card does not match your current Teams identity.",
        )

    tenant_mismatch = (
        request.teams_tenant_id is not None
        and binding.teams_tenant_id is not None
        and request.teams_tenant_id != binding.teams_tenant_id
    )
    object_mismatch = (
        request.teams_object_id is not None
        and binding.teams_object_id is not None
        and request.teams_object_id != binding.teams_object_id
    )
    if tenant_mismatch or object_mismatch:
        return _error_result(
            reason_code="teams_identity_mismatch",
            title="Teams identity changed",
            body="This card does not match the active Teams tenant or object binding.",
        )

    return None


def _is_action_allowed(*, action_type: str, binding: TeamsActionBinding) -> bool:
    """使用 resolver 恢复的 allowed_actions 做最终放行判断。

    中文说明：
    payload 中的 permissions/company/role 不参与判断。aliases 只处理同一动作在
    Task Inbox、OCR 和 Teams 侧可能出现的命名差异，不扩大业务权限范围。
    """

    return action_is_allowed(action_type=action_type, allowed_actions=binding.allowed_actions)


def _error_result(
    *,
    reason_code: str,
    title: str,
    body: str,
    details: dict[str, object] | None = None,
) -> TeamsActionCallbackResult:
    http_status = http_status_for_reason(reason_code)
    return TeamsActionCallbackResult(
        status="degraded",
        http_status=http_status,
        reason_code=reason_code,
        card=build_teams_action_error_card(
            reason_code=reason_code,
            title=title,
            body=body,
            details=details,
        ),
    )


def _dispatch_handler_result(
    handler_result: TeamsActionHandlerResult,
) -> TeamsActionCallbackResult:
    """把注入 handler 的应用层结果折叠为 Teams facade 响应。

    中文说明：
    handler 是唯一允许推进 employee 轻动作或 approval 动作的边界；facade 只负责
    透传 handler 已构造好的安全卡片，并把结构化 reason 映射为稳定 HTTP 等价状态。
    未知/失败 status 一律 fail closed，避免未来 handler 返回新状态时被误判成成功。
    """

    reason_code = handler_result.reason_code
    if reason_code is None and handler_result.status in {"accepted", "succeeded", "success"}:
        return TeamsActionCallbackResult(
            status="dispatched",
            http_status=200,
            reason_code=None,
            card=handler_result.card,
        )
    return TeamsActionCallbackResult(
        status="failed",
        http_status=http_status_for_reason(reason_code),
        reason_code=reason_code or "handler_failed",
        card=handler_result.card,
    )
