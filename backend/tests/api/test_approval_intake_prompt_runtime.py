"""Approval intake prompt/runtime 隔离测试。"""

from __future__ import annotations

from keeya_api.application.prompt_dispatch import (
    dispatch_provider_tools,
    dispatch_tools,
)
from keeya_api.auth.policy import parse_session_identifier
from keeya_api.infra.prompt_runtime_registry import DEFAULT_PROMPT_RUNTIME_REGISTRY
from keeya_api.infra.prompt_runtime_resolver import resolve_prompt_runtime
from keeya_api.infra.tool_dispatch_schema import TOOL_REQUIRED_ACTIONS
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import OcrRuntimeContextContract
from keeya_domain import (
    ActorType,
    AppRole,
    Channel,
    DataScope,
    DesktopSurface,
    LlmViewScope,
    MaskingPolicy,
    RequestSource,
    SourceChannel,
    TaskState,
    TeamBotMode,
    VerificationStatus,
)

FORBIDDEN_APPROVAL_INTAKE_TOOLS = {
    "approve_request",
    "reject_request",
    "return_for_supplement",
    "submit_expense",
    "submit_external_service_purchase",
    "payment_execute",
    "execute_payment",
    "payment_receipt",
    "close_approval",
}

_REQUEST_SOURCE_BY_CHANNEL = {
    Channel.DESKTOP: RequestSource.CHAT,
    Channel.TEAM_BOT: RequestSource.BOT_CARD,
    Channel.SHARE: RequestSource.PAGE_ACTION,
    Channel.SYSTEM: RequestSource.SCHEDULER,
}


def _runtime_context(
    *,
    module_hint: str = "approval_intake",
    role: str = "finance",
    channel: Channel = Channel.DESKTOP,
) -> OcrRuntimeContextContract:
    is_desktop = channel is Channel.DESKTOP
    is_team_bot = channel is Channel.TEAM_BOT
    return OcrRuntimeContextContract(
        actor_id=f"user_{role}_1",
        company_id="company_demo",
        role=role,
        channel=channel,
        source_channel=SourceChannel(channel.value),
        locale="fr-FR",
        module_hint=module_hint,
        # 中文注释：approval_intake 的准入不应由 channel 决定，但 runtime context
        # 仍要保留 channel 自身的展示/记录字段。这里按真实 channel 填充，不把
        # share/system 伪装成 team_bot，也不把非 desktop 入口强行塞 desktop_surface。
        desktop_surface=DesktopSurface.REPORT_CENTER if is_desktop else None,
        team_bot_mode=TeamBotMode.CHAT_REPLY if is_team_bot else None,
        surface=DesktopSurface.REPORT_CENTER.value if is_desktop else None,
        mode=TeamBotMode.CHAT_REPLY.value if is_team_bot else None,
        task_state=TaskState.PENDING,
        verification_status=VerificationStatus.PENDING,
        requires_user_action_type=None,
        allowed_actions=["task.view_self", "expense.submit"],
    )


def _auth_context(*, channel: Channel = Channel.DESKTOP) -> AuthContext:
    return AuthContext(
        user_id="user_finance_1",
        actor_id="user_finance_1",
        actor_type=ActorType.USER,
        company_id="company_demo",
        role=AppRole.FINANCE,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=["task.view_self", "expense.submit"],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.PARTIAL_MASK,
        channel=channel,
        session_id=parse_session_identifier(
            f"local:{channel.value}:finance-session",
            channel,
        ),
        request_source=_REQUEST_SOURCE_BY_CHANNEL[channel],
        share_scope=None,
    )


def test_approval_intake_registry_and_schema_are_isolated() -> None:
    assert "approval_intake" in DEFAULT_PROMPT_RUNTIME_REGISTRY.module_hints

    tools = dispatch_tools("approval_intake")

    assert tools.names == ["prepare_approval_submission_card"]
    assert tools.tool_allowlist == ["prepare_approval_submission_card"]
    assert FORBIDDEN_APPROVAL_INTAKE_TOOLS.isdisjoint(set(tools.names))


