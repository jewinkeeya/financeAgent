from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

from keeya_api.application.prompt_dispatch_models import AttachmentIntakeContext
from keeya_api.application.verifier.models import VerifierRegressionResult
from keeya_api.infra import prompt_runtime_resolver
from keeya_api.infra.prompt_layers.runtime_evidence import (
    PROMPT_SELECTION_HASH_SCHEMA_VERSION,
    hash_prompt_layers,
)
from keeya_api.infra.prompt_runtime_registry import (
    DEFAULT_PROMPT_RUNTIME_REGISTRY,
    PromptRuntimeRegistry,
    PromptRuntimeToolPolicy,
)
from keeya_api.infra.tool_dispatch_schema import (
    filter_tools_by_allowed_actions,
    get_tools_for_module,
)
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import OcrRuntimeContextContract
from keeya_domain import (
    AppRole,
    Channel,
    DesktopSurface,
    SourceChannel,
    TaskState,
    TeamBotMode,
    VerificationStatus,
)


@dataclass(frozen=True, slots=True)
class PromptSelectionRequest:
    module_hint: str
    intent: str | None
    tool_request: str | None = None
    prompt_id: str | None = None


@dataclass(frozen=True, slots=True)
class DispatchedTools:
    schemas: list[dict[str, object]]
    names: list[str]
    tool_allowlist: list[str]


@dataclass(frozen=True, slots=True)
class MainChatDispatchContext:
    module_hint: str
    prompt_selection_evidence: dict[str, object]
    tools: DispatchedTools


@dataclass(frozen=True, slots=True)
class AutoProcessedOcrTask:
    """主聊天同步推进一次 OCR 后可安全回显的任务摘要。"""

    auto_processing_status: str
    auto_processed: bool
    task_state: str
    verification_status: str
    required_action_type: str | None
    business_ref_type: str | None
    business_ref_id: str | None
    current_job_item_id: str | None
    action_token: str | None
    action_expires_at: str | None
    object_version: str | None
    required_actor_role: str | None
    error_code: str | None


class VerifierRegressionOrchestrator(Protocol):
    def run_regression(
        self,
        *,
        module_hint: str,
        prompt_ref: Mapping[str, object],
        tool_result: Mapping[str, object],
        runtime_context: Mapping[str, object],
    ) -> VerifierRegressionResult:
        """运行只读 Verifier regression，不允许产生业务副作用。"""


def consume_verifier_evidence(
    *,
    module_hint: str,
    prompt_ref: Mapping[str, object],
    tool_result: Mapping[str, object],
    runtime_context: Mapping[str, object],
    orchestrator: VerifierRegressionOrchestrator | None = None,
) -> dict[str, object]:
    """Consume verifier evidence through the shared Main Chat/prompt dispatch entry."""

    # 中文注释：这里是聊天入口和业务 dispatch 共同消费 verifier evidence
    # 的窄口。返回值只包含 verdict/reason_code/provider_error_code 等低敏字段，
    # 不透传工具 payload 或业务原文，避免 evidence 变成业务真相侧路。
    if orchestrator is None:
        from keeya_api.application.verifier.orchestrator import VerifierAgentOrchestrator

        orchestrator = VerifierAgentOrchestrator()
    regression = orchestrator.run_regression(
        module_hint=module_hint,
        prompt_ref=prompt_ref,
        tool_result=tool_result,
        runtime_context=runtime_context,
    )
    degraded = regression.provider_error_code is not None
    return {
        "verdict": regression.verdict.value,
        "reason_codes": list(regression.reason_codes),
        "required_action_type": regression.required_action_type,
        "evidence_links": list(regression.evidence_links),
        "module_hint": regression.module_hint,
        "prompt_id": regression.prompt_id,
        "prompt_version": regression.prompt_version,
        "trigger_reason_code": regression.trigger_reason_code,
        "provider_error_code": regression.provider_error_code,
        "degraded": degraded,
        "human_review_required": degraded or regression.verdict in {
            VerificationStatus.WARN,
            VerificationStatus.FAIL,
        },
    }


