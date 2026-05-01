from __future__ import annotations

from keeya_api.infra.prompt_runtime_registry import PromptRuntimeToolPolicy
from keeya_skills.base import UnknownFunctionError
from keeya_skills.registry import get_function_handler, list_functions

_DEFAULT_L7_TOOL_POLICY = "\n".join(
    (
        "L7 Tool Policy",
        "policy_scope=必须调用 Tool / 可直接回答 / 先追问再调用",
        "clarification_limit=每次请求最多 1 个澄清问题。",
        "default_deny=未列入 allowed_functions 的 function 不得注入或调用。",
    )
)
_LOCAL_RUNTIME_FUNCTIONS = frozenset({"prepare_approval_submission_card"})


class ToolPolicyMismatch(ValueError):
    pass


def build_l7_tool_policy_layer(
    tool_policy: PromptRuntimeToolPolicy,
    *,
    template: str | None = None,
) -> str:
    """Build the non-OCR L7 tool policy after registry validation."""

    # L7 只声明路由边界，不执行工具。白名单必须能在 keeya_skills registry
    # 中解析，否则 fail closed，避免 prompt 声称可调用不存在或未实现的 function。
    _validate_tool_policy(tool_policy)
    policy_template = template.strip() if template and template.strip() else _DEFAULT_L7_TOOL_POLICY
    return "\n".join(
        (
            policy_template,
            f"prompt_id={tool_policy.prompt_id}",
            f"route_kind={tool_policy.route_kind}",
            "registered_functions=" + ",".join(_registered_function_names()),
            "allowed_functions=" + ",".join(tool_policy.allowed_functions),
            "disabled_functions=" + ",".join(tool_policy.disabled_functions),
        )
    )


def _registered_function_names() -> tuple[str, ...]:
    return tuple(sorted(set(list_functions()).union(_LOCAL_RUNTIME_FUNCTIONS)))


def _validate_tool_policy(tool_policy: PromptRuntimeToolPolicy) -> None:
    registered_functions = set(_registered_function_names())
    allowed_functions = set(tool_policy.allowed_functions)
    disabled_functions = set(tool_policy.disabled_functions)

    for function_name in tool_policy.allowed_functions:
        if function_name not in registered_functions:
            raise ToolPolicyMismatch(f"unknown allowed function: {function_name}")
        if function_name in _LOCAL_RUNTIME_FUNCTIONS:
            # 中文注释：Main Chat 本地 adapter 由 copilot_chat_tools 执行，
            # 不注册到 keeya_skills，避免与正式审批 skill 的决策工具混淆。
            continue
        try:
            get_function_handler(function_name)
        except UnknownFunctionError as exc:
            raise ToolPolicyMismatch(f"unknown allowed function: {function_name}") from exc

    overlap = allowed_functions.intersection(disabled_functions)
    if overlap:
        raise ToolPolicyMismatch(
            "allowed function is also disabled: " + ",".join(sorted(overlap))
        )