def test_approval_intake_prompt_resolves_supported_roles_with_expense_submit_context() -> None:
    # 中文注释：审批准备卡的准入只应该由角色/allowed_actions 决定；
    # channel 只保留给展示差异、线程隔离和记录用途，不能再作为 unsupported_context 门槛。
    for channel in Channel:
        for role in ("employee", "department_head", "finance", "owner"):
            result = resolve_prompt_runtime(
                "approval_intake",
                role,
                channel.value,
                _runtime_context(role=role, channel=channel),
                prompt_id="approval_intake.prepare_approval_submission_card",
            )
            assert result.ok is True
            assert result.prompt_runtime is not None
            assert (
                result.prompt_runtime.prompt_id
                == "approval_intake.prepare_approval_submission_card"
            )
            assert result.tool_policy is not None
            assert result.tool_policy.allowed_functions == (
                "prepare_approval_submission_card",
            )


def test_approval_intake_provider_tools_do_not_reuse_approval_decision_policy() -> None:
    decision_tools = dispatch_tools("approvals")

    for channel in Channel:
        intake_tools = dispatch_provider_tools(
            "approval_intake",
            auth_context=_auth_context(channel=channel),
        )
        assert intake_tools.names == ["prepare_approval_submission_card"]
        assert FORBIDDEN_APPROVAL_INTAKE_TOOLS.isdisjoint(set(intake_tools.names))
    assert decision_tools.names == [
        "approve_request",
        "reject_request",
        "return_for_supplement",
    ]


def test_provider_tools_require_allowed_action_before_injection() -> None:
    finance_auth = AuthContext(
        user_id="user_finance_1",
        actor_id="user_finance_1",
        actor_type=ActorType.USER,
        company_id="company_demo",
        role=AppRole.FINANCE,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=["task.view_self", "analysis.query", "report.generate"],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.PARTIAL_MASK,
        channel=Channel.DESKTOP,
        session_id=parse_session_identifier("desktop:finance:session_1", Channel.DESKTOP),
        request_source=RequestSource.CHAT,
        share_scope=None,
    )
    tools = dispatch_provider_tools("analysis", auth_context=finance_auth)
    parsed_names = {tool["name"] for tool in tools.schemas}
    assert "nl_query" in parsed_names

    finance_no_action = AuthContext(
        user_id="user_finance_1",
        actor_id="user_finance_1",
        actor_type=ActorType.USER,
        company_id="company_demo",
        role=AppRole.FINANCE,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=["task.view_self", "report.generate"],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.PARTIAL_MASK,
        channel=Channel.DESKTOP,
        session_id=parse_session_identifier("desktop:finance:session_2", Channel.DESKTOP),
        request_source=RequestSource.CHAT,
        share_scope=None,
    )
    tools_no_action = dispatch_provider_tools("analysis", auth_context=finance_no_action)
    parsed_names_no = {tool["name"] for tool in tools_no_action.schemas}
    assert "nl_query" not in parsed_names_no


def test_provider_tools_empty_allowed_actions_returns_no_tools() -> None:
    auth = _auth_context(channel=Channel.DESKTOP)
    auth.allowed_actions = []
    tools = dispatch_provider_tools("approval_intake", auth_context=auth)
    assert tools.schemas == []
    assert tools.names == []


def test_tool_required_actions_mapping_covers_all_registered_tools() -> None:
    for module_hint in ("ocr", "reconciliation", "reporting", "analysis", "approvals", "approval_intake"):
        tools = dispatch_tools(module_hint)
        for tool in tools.schemas:
            tool_name = str(tool["name"])
            assert tool_name in TOOL_REQUIRED_ACTIONS, (
                f"Tool {tool_name!r} in module {module_hint!r} is missing required action mapping"
            )
