"""Auth 路由入口。

本模块只负责把 HTTP 请求绑定到 auth 服务层，并把领域错误转换为
FastAPI 可返回的 HTTPException；不承载邀请、登录或 Teams 绑定的业务编排。
"""

from __future__ import annotations

from urllib.parse import urlparse, urlunsplit

from fastapi import APIRouter, Depends, HTTPException, Request, status

from keeya_api.auth import (
    AuthFlowError,
    auth_guard,
    bootstrap_teams_tab_session,
    build_auth_session_context,
    complete_activation,
    get_auth_context,
    issue_invitation,
    issue_login_challenge,
    logout,
    resolve_invitation,
    resolve_teams_identity,
    verify_login_challenge,
)
from keeya_contracts.auth import (
    ActivationCompleteRequestContract,
    ActivationCompleteResponseContract,
    AuthContext,
    AuthSessionContextContract,
    InvitationIssueRequestContract,
    InvitationIssueResponseContract,
    InvitationResolveRequestContract,
    InvitationResolveResponseContract,
    LoginChallengeIssueRequestContract,
    LoginChallengeIssueResponseContract,
    LoginChallengeVerifyRequestContract,
    LoginChallengeVerifyResponseContract,
    LogoutResponseContract,
    TeamsIdentityResolutionContract,
    TeamsIdentityResolveRequestContract,
    TeamsTabSessionBootstrapRequestContract,
    TeamsTabSessionBootstrapResponseContract,
)
from keeya_domain import AppRole, LlmViewScope, MaskingPolicy

router = APIRouter(prefix="/auth", tags=["auth"])
AUTH_CONTEXT_DEPENDENCY = Depends(get_auth_context)
TEAMS_RESOLVE_AUTH = Depends(
    auth_guard(
        required_actions=("team.manage",),
        allowed_llm_scopes=(LlmViewScope.AUTHORIZED_DETAIL,),
        allowed_masking_policies=(MaskingPolicy.NONE, MaskingPolicy.PARTIAL_MASK),
        share_mode="deny",
    )
)


@router.get("/context", response_model=AuthSessionContextContract)
def auth_context(
    auth_context: AuthContext = AUTH_CONTEXT_DEPENDENCY,
) -> AuthSessionContextContract:
    """返回前端可直接消费的结构化登录态视图。"""

    return build_auth_session_context(auth_context)


@router.post("/invitations/issue", response_model=InvitationIssueResponseContract)
def auth_issue_invitation(
    request: InvitationIssueRequestContract,
    http_request: Request,
) -> InvitationIssueResponseContract:
    """签发企业邀请。"""

    try:
        return issue_invitation(
            request,
            public_web_base_url=_resolve_current_web_base_url(http_request),
        )
    except AuthFlowError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post("/invitations/resolve", response_model=InvitationResolveResponseContract)
def auth_resolve_invitation(
    request: InvitationResolveRequestContract,
) -> InvitationResolveResponseContract:
    """解析邀请码或 Magic Link，供激活页预取基础信息。"""

    try:
        return resolve_invitation(request)
    except AuthFlowError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post("/activations/complete", response_model=ActivationCompleteResponseContract)
def auth_complete_activation(
    request: ActivationCompleteRequestContract,
) -> ActivationCompleteResponseContract:
    """完成企业首次激活并签发 owner 会话。"""

    try:
        return complete_activation(request)
    except AuthFlowError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post("/login-challenges/issue", response_model=LoginChallengeIssueResponseContract)
def auth_issue_login_challenge(
    request: LoginChallengeIssueRequestContract,
    http_request: Request,
) -> LoginChallengeIssueResponseContract:
    """签发邮箱验证码或 Magic Link 登录挑战。"""

    try:
        return issue_login_challenge(
            request,
            public_web_base_url=_resolve_current_web_base_url(http_request),
        )
    except AuthFlowError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post("/login-challenges/verify", response_model=LoginChallengeVerifyResponseContract)
def auth_verify_login_challenge(
    request: LoginChallengeVerifyRequestContract,
) -> LoginChallengeVerifyResponseContract:
    """校验登录挑战并签发正式 session。"""

    try:
        return verify_login_challenge(request)
    except AuthFlowError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post("/logout", response_model=LogoutResponseContract)
def auth_logout(
    auth_context: AuthContext = AUTH_CONTEXT_DEPENDENCY,
) -> LogoutResponseContract:
    """撤销当前登录态。"""

    try:
        return logout(auth_context)
    except AuthFlowError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post(
    "/teams/tab-session/bootstrap",
    response_model=TeamsTabSessionBootstrapResponseContract,
)
def auth_bootstrap_teams_tab_session(
    request: TeamsTabSessionBootstrapRequestContract,
) -> TeamsTabSessionBootstrapResponseContract:
    """为 Teams Personal Tab 校验 SSO token 并签发会话。"""

    try:
        return bootstrap_teams_tab_session(request)
    except AuthFlowError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post("/teams/resolve", response_model=TeamsIdentityResolutionContract)
def resolve_teams_binding(
    request: TeamsIdentityResolveRequestContract,
    auth_context: AuthContext = TEAMS_RESOLVE_AUTH,
) -> TeamsIdentityResolutionContract:
    """解析或补写 Teams 身份绑定。"""

    if auth_context.role is not AppRole.SYSTEM and request.company_id != auth_context.company_id:
        # 非 system 角色只能在自己的 company 边界内执行 Teams 绑定解析，
        # 避免通过管理接口越权补写其他公司的用户绑定。
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="request company_id does not match auth context",
        )
    return resolve_teams_identity(request)


def _resolve_current_web_base_url(request: Request) -> str | None:
    """从浏览器请求头解析当前访问的 Web Origin。"""

    # AI 编辑注释：`/auth/invitations/issue` 与 `/auth/login-challenges/issue`
    # 会把生成的 Magic Link 直接交给用户或邮件系统。这里优先读取浏览器标准
    # `Origin`，在少数非 POST/代理场景下再从 `Referer` 降级取 origin；
    # 解析失败则返回 None，让 delivery 层继续使用部署环境变量兜底。
    for raw_header in (request.headers.get("origin"), request.headers.get("referer")):
        current_origin = _normalize_request_origin(raw_header)
        if current_origin is not None:
            return current_origin
    return None


def _normalize_request_origin(raw_header: str | None) -> str | None:
    """把 Origin/Referer 请求头收敛为 scheme://host[:port]。"""

    raw_value = (raw_header or "").strip()
    if not raw_value or raw_value.casefold() == "null":
        return None
    parsed_url = urlparse(raw_value)
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
        return None
    return urlunsplit((parsed_url.scheme, parsed_url.netloc, "", "", ""))
