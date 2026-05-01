from __future__ import annotations

from keeya_contracts.auth import AuthContext, SessionIdentifierContract
from keeya_domain import (
    ActorType,
    AppRole,
    Channel,
    DataScope,
    LlmViewScope,
    MaskingPolicy,
    RequestSource,
)
from keeya_teams_bot.action_callback import TeamsActionDispatchContext


def build_auth_context(context: TeamsActionDispatchContext) -> AuthContext:
    """从 Teams binding 恢复审批应用服务需要的 AuthContext。"""

    binding = context.binding
    role = role_from_binding(binding.role)
    return AuthContext(
        user_id=binding.user_id,
        actor_id=binding.user_id,
        actor_type=ActorType.USER,
        company_id=binding.company_id,
        role=role,
        data_scope=data_scope_from_binding(binding.data_scope),
        allowed_actions=sorted(binding.allowed_actions) or ["approval.read"],
        llm_view_scope=LlmViewScope.APPROVAL_CONTEXT,
        masking_policy=MaskingPolicy.PARTIAL_MASK,
        channel=Channel.TEAM_BOT,
        session_id=SessionIdentifierContract(
            raw=f"teams:card:{binding.conversation_id}",
            namespace="teams",
            channel=Channel.TEAM_BOT,
            subject=binding.user_id,
            opaque_id=binding.conversation_id,
        ),
        request_source=RequestSource.BOT_CARD,
        is_current_node_actor=True,
    )


def role_from_binding(value: str) -> AppRole:
    role_map = {
        "owner": AppRole.OWNER,
        "finance": AppRole.FINANCE,
        "employee": AppRole.EMPLOYEE,
        "department_head": AppRole.DEPARTMENT_HEAD,
        "owner": AppRole.OWNER,
        "finance": AppRole.FINANCE,
        "employee": AppRole.EMPLOYEE,
        "external_reviewer": AppRole.EXTERNAL_REVIEWER,
        "system": AppRole.SYSTEM,
    }
    return role_map.get(value, AppRole.EMPLOYEE)


def data_scope_from_binding(value: str) -> DataScope:
    try:
        return DataScope(value)
    except ValueError:
        return DataScope.COMPANY_ALL


__all__ = ["build_auth_context"]