def resolve_prompt_runtime(
    module_hint: str,
    role: str,
    channel: str,
    runtime_context: OcrRuntimeContextContract,
    *,
    prompt_id: str | None = None,
    intent: str | None = None,
    tool_request: str | None = None,
    registry: PromptRuntimeRegistry = DEFAULT_PROMPT_RUNTIME_REGISTRY,
    memory_payload: Mapping[str, object] | None = None,
) -> prompt_runtime_resolver.PromptRuntimeResolution:
    # 应用层入口保持薄包装，只负责把调用方参数交给 infra resolver。
    # 这样 API/Teams 后续接入时可以统一处理结构化错误，但本层不加入业务规则。
    return prompt_runtime_resolver.resolve_prompt_runtime(
        module_hint,
        role,
        channel,
        runtime_context,
        prompt_id=prompt_id,
        intent=intent,
        tool_request=tool_request,
        registry=registry,
        memory_payload=memory_payload,
    )


def dispatch_tools(
    module_hint: str | None,
    *,
    tool_policy: PromptRuntimeToolPolicy | None = None,
) -> DispatchedTools:
    # 中文注释：tool schema 的 source of truth 仍是 infra/tool_dispatch_schema.py。
    # 本层只做只读过滤：当 resolver 已选中 L7 policy 时，按 L7 allowlist 收窄实际
    # 注入的 schema；无明确 module_hint 时走 general 空工具集，避免从聊天文本猜测。
    normalized_module = (module_hint or "general").strip() or "general"
    all_schemas = get_tools_for_module(normalized_module)
    if tool_policy is None:
        schemas = [dict(tool_schema) for tool_schema in all_schemas]
        names = [str(tool_schema["name"]) for tool_schema in schemas]
        return DispatchedTools(
            schemas=schemas,
            names=names,
            tool_allowlist=names,
        )

    schema_by_name = {str(tool_schema["name"]): tool_schema for tool_schema in all_schemas}
    missing = [
        function_name
        for function_name in tool_policy.allowed_functions
        if function_name not in schema_by_name
    ]
    if missing:
        raise ValueError(
            "tool schema and L7 allowlist mismatch: "
            + ",".join(sorted(missing))
        )
    schemas = [
        dict(schema_by_name[function_name])
        for function_name in tool_policy.allowed_functions
    ]
    names = [str(tool_schema["name"]) for tool_schema in schemas]
    return DispatchedTools(
        schemas=schemas,
        names=names,
        tool_allowlist=list(tool_policy.allowed_functions),
    )


def dispatch_provider_tools(
    module_hint: str | None,
    *,
    auth_context: AuthContext,
    registry: PromptRuntimeRegistry = DEFAULT_PROMPT_RUNTIME_REGISTRY,
) -> DispatchedTools:
    # 中文注释：provider 普通聊天没有显式 intent/tool_request selector，不能把
    # 整个 module schema 直接暴露给模型。只有注册表中唯一 L7 policy 的模块才可
    # 注入对应 allowlist；多 policy 或未注册模块一律回落为空工具集。
    #
    # 第二层门禁：L7 allowlist 选出的工具还要按当前 runtime 的 allowed_actions
    # 做确定性收窄。工具到所需权限的映射在 tool_dispatch_schema 中维护；
    # 缺失 required action 的工具不会被注入，也不会在聊天上下文中暴露给模型。
    normalized_module = (module_hint or "general").strip() or "general"
    registration = registry.resolve_or_none(normalized_module)
    if registration is None or len(registration.tool_policies) != 1:
        return DispatchedTools(schemas=[], names=[], tool_allowlist=[])
    tool_policy = registration.tool_policies[0]
    runtime_context = _runtime_context_from_auth_context(
        auth_context,
        module_hint=registration.module_hint,
    )
    resolution = resolve_prompt_runtime(
        registration.module_hint,
        runtime_context.role,
        runtime_context.channel.value,
        runtime_context,
        prompt_id=tool_policy.prompt_id,
        registry=registry,
    )
    if not resolution.ok:
        return DispatchedTools(schemas=[], names=[], tool_allowlist=[])
    dispatched = dispatch_tools(
        registration.module_hint,
        tool_policy=tool_policy,
    )
    allowed_actions = list(auth_context.allowed_actions)
    filtered_schemas = filter_tools_by_allowed_actions(
        dispatched.schemas,
        allowed_actions=allowed_actions,
    )
    filtered_names = [str(tool["name"]) for tool in filtered_schemas]
    return DispatchedTools(
        schemas=filtered_schemas,
        names=filtered_names,
        tool_allowlist=filtered_names,
    )


