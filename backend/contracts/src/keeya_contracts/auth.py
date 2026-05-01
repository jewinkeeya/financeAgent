"""鉴权域共享契约定义。

本文件只描述 Web/Desktop、Teams、分享访问与登录流程共用的输入/输出模型，
供 API、worker 与测试统一消费。这里的 docstring 只解释字段语义和调用边界，
不承载任何运行时逻辑。
"""

from __future__ import annotations

from pydantic import Field

from keeya_contracts.base import StrictContractModel
from keeya_domain import (
    ActorType,
    AppRole,
    Channel,
    DataScope,
    LlmViewScope,
    MaskingPolicy,
    RequestSource,
)


class SessionIdentifierContract(StrictContractModel):
    """结构化后的 session 标识，用于审计、隔离与 memory scope 推导。"""

    raw: str
    namespace: str
    channel: Channel
    subject: str
    opaque_id: str


class ShareScopeContract(StrictContractModel):
    """分享访问命中的 share scope 约束。"""

    share_link_id: str
    scope_code: str
    permissions: list[str] = Field(min_length=1)
    resource_ids: list[str] = Field(default_factory=list)
    reviewer_email: str | None = None
    expires_at: str | None = None


class TeamsConversationReferenceContract(StrictContractModel):
    """持久化 Teams 会话引用时需要保留的最小字段集合。"""

    service_url: str
    conversation_id: str
    bot_id: str | None = None


class AuthContext(StrictContractModel):
    """服务端恢复完成后的统一鉴权上下文。"""

    user_id: str | None = None
    actor_id: str
    actor_type: ActorType
    company_id: str
    role: AppRole
    data_scope: DataScope
    allowed_actions: list[str] = Field(min_length=1)
    llm_view_scope: LlmViewScope
    masking_policy: MaskingPolicy
    channel: Channel
    session_id: SessionIdentifierContract
    request_source: RequestSource
    share_scope: ShareScopeContract | None = None
    is_current_node_actor: bool | None = None


class AuthSessionUserContract(StrictContractModel):
    """`/auth/context` 返回给前端的用户视图。"""

    id: str | None = None
    name: str | None = None
    email: str | None = None


class AuthSessionActorContract(StrictContractModel):
    """`/auth/context` 返回给前端的当前执行 actor 视图。"""

    id: str
    type: ActorType
    role: AppRole
    is_current_node_actor: bool | None = None


class AuthSessionCompanyContract(StrictContractModel):
    """`/auth/context` 返回给前端的当前公司视图。"""

    id: str
    name: str | None = None


class AuthSessionPermissionsContract(StrictContractModel):
    """把动作集合和可见性策略聚合成前端可消费的权限快照。"""

    allowed_actions: list[str] = Field(min_length=1)
    data_scope: DataScope
    llm_view_scope: LlmViewScope
    masking_policy: MaskingPolicy


class AuthSessionContract(StrictContractModel):
    """把 session 标识和请求来源聚合成结构化会话视图。"""

    id: SessionIdentifierContract
    channel: Channel
    request_source: RequestSource
    share_scope: ShareScopeContract | None = None


class AuthSessionContextContract(StrictContractModel):
    """`/auth/context` 对外暴露的结构化登录态视图。"""

    user: AuthSessionUserContract
    actor: AuthSessionActorContract
    company: AuthSessionCompanyContract
    permissions: AuthSessionPermissionsContract
    session: AuthSessionContract


class TeamsIdentityResolveRequestContract(StrictContractModel):
    """Teams 身份解析或补绑请求。"""

    company_id: str
    teams_user_id: str
    teams_tenant_id: str | None = None
    teams_object_id: str | None = None
    email: str | None = None
    teams_conversation_id: str | None = None
    teams_user_name: str | None = None
    conversation_reference: TeamsConversationReferenceContract | None = None


class TeamsIdentityResolutionContract(StrictContractModel):
    """Teams 身份解析结果。"""

    company_id: str
    user_id: str | None = None
    actor_id: str
    actor_type: ActorType
    binding_status: str
    matched_by: str
    needs_manual_review: bool
    conversation_reference: TeamsConversationReferenceContract | None = None


class InvitationIssueRequestContract(StrictContractModel):
    """企业邀请签发请求。"""

    target_email: str
    delivery_mode: str = "magic_link"


class InvitationIssueResponseContract(StrictContractModel):
    """企业邀请签发成功响应，只暴露可人工转发的材料。

    这里刻意不返回 invitation_id / company_id / magic_link_token：issue 阶段还
    没有正式 company，invitation 主键是内部临时凭证，raw token 也不应成为独立
    API 字段；运营兜底只需要复制 invite_code 或完整 magic_link_url，并根据
    delivery_status 判断自动邮件是否已经发出。
    """

    status: str
    delivery_status: str
    target_email: str
    delivery_mode: str
    invite_code: str
    magic_link_url: str
    expires_at: str


class InvitationResolveRequestContract(StrictContractModel):
    """邀请解析请求，允许通过邀请码或 Magic Link token 定位。"""

    invite_code: str | None = None
    magic_link_token: str | None = None


class InvitationResolveResponseContract(StrictContractModel):
    """邀请解析响应，供激活页预填企业与邮箱信息。"""

    status: str
    invitation_id: str
    company_id: str | None = None
    target_email: str
    company_name: str | None = None
    expires_at: str


class SessionIssueResponseContract(StrictContractModel):
    """会话签发类响应的公共字段集合。"""

    status: str
    session_id: str
    expires_at: str
    company_id: str
    user_id: str
    email: str


class TeamsTabSessionBootstrapRequestContract(StrictContractModel):
    """Teams Personal Tab 自动登录请求。"""

    sso_token: str


class TeamsTabSessionBootstrapResponseContract(SessionIssueResponseContract):
    """Teams Personal Tab 自动登录成功后的会话签发响应。"""

    matched_by: str


class ActivationCompleteRequestContract(StrictContractModel):
    """企业首次激活完成请求。"""

    invite_code: str | None = None
    magic_link_token: str | None = None
    company_name: str
    company_scale_code: str | None = None
    main_business_code: str | None = None
    default_locale: str = "en-US"
    company_scale: str | None = None
    company_type: str | None = None
    consent_agreed: bool


class ActivationCompleteResponseContract(SessionIssueResponseContract):
    """企业激活完成后的会话签发响应。"""

    pass


class LoginChallengeIssueRequestContract(StrictContractModel):
    """登录挑战签发请求。"""

    email: str
    challenge_type: str = "email_code"


class LoginChallengeIssueResponseContract(StrictContractModel):
    """登录挑战签发响应。"""

    status: str
    email: str
    challenge_type: str
    preview_code: str | None = None
    preview_magic_link_token: str | None = None


class LoginChallengeVerifyRequestContract(StrictContractModel):
    """登录挑战校验请求。"""

    email: str
    challenge_type: str = "email_code"
    code: str | None = None
    magic_link_token: str | None = None


class LoginChallengeVerifyResponseContract(SessionIssueResponseContract):
    """登录挑战校验成功后的会话签发响应。"""

    pass


class LogoutResponseContract(StrictContractModel):
    """登出结果响应。"""

    status: str
