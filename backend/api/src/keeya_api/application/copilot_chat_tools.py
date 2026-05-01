"""Main Chat tool execution helpers.

这个模块把 Main Chat provider 触发的 `tool_use` 收敛成统一执行入口：
1. 复用正式 dispatcher，不在聊天链路复制业务逻辑；
2. 把 AuthContext 投影成最小 SkillContext，继续沿用 company/actor 权限边界；
3. 返回结构化结果，供 provider 的 `tool_result` 与 SSE 事件共用。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from keeya_api.application.approval_intake_routing import (
    APPROVAL_INTAKE_MODULE_HINT,
    PREPARE_APPROVAL_SUBMISSION_CARD_TOOL,
    local_tool_result,
    prepare_approval_submission_card,
)
from keeya_api.application.prompt_dispatch import (
    dispatch_provider_tools,
    extract_module_hint,
)
from keeya_api.infra.tool_dispatch_schema import TOOL_REQUIRED_ACTIONS
from keeya_api.tool_runtime.dispatcher import dispatch_tool_call
from keeya_contracts.auth import AuthContext
from keeya_skills.context import SkillContext

MainChatToolExecutor = Callable[[str, Mapping[str, object]], dict[str, object]]


def build_main_chat_tool_executor(
    *,
    auth_context: AuthContext,
    request_payload: Mapping[str, object],
) -> MainChatToolExecutor:
    """构造 Main Chat 的本地 tool executor。"""

    locale = _resolve_request_locale(request_payload)
    module_hint = extract_module_hint(request_payload) or "general"
    active_tools = dispatch_provider_tools(module_hint, auth_context=auth_context)
    allowed_functions = set(active_tools.names)
    skill_context = SkillContext(
        company_id=auth_context.company_id,
        role=auth_context.role.value,
        channel=auth_context.channel.value,
        locale=locale,
        metadata={
            "actor_id": auth_context.actor_id,
            "actor_type": auth_context.actor_type.value,
            "user_id": auth_context.user_id,
            "session_id": str(auth_context.session_id),
            "request_source": auth_context.request_source.value,
            "allowed_actions": list(auth_context.allowed_actions),
        },
    )

    def execute(function_name: str, arguments: Mapping[str, object]) -> dict[str, object]:
        """执行单次本地 tool 调用并返回统一结构。"""

        if function_name not in allowed_functions:
            return _disallowed_tool_result(
                module_hint=module_hint,
                function_name=function_name,
                allowed_functions=active_tools.names,
            )
        required_action = TOOL_REQUIRED_ACTIONS.get(function_name)
        caller_allowed_actions = _read_allowed_actions(skill_context.metadata)
        if required_action is not None and required_action not in caller_allowed_actions:
            return _missing_required_action_result(
                function_name=function_name,
                required_action=required_action,
                allowed_actions=list(caller_allowed_actions),
            )
        if (
            module_hint.strip().lower() == APPROVAL_INTAKE_MODULE_HINT
            and function_name == PREPARE_APPROVAL_SUBMISSION_CARD_TOOL
        ):
            # 中文注释：审批准备是 Main Chat 本地 adapter，不进入 skills
            # dispatcher，避免复用正式审批决策工具或引入提交/付款副作用。
            return local_tool_result(
                action=function_name,
                payload=prepare_approval_submission_card(
                    auth_context=auth_context,
                    request_payload=request_payload,
                    arguments=arguments,
                ),
            )

        skill_result = dispatch_tool_call(
            function_name,
            skill_context,
            arguments,
        )
        # 中文注释：`payload` 保持原样嵌套，避免不同 skill 的顶层字段互相覆盖；
        # provider 和 SSE 只消费这个统一外壳，不需要理解每个业务 payload 的细节。
        return {
            "status": skill_result.status,
            "skill": skill_result.skill,
            "action": skill_result.action,
            "payload": dict(skill_result.payload),
        }

    return execute


def _disallowed_tool_result(
    *,
    module_hint: str,
    function_name: str,
    allowed_functions: list[str],
) -> dict[str, object]:
    normalized_module = module_hint.strip().lower() or "general"
    return {
        "status": "rejected",
        "skill": normalized_module,
        "action": function_name,
        "payload": {
            "reason_code": "main_chat_tool_not_allowed",
            "allowed_functions": list(allowed_functions),
        },
    }


def _missing_required_action_result(
    *,
    function_name: str,
    required_action: str,
    allowed_actions: list[str],
) -> dict[str, object]:
    """工具虽在 L7 候选集中，但调用方缺少对应的权限动作。"""
    return {
        "status": "rejected",
        "skill": "main_chat_tool_executor",
        "action": function_name,
        "payload": {
            "reason_code": "missing_required_action",
            "required_action": required_action,
            "allowed_actions": allowed_actions,
        },
    }


def _read_allowed_actions(metadata: Mapping[str, object]) -> tuple[str, ...]:
    raw = metadata.get("allowed_actions")
    if isinstance(raw, list):
        return tuple(str(action) for action in raw if isinstance(action, str) and action.strip())
    return ()


def _resolve_request_locale(request_payload: Mapping[str, object]) -> str:
    """尽量从结构化请求里恢复 locale，缺失时回落默认值。"""

    for candidate in (
        request_payload.get("locale"),
        _mapping_string(request_payload.get("forwardedProps"), "locale"),
        _mapping_string(request_payload.get("state"), "locale"),
    ):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return "fr-FR"


def _mapping_string(payload: object, key: str) -> str | None:
    if not isinstance(payload, Mapping):
        return None
    value = payload.get(key)
    return value if isinstance(value, str) else None