def build_main_chat_dispatch_context(
    *,
    auth_context: AuthContext,
    request_payload: Mapping[str, object],
) -> MainChatDispatchContext:
    # 中文注释：普通主聊天 provider 路径也必须走 prompt_dispatch 的共享入口。
    # 缺失 module_hint 时固定为 general，general 没有业务写工具；同时把
    # verifier evidence 作为低敏 prompt selection evidence 的一部分返回。
    module_hint = extract_module_hint(request_payload) or "general"
    prompt_selection_evidence = build_main_chat_prompt_selection_evidence(
        auth_context=auth_context,
        request=PromptSelectionRequest(
            module_hint=module_hint,
            intent="chat",
            tool_request=None,
        ),
    )
    return MainChatDispatchContext(
        module_hint=module_hint,
        prompt_selection_evidence=prompt_selection_evidence,
        tools=dispatch_provider_tools(module_hint, auth_context=auth_context),
    )


def build_main_chat_prompt_selection_evidence(
    *,
    auth_context: AuthContext,
    request: PromptSelectionRequest,
) -> dict[str, object]:
    # Main Chat 只需要 prompt selection 诊断链，不能把完整 prompt 或用户自由文本
    # 当作业务事实。OCR/upload 属于 ingestion 专用 runtime，本任务只返回 module
    # handoff 证据，不注册或调用非 OCR resolver。
    if request.intent == "upload":
        tools_injected = _tool_names_for_module("ocr")
        return {
            "status": "handoff",
            "module_hint": "ocr",
            "role": _prompt_role_from_app_role(auth_context.role),
            "channel": auth_context.channel.value,
            "intent": request.intent,
            "tool_request": request.tool_request,
            "prompt_id": None,
            "prompt_version": None,
            "layer_order": [],
            "layer_hash": None,
            "content_hash": None,
            "hash_schema_version": PROMPT_SELECTION_HASH_SCHEMA_VERSION,
            "tool_policy": None,
            "tool_allowlist": tools_injected,
            "tools_injected": tools_injected,
            "verifier_evidence": _selection_verifier_evidence(
                module_hint="ocr",
                prompt_id=None,
                prompt_version=None,
                tool_request=request.tool_request,
                runtime_context={
                    "company_id": auth_context.company_id,
                    "source_channel": auth_context.channel.value,
                },
            ),
            "reason_code": "ocr_runtime_separate",
        }
    runtime_context = _runtime_context_from_auth_context(
        auth_context,
        module_hint=request.module_hint,
    )
    return build_prompt_selection_evidence(
        module_hint=request.module_hint,
        role=runtime_context.role,
        channel=runtime_context.channel.value,
        runtime_context=runtime_context,
        prompt_id=request.prompt_id,
        intent=request.intent,
        tool_request=request.tool_request,
    )


def build_prompt_selection_evidence(
    module_hint: str,
    role: str,
    channel: str,
    runtime_context: OcrRuntimeContextContract,
    *,
    prompt_id: str | None = None,
    intent: str | None = None,
    tool_request: str | None = None,
    registry: PromptRuntimeRegistry = DEFAULT_PROMPT_RUNTIME_REGISTRY,
    memory_payload: Mapping[str, object] | None = None,
) -> dict[str, object]:
    # 这个 helper 是 Copilot/Main Chat 的选择证据收口点：成功时只返回
    # prompt_id、layer hash、层顺序与 L7 摘要；失败时返回稳定 reason_code。它不
    # 返回 assembled_prompt/prompt_body，也不执行任何 Tool。
    tools_injected = _tools_injected_for_selection(module_hint=module_hint, intent=intent)
    resolution = resolve_prompt_runtime(
        module_hint,
        role,
        channel,
        runtime_context,
        prompt_id=prompt_id,
        intent=intent,
        tool_request=tool_request,
        registry=registry,
        memory_payload=memory_payload,
    )
    if not resolution.ok or resolution.prompt_runtime is None:
        error = resolution.error
        return {
            "status": "rejected",
            "prompt_id": None,
            "prompt_version": None,
            "module_hint": module_hint,
            "role": role,
            "channel": channel,
            "layer_order": [],
            "layer_hash": None,
            "content_hash": None,
            "hash_schema_version": PROMPT_SELECTION_HASH_SCHEMA_VERSION,
            "tool_policy": None,
            "tool_allowlist": tools_injected,
            "selection_basis": {
                "intent": intent,
                "tool_request": tool_request,
                "module_hint": module_hint,
                "reason_code": error.code if error is not None else "unknown_error",
            },
            "tools_injected": tools_injected,
            "verifier_evidence": _selection_verifier_evidence(
                module_hint=module_hint,
                prompt_id=None,
                prompt_version=None,
                tool_request=tool_request,
                runtime_context={
                    "company_id": runtime_context.company_id,
                    "source_channel": runtime_context.source_channel.value,
                },
            ),
            "reason_code": error.code if error is not None else "unknown_error",
            "intent": intent,
            "tool_request": tool_request,
        }
    selection_basis = resolution.selection_basis
    assert resolution.prompt_runtime is not None
    dispatched_tools = dispatch_tools(module_hint, tool_policy=resolution.tool_policy)
    layer_hash = hash_prompt_layers(resolution.prompt_runtime.layers)
    return {
        "status": "selected",
        "prompt_id": resolution.prompt_runtime.prompt_id,
        "prompt_version": resolution.prompt_runtime.prompt_version,
        "module_hint": module_hint,
        "role": role,
        "channel": channel,
        "layer_order": [
            layer_name
            for layer_name in resolution.prompt_runtime.layers
            if layer_name != "prompt_body"
        ],
        "layer_hash": layer_hash,
        "content_hash": layer_hash,
        "hash_schema_version": PROMPT_SELECTION_HASH_SCHEMA_VERSION,
        "tool_policy": _tool_policy_summary(resolution.tool_policy),
        "tool_allowlist": dispatched_tools.tool_allowlist,
        "tools_injected": dispatched_tools.names,
        "selection_basis": {
            "intent": selection_basis.intent if selection_basis is not None else intent,
            "tool_request": (
                selection_basis.tool_request
                if selection_basis is not None
                else tool_request
            ),
            "module_hint": module_hint,
            "reason_code": (
                selection_basis.reason_code
                if selection_basis is not None
                else "prompt_id_explicit"
            ),
        },
        "verifier_evidence": _selection_verifier_evidence(
            module_hint=module_hint,
            prompt_id=resolution.prompt_runtime.prompt_id,
            prompt_version=resolution.prompt_runtime.prompt_version,
            tool_request=tool_request,
            runtime_context={
                "company_id": runtime_context.company_id,
                "source_channel": runtime_context.source_channel.value,
            },
        ),
    }


def _selection_verifier_evidence(
    *,
    module_hint: str,
    prompt_id: str | None,
    prompt_version: str | None,
    tool_request: str | None,
    runtime_context: Mapping[str, object],
) -> dict[str, object]:
    return consume_verifier_evidence(
        module_hint=module_hint,
        prompt_ref={
            "prompt_id": prompt_id,
            "prompt_version": prompt_version,
        },
        tool_result={
            "operation": tool_request,
            "verdict": "PASS",
            "reason_codes": ["prompt_selection_evidence_only"],
            "evidence_links": [],
        },
        runtime_context=runtime_context,
    )


def _tools_injected_for_selection(*, module_hint: str, intent: str | None) -> list[str]:
    # 中文注释：forecast intent 即使调用方误带 analysis module/tool_request，也必须在
    # evidence 层显示空 tool 注入，和 resolver 的 forecast_gateway_required 保持一致。
    if intent is not None and intent.strip().lower() == "forecast":
        return _tool_names_for_module("forecast")
    return _tool_names_for_module(module_hint)


def _tool_names_for_module(module_hint: str) -> list[str]:
    return dispatch_tools(module_hint).names


def _runtime_context_from_auth_context(
    auth_context: AuthContext,
    *,
    module_hint: str,
) -> OcrRuntimeContextContract:
    # 这里把正式 AuthContext 投影成 prompt runtime 所需的最小结构化上下文。
    # 不读取页面自由文本、不推断业务状态；任务/Verification 缺省保持 pending，
    # 防止 Main Chat 把入口层证据误说成业务执行成功。
    prompt_role = _prompt_role_from_app_role(auth_context.role)
    channel = auth_context.channel
    is_desktop = channel is Channel.DESKTOP
    return OcrRuntimeContextContract(
        actor_id=auth_context.actor_id,
        company_id=auth_context.company_id,
        role=prompt_role,
        channel=channel,
        source_channel=SourceChannel(channel.value),
        locale="fr-FR",
        module_hint=module_hint,
        desktop_surface=DesktopSurface.REPORT_CENTER if is_desktop else None,
        team_bot_mode=TeamBotMode.CHAT_REPLY if channel is Channel.TEAM_BOT else None,
        surface=DesktopSurface.REPORT_CENTER.value if is_desktop else None,
        mode=TeamBotMode.CHAT_REPLY.value if channel is Channel.TEAM_BOT else None,
        task_state=TaskState.PENDING,
        verification_status=VerificationStatus.PENDING,
        requires_user_action_type=None,
        allowed_actions=list(auth_context.allowed_actions),
    )


def _prompt_role_from_app_role(role: AppRole) -> str:
    if role is AppRole.DEPARTMENT_HEAD:
        return "department_head"
    if role is AppRole.FINANCE:
        return "finance"
    if role is AppRole.OWNER:
        return "owner"
    if role is AppRole.EMPLOYEE:
        return "employee"
    return role.value


def _tool_policy_summary(
    tool_policy: PromptRuntimeToolPolicy | None,
) -> dict[str, object] | None:
    if tool_policy is None:
        return None
    prompt_id = tool_policy.prompt_id
    route_kind = tool_policy.route_kind
    allowed_functions = list(tool_policy.allowed_functions)
    return {
        "prompt_id": prompt_id,
        "route_kind": route_kind,
        "allowed_functions": allowed_functions,
        "default_deny": True,
    }


from keeya_api.application.prompt_dispatch_intake import (  # noqa: E402
    extract_attachment_intake_context,
    extract_latest_user_content,
    extract_latest_user_message,
    extract_module_hint,
    normalize_message_content,
)

__all__ = (
    "AttachmentIntakeContext",
    "AutoProcessedOcrTask",
    "DispatchedTools",
    "MainChatDispatchContext",
    "PromptSelectionRequest",
    "build_main_chat_dispatch_context",
    "build_main_chat_prompt_selection_evidence",
    "build_prompt_selection_evidence",
    "consume_verifier_evidence",
    "dispatch_provider_tools",
    "dispatch_tools",
    "extract_attachment_intake_context",
    "extract_latest_user_content",
    "extract_latest_user_message",
    "extract_module_hint",
    "normalize_message_content",
    "resolve_prompt_runtime",
)
