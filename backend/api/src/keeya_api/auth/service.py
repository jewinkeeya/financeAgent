"""鉴权上下文恢复与 Teams 身份解析服务。

该模块负责把请求头、session、user_company_access、share scope 和 Teams 绑定关系
收敛成统一的 `AuthContext`，是 API 层进入业务逻辑前的身份恢复入口。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from time import monotonic
from typing import cast

from fastapi import Request
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.auth.config import (
    REQUEST_SOURCE_HEADER,
    SESSION_ID_HEADER,
)
from keeya_api.auth.constants import SESSION_TTL
from keeya_api.auth.policy import (
    build_role_policy,
    infer_actor_type,
    normalize_role,
    parse_session_identifier,
)
from keeya_api.auth.real_flow import AuthFlowError
from keeya_api.auth.repository import (
    create_session,
    find_binding_by_teams_user_id,
    find_binding_by_tid_oid,
    find_binding_by_tid_oid_global,
    find_company_by_id,
    find_primary_user_company_access_for_user,
    find_user_by_email,
    find_user_by_email_global,
    find_user_by_id,
    load_session_in_connection,
    load_user_company_access,
    load_user_company_access_in_connection,
    touch_user_last_login,
    upsert_teams_binding,
)
from keeya_api.auth.teams_tab_sso import (
    verify_teams_tab_sso_token as verify_teams_tab_sso_token_payload,
)
from keeya_api.auth.tokens import (
    build_teams_binding_source_id,
    generate_teams_binding_id,
    generate_teams_tab_session_id,
)
from keeya_api.infra.database import get_engine
from keeya_contracts.auth import (
    AuthContext,
    AuthSessionActorContract,
    AuthSessionCompanyContract,
    AuthSessionContextContract,
    AuthSessionContract,
    AuthSessionPermissionsContract,
    AuthSessionUserContract,
    ShareScopeContract,
    TeamsIdentityResolutionContract,
    TeamsIdentityResolveRequestContract,
    TeamsTabSessionBootstrapRequestContract,
    TeamsTabSessionBootstrapResponseContract,
)
from keeya_domain import ActorType, AppRole, Channel, RequestSource


class AuthContextError(RuntimeError):
    """表示鉴权上下文恢复失败，并携带可直接映射到 HTTP 的元数据。"""

    def __init__(self, status_code: int, detail: str) -> None:
        """初始化鉴权上下文恢复错误对象。"""

        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


_REQUEST_AUTH_CONTEXT_CACHE_ATTR = "_keeya_auth_context_cache"
_RESOLVED_SESSION_AUTH_CACHE_TTL_SECONDS = 20.0
# 中文注释：缓存 key 只按 session_id；每次命中前仍会先读 sessions 并校验
# 过期/撤销状态，避免把已失效 session 直接放行。
_RESOLVED_SESSION_AUTH_CACHE: dict[str, tuple[
    float,  # monotonic timestamp
    str,  # company_id
    str,  # actor_id
    ActorType,  # actor_type
    Channel,  # channel
    str | None,  # share scope fingerprint
    str | None,  # user_id
    AppRole,  # role
]] = {}


class _AuthRecoveryQueryCache:
    """单次鉴权恢复链路内的轻量查询缓存。"""

    def __init__(self, *, connection: Connection | None = None) -> None:
        """初始化鉴权恢复查询缓存。"""

        self._connection = connection
        self._user_company_access_by_key: dict[tuple[str, str], RowMapping | None] = {}

    def load_user_company_access(self, *, company_id: str, user_id: str) -> RowMapping | None:
        """按企业和用户复用 user_company_access 查询结果。"""

        cache_key = (company_id, user_id)
        if cache_key not in self._user_company_access_by_key:
            # AI 编辑注释：同一次 session 恢复会先用 access 判断 actor 是否就是企业用户，
            # 随后又用同一行解析 role；这里缓存成功和空结果，避免把同一条 SQL 重复打到 DB。
            if self._connection is None:
                self._user_company_access_by_key[cache_key] = load_user_company_access(
                    company_id=company_id,
                    user_id=user_id,
                )
            else:
                self._user_company_access_by_key[cache_key] = (
                    load_user_company_access_in_connection(
                        connection=self._connection,
                        company_id=company_id,
                        user_id=user_id,
                    )
                )
        return self._user_company_access_by_key[cache_key]


def resolve_request_auth_context(request: Request) -> AuthContext:
    """恢复当前请求的最终 `AuthContext`。

    Args:
        request: 当前 FastAPI 请求对象。

    Returns:
        已结合 session / share scope 推导完成的 `AuthContext`。

    Raises:
        AuthContextError: 当请求缺失必要身份信息或会话状态非法时抛出。
    """

    request_source = _resolve_request_source(
        request.headers.get(REQUEST_SOURCE_HEADER),
    )
    # runtime 不再允许 local fallback。所有请求都必须通过持久化
    # session 恢复身份，避免出现 `local-user/local-demo-company` 这种占位身份
    # 混入真实权限链路。
    cache_key = (request.headers.get(SESSION_ID_HEADER), request_source)
    auth_context_cache = _get_request_auth_context_cache(request)
    if cache_key in auth_context_cache:
        return auth_context_cache[cache_key]

    # AI 编辑注释：FastAPI 同一请求内可能被依赖和业务函数多次解析鉴权；
    # request.state 只在本次请求生命周期有效，不会把撤销/过期状态缓存到后续请求。
    auth_context = _resolve_enabled_context(request_source=request_source, request=request)
    auth_context_cache[cache_key] = auth_context
    return auth_context


def _get_request_auth_context_cache(
    request: Request,
) -> dict[tuple[str | None, RequestSource], AuthContext]:
    """读取或创建当前 HTTP request 内的鉴权上下文缓存。"""

    raw_cache = getattr(request.state, _REQUEST_AUTH_CONTEXT_CACHE_ATTR, None)
    if isinstance(raw_cache, dict):
        return cast(dict[tuple[str | None, RequestSource], AuthContext], raw_cache)
    request_cache: dict[tuple[str | None, RequestSource], AuthContext] = {}
    setattr(request.state, _REQUEST_AUTH_CONTEXT_CACHE_ATTR, request_cache)
    return request_cache


def build_auth_session_context(auth_context: AuthContext) -> AuthSessionContextContract:
    """把内部 `AuthContext` 投影成前端可直接消费的结构化登录态视图。"""

    # `AuthContext` 仍是后端内部统一真相源；这里只有在 API 出口补齐
    # 用户展示信息和公司名称，避免把 `users.name` / company_name 重新塞回权限链路，
    # 也避免前端为了拿基础资料再额外拼接多次请求。
    with get_engine().begin() as connection:
        company_row = find_company_by_id(
            connection=connection,
            company_id=auth_context.company_id,
        )
        user_row = (
            find_user_by_id(connection=connection, user_id=auth_context.user_id)
            if auth_context.user_id is not None
            else None
        )

    return AuthSessionContextContract(
        user=_build_auth_session_user(auth_context=auth_context, user_row=user_row),
        actor=AuthSessionActorContract(
            id=auth_context.actor_id,
            type=auth_context.actor_type,
            role=auth_context.role,
            is_current_node_actor=auth_context.is_current_node_actor,
        ),
        company=AuthSessionCompanyContract(
            id=auth_context.company_id,
            name=_resolve_company_name(company_row),
        ),
        permissions=AuthSessionPermissionsContract(
            allowed_actions=auth_context.allowed_actions,
            data_scope=auth_context.data_scope,
            llm_view_scope=auth_context.llm_view_scope,
            masking_policy=auth_context.masking_policy,
        ),
        session=AuthSessionContract(
            id=auth_context.session_id,
            channel=auth_context.channel,
            request_source=auth_context.request_source,
            share_scope=auth_context.share_scope,
        ),
    )


def resolve_teams_identity(
    contract: TeamsIdentityResolveRequestContract,
) -> TeamsIdentityResolutionContract:
    """解析或补写当前有效的 Teams 与用户绑定关系。

    Args:
        contract: Teams 侧传入的身份解析 contract（身份解析请求对象）。

    Returns:
        绑定命中结果；若无法安全映射，则返回需人工处理的结果。
    """

    # Teams 身份归一优先使用 tid + oid 的稳定关系；拿不到时才退回邮箱补绑。
    # 这样可以兼顾生产稳定标识和 Demo 阶段的临时识别关系。
    conversation_reference = (
        contract.conversation_reference.model_dump()
        if contract.conversation_reference is not None
        else None
    )
    if contract.teams_tenant_id and contract.teams_object_id:
        existing = find_binding_by_tid_oid(
            company_id=contract.company_id,
            teams_tenant_id=contract.teams_tenant_id,
            teams_object_id=contract.teams_object_id,
        )
        if existing is not None:
            upsert_teams_binding(
                {
                    "id": existing["id"],
                    "company_id": contract.company_id,
                    "user_id": existing["user_id"],
                    "teams_user_id": contract.teams_user_id,
                    "binding_id": build_teams_binding_source_id(
                        teams_tenant_id=contract.teams_tenant_id,
                        teams_object_id=contract.teams_object_id,
                    ),
                    "teams_tenant_id": contract.teams_tenant_id,
                    "teams_object_id": contract.teams_object_id,
                    "teams_conversation_id": contract.teams_conversation_id,
                    "teams_user_name": contract.teams_user_name,
                    "teams_email": contract.email.strip().lower()
                    if contract.email is not None
                    else None,
                    "conversation_reference": conversation_reference,
                    "binding_status": "active",
                    "matched_by": "tid_oid",
                }
            )
            return TeamsIdentityResolutionContract(
                company_id=contract.company_id,
                user_id=str(existing["user_id"]),
                actor_id=contract.teams_user_id,
                actor_type=ActorType.USER,
                binding_status="active",
                matched_by="tid_oid",
                needs_manual_review=False,
                conversation_reference=contract.conversation_reference,
            )

    if contract.email is not None:
        matched_user = find_user_by_email(contract.company_id, contract.email)
        if matched_user is not None:
            binding_status = (
                "active"
                if contract.teams_tenant_id is not None and contract.teams_object_id is not None
                else "temporary_email_match"
            )
            upsert_teams_binding(
                {
                    # 中文注释：Teams 邮箱补绑和 settings/resync 会写入同一张
                    # `teams_user_bindings` 表，因此必须共享同一套 schema-safe ID 规则。
                    # 这里同样避免把长 company/user 标识直接拼成超过 64 字符的主键。
                    "id": generate_teams_binding_id(
                        company_id=contract.company_id,
                        teams_user_id=contract.teams_user_id,
                    ),
                    "company_id": contract.company_id,
                    "user_id": matched_user["id"],
                    "teams_user_id": contract.teams_user_id,
                    "binding_id": build_teams_binding_source_id(
                        teams_tenant_id=contract.teams_tenant_id,
                        teams_object_id=contract.teams_object_id,
                    ),
                    "teams_tenant_id": contract.teams_tenant_id,
                    "teams_object_id": contract.teams_object_id,
                    "teams_conversation_id": contract.teams_conversation_id,
                    "teams_user_name": contract.teams_user_name,
                    "teams_email": contract.email.strip().lower()
                    if contract.email is not None
                    else None,
                    "conversation_reference": conversation_reference,
                    "binding_status": binding_status,
                    "matched_by": "email",
                }
            )
            return TeamsIdentityResolutionContract(
                company_id=contract.company_id,
                user_id=str(matched_user["id"]),
                actor_id=contract.teams_user_id,
                actor_type=ActorType.USER,
                binding_status=binding_status,
                matched_by="email",
                needs_manual_review=False,
                conversation_reference=contract.conversation_reference,
            )

    return TeamsIdentityResolutionContract(
        company_id=contract.company_id,
        user_id=None,
        actor_id=contract.teams_user_id,
        actor_type=ActorType.USER,
        binding_status="manual_review_required",
        matched_by="none",
        needs_manual_review=True,
        conversation_reference=contract.conversation_reference,
    )


def verify_teams_tab_sso_token(sso_token: str) -> dict[str, str | None]:
    """验证 Teams Personal Tab SSO token，并返回后续建会话需要的身份字段。"""

    verified_payload = verify_teams_tab_sso_token_payload(sso_token)
    return {
        "email": verified_payload.email,
        "teams_object_id": verified_payload.teams_object_id,
        "teams_tenant_id": verified_payload.teams_tenant_id,
    }


def bootstrap_teams_tab_session(
    contract: TeamsTabSessionBootstrapRequestContract,
) -> TeamsTabSessionBootstrapResponseContract:
    """为 Teams Personal Tab 校验 SSO token、回填绑定并签发会话。"""

    verified_identity = verify_teams_tab_sso_token(contract.sso_token)
    teams_tenant_id = _require_verified_identity_value(
        verified_identity,
        "teams_tenant_id",
    )
    teams_object_id = _require_verified_identity_value(
        verified_identity,
        "teams_object_id",
    )
    normalized_email = _normalize_optional_email(verified_identity.get("email"))
    now = datetime.now(UTC)
    expires_at = now + SESSION_TTL

    existing_binding = find_binding_by_tid_oid_global(
        teams_tenant_id=teams_tenant_id,
        teams_object_id=teams_object_id,
    )
    if existing_binding is not None:
        company_id = str(existing_binding["company_id"])
        user_id = str(existing_binding["user_id"])
        session_id = _create_teams_tab_session(
            company_id=company_id,
            user_id=user_id,
            created_at=now,
            expires_at=expires_at,
        )
        response_email = normalized_email or _load_user_email(user_id=user_id)
        if response_email is None:
            raise AuthFlowError(status_code=403, detail="teams member email is not available")
        return TeamsTabSessionBootstrapResponseContract(
            status="authenticated",
            session_id=session_id,
            expires_at=expires_at.isoformat(),
            company_id=company_id,
            user_id=user_id,
            email=response_email,
            matched_by="tid_oid",
        )

    if normalized_email is None:
        raise AuthFlowError(
            status_code=403,
            detail="teams personal tab access is limited to synced company members",
        )

    with get_engine().begin() as connection:
        matched_user = find_user_by_email_global(
            connection=connection,
            email=normalized_email,
        )
        if matched_user is None:
            raise AuthFlowError(
                status_code=403,
                detail="teams personal tab access is limited to synced company members",
            )
        user_id = str(matched_user["id"])
        access_row = find_primary_user_company_access_for_user(
            connection=connection,
            user_id=user_id,
        )
        if access_row is None:
            raise AuthFlowError(
                status_code=403,
                detail="teams personal tab access is limited to synced company members",
            )

        company_id = str(access_row["company_id"])
        # 中文注释：Personal Tab 首次进入时还没有 bot conversation，也没有稳定的
        # `teams_user_id` 可供沿用。这里直接把 Graph `oid` 当作 Teams 侧 actor id
        # 落库，让后续 `team_bot` channel 的权限恢复继续通过同一张 binding 表
        # 反查到内部 user_id，而不是再为 Personal Tab 新造一套 actor 映射。
        upsert_teams_binding(
            {
                "id": generate_teams_binding_id(
                    company_id=company_id,
                    teams_user_id=teams_object_id,
                ),
                "company_id": company_id,
                "user_id": user_id,
                "teams_user_id": teams_object_id,
                "binding_id": build_teams_binding_source_id(
                    teams_tenant_id=teams_tenant_id,
                    teams_object_id=teams_object_id,
                ),
                "teams_tenant_id": teams_tenant_id,
                "teams_object_id": teams_object_id,
                "teams_email": normalized_email,
                "binding_status": "active",
                "matched_by": "email",
            }
        )
        session_id = _create_teams_tab_session(
            company_id=company_id,
            user_id=user_id,
            created_at=now,
            expires_at=expires_at,
        )

    return TeamsTabSessionBootstrapResponseContract(
        status="authenticated",
        session_id=session_id,
        expires_at=expires_at.isoformat(),
        company_id=company_id,
        user_id=user_id,
        email=normalized_email,
        matched_by="email",
    )


def _resolve_enabled_context(
    *,
    request_source: RequestSource,
    request: Request,
) -> AuthContext:
    """在启用正式鉴权时，从持久化 session 状态恢复鉴权上下文。"""

    session_id = request.headers.get(SESSION_ID_HEADER)
    if not session_id:
        raise AuthContextError(status_code=401, detail="missing session id header")
    return resolve_session_auth_context(session_id=session_id, request_source=request_source)


def resolve_session_auth_context(
    *,
    session_id: str,
    request_source: RequestSource = RequestSource.PAGE_ACTION,
) -> AuthContext:
    """从 session_id 直接恢复鉴权上下文。

    中文说明：
    HTTP 请求可通过 `resolve_request_auth_context(Request)` 自动解析 header；
    WebSocket 场景无法复用同一 Request 入口，因此这里提供 session 级别恢复函数，
    由调用方自行提供 session_id（例如 query 参数）。
    """
    # 中文注释：鉴权恢复会被每个业务 API 触发，远程数据库往返越多，页面越慢。
    # 这里把 session/user/access 查询收敛到同一个连接和同一个事务里，减少重复 checkout。
    with get_engine().begin() as connection:
        session_row = load_session_in_connection(connection=connection, session_id=session_id)
        if session_row is None:
            raise AuthContextError(status_code=401, detail="session not found")
        _validate_session_row(session_row)

        query_cache = _AuthRecoveryQueryCache(connection=connection)
        channel = Channel(str(session_row["channel"]))
        share_scope = _resolve_share_scope(session_row)
        actor_id = str(session_row["actor_id"])
        actor_type = infer_actor_type(
            _string_or_none(session_row.get("actor_type")),
            channel=channel,
            actor_id=actor_id,
            share_scope=share_scope,
        )
        company_id = str(session_row["company_id"])
        cached_identity = _load_cached_session_identity(
            session_id=session_id,
            company_id=company_id,
            actor_id=actor_id,
            actor_type=actor_type,
            channel=channel,
            share_scope=share_scope,
        )
        if cached_identity is None:
            user_id = _resolve_user_id_for_session(
                company_id=company_id,
                actor_id=actor_id,
                actor_type=actor_type,
                channel=channel,
                query_cache=query_cache,
            )
            if user_id is not None:
                user_row = find_user_by_id(connection=connection, user_id=user_id)
                if user_row is None or bool(user_row.get("is_active")) is False:
                    raise AuthContextError(status_code=403, detail="user is inactive")
            role = _resolve_role_for_session(
                company_id=company_id,
                user_id=user_id,
                actor_type=actor_type,
                share_scope=share_scope,
                query_cache=query_cache,
            )
            _store_cached_session_identity(
                session_id=session_id,
                company_id=company_id,
                actor_id=actor_id,
                actor_type=actor_type,
                channel=channel,
                share_scope=share_scope,
                user_id=user_id,
                role=role,
            )
        else:
            user_id, role = cached_identity
        policy = build_role_policy(role, share_scope)

    return AuthContext(
        user_id=user_id,
        actor_id=actor_id,
        actor_type=actor_type,
        company_id=company_id,
        role=role,
        data_scope=policy.data_scope,
        allowed_actions=policy.allowed_actions,
        llm_view_scope=policy.llm_view_scope,
        masking_policy=policy.masking_policy,
        channel=channel,
        session_id=parse_session_identifier(session_id, channel),
        request_source=request_source,
        share_scope=share_scope,
    )


def _share_scope_fingerprint(share_scope: ShareScopeContract | None) -> str | None:
    if share_scope is None:
        return None
    return share_scope.model_dump_json()


def _load_cached_session_identity(
    *,
    session_id: str,
    company_id: str,
    actor_id: str,
    actor_type: ActorType,
    channel: Channel,
    share_scope: ShareScopeContract | None,
) -> tuple[str | None, AppRole] | None:
    """读取 session 级短时缓存的身份解析结果。"""

    cache_entry = _RESOLVED_SESSION_AUTH_CACHE.get(session_id)
    if cache_entry is None:
        return None
    (
        cached_at,
        cached_company_id,
        cached_actor_id,
        cached_actor_type,
        cached_channel,
        cached_share_scope_fingerprint,
        cached_user_id,
        cached_role,
    ) = cache_entry
    if monotonic() - cached_at > _RESOLVED_SESSION_AUTH_CACHE_TTL_SECONDS:
        _RESOLVED_SESSION_AUTH_CACHE.pop(session_id, None)
        return None
    if (
        cached_company_id != company_id
        or cached_actor_id != actor_id
        or cached_actor_type is not actor_type
        or cached_channel is not channel
        or cached_share_scope_fingerprint != _share_scope_fingerprint(share_scope)
    ):
        _RESOLVED_SESSION_AUTH_CACHE.pop(session_id, None)
        return None
    return cached_user_id, cached_role


def _store_cached_session_identity(
    *,
    session_id: str,
    company_id: str,
    actor_id: str,
    actor_type: ActorType,
    channel: Channel,
    share_scope: ShareScopeContract | None,
    user_id: str | None,
    role: AppRole,
) -> None:
    """写入 session 级短时身份缓存。"""

    # 中文注释：这里是“秒级短缓存”，只为收敛同一 session 的短时间重复 API 调用；
    # 长期权限变更仍通过 sessions + membership 持久化读取生效，不把缓存当最终真相源。
    _RESOLVED_SESSION_AUTH_CACHE[session_id] = (
        monotonic(),
        company_id,
        actor_id,
        actor_type,
        channel,
        _share_scope_fingerprint(share_scope),
        user_id,
        role,
    )


def _resolve_request_source(raw_request_source: str | None) -> RequestSource:
    """把请求头中的 request source 文本归一到领域枚举。"""

    if raw_request_source is None:
        return RequestSource.PAGE_ACTION
    # 中文注释：
    # 早期 Postman / 调试说明曾把这个头写成 `web / desktop / teams`，
    # 但当前领域真相枚举已经收敛为 `page_action / chat / bot_card / webhook / scheduler`。
    # 为了避免本地联调继续因为旧别名在鉴权层直接 500，这里保留一层向后兼容映射：
    # - `web` / `desktop` 统一视为页面动作；
    # - `teams` 统一视为 Teams Bot / card 来源。
    # 新调用方仍应优先传正式枚举值，避免把“渠道”与“请求来源”再次混用。
    normalized_request_source = raw_request_source.strip().lower()
    legacy_aliases = {
        "web": RequestSource.PAGE_ACTION,
        "desktop": RequestSource.PAGE_ACTION,
        "teams": RequestSource.BOT_CARD,
    }
    if normalized_request_source in legacy_aliases:
        return legacy_aliases[normalized_request_source]
    return RequestSource(normalized_request_source)


def _resolve_role_for_session(
    *,
    company_id: str,
    user_id: str | None,
    actor_type: ActorType,
    share_scope: ShareScopeContract | None,
    query_cache: _AuthRecoveryQueryCache,
) -> AppRole:
    """为持久化 session 解析最终生效角色。"""

    # reviewer / share 链路不依赖 user_company_access，避免外部审阅者被误判为企业成员。
    if share_scope is not None or actor_type is ActorType.REVIEWER:
        return AppRole.EXTERNAL_REVIEWER
    if actor_type is ActorType.SYSTEM:
        return AppRole.SYSTEM
    if user_id is None:
        raise AuthContextError(status_code=403, detail="user identity not found for session")
    access_row = query_cache.load_user_company_access(company_id=company_id, user_id=user_id)
    if access_row is None:
        raise AuthContextError(status_code=403, detail="user company access not found for session")
    return normalize_role(str(access_row["role"]))


def _resolve_user_id_for_session(
    *,
    company_id: str,
    actor_id: str,
    actor_type: ActorType,
    channel: Channel,
    query_cache: _AuthRecoveryQueryCache,
) -> str | None:
    """在需要时解析 session actor 背后的真实用户 ID。"""

    if actor_type is not ActorType.USER:
        return None

    direct_membership = query_cache.load_user_company_access(
        company_id=company_id,
        user_id=actor_id,
    )
    if direct_membership is not None:
        return actor_id

    if channel is Channel.TEAM_BOT:
        binding = find_binding_by_teams_user_id(
            company_id=company_id,
            teams_user_id=actor_id,
        )
        if binding is not None:
            return str(binding["user_id"])

    raise AuthContextError(status_code=403, detail="user identity not found for session")


def _build_auth_session_user(
    *,
    auth_context: AuthContext,
    user_row: RowMapping | None,
) -> AuthSessionUserContract:
    """把内部 user_id 与用户资料行整理成稳定的前端用户视图。"""

    email = _string_or_none(user_row.get("email")) if user_row is not None else None
    resolved_name = _string_or_none(user_row.get("name")) if user_row is not None else None
    # 很多 demo / 本地账号还没有显式 `users.name`，前端仍然需要稳定展示名。
    # 这里沿用 settings 页的兜底规则，用邮箱补齐 name，避免把“无 name”变成
    # 额外的空状态分支。
    return AuthSessionUserContract(
        id=auth_context.user_id,
        name=resolved_name or email,
        email=email,
    )


def _resolve_company_name(company_row: RowMapping | None) -> str | None:
    """从 company 行中提取公司展示名，并保留缺失时的空值语义。"""

    if company_row is None:
        return None
    return _string_or_none(company_row.get("name"))


def _resolve_share_scope(session_row: RowMapping) -> ShareScopeContract | None:
    """从 session 行恢复 share scope，并兼容旧 share session 的降级逻辑。"""

    raw_share_scope = session_row.get("share_scope")
    if raw_share_scope:
        if isinstance(raw_share_scope, str):
            return ShareScopeContract.model_validate(json.loads(raw_share_scope))
        return ShareScopeContract.model_validate(raw_share_scope)
    # 旧会话记录还没回填 share_scope 列时，先按 share channel 做保守降级，
    # 保证历史 session 不会因为 schema 过渡而越权读取企业明细。
    if str(session_row["channel"]) == Channel.SHARE.value:
        return ShareScopeContract(
            share_link_id=f"derived:{session_row['id']}",
            scope_code="derived_share_session",
            permissions=["report.generate"],
            reviewer_email=(
                str(session_row["actor_id"]) if "@" in str(session_row["actor_id"]) else None
            ),
        )
    return None


def _string_or_none(raw_value: object) -> str | None:
    """把数据库字段转换为字符串，同时保留空值语义。"""

    if raw_value is None:
        return None
    return str(raw_value)


def _normalize_optional_email(raw_value: object) -> str | None:
    """把可选邮箱字段规整为小写邮箱文本。"""

    if not isinstance(raw_value, str):
        return None
    normalized = raw_value.strip().lower()
    if not normalized or "@" not in normalized:
        return None
    return normalized


def _require_verified_identity_value(
    verified_identity: dict[str, str | None],
    field_name: str,
) -> str:
    """读取验签后的身份字段，并在缺失时统一返回 401。"""

    raw_value = verified_identity.get(field_name)
    if not isinstance(raw_value, str) or not raw_value.strip():
        raise AuthFlowError(status_code=401, detail="invalid teams sso token")
    return raw_value.strip()


def _create_teams_tab_session(
    *,
    company_id: str,
    user_id: str,
    created_at: datetime,
    expires_at: datetime,
) -> str:
    """为 Teams Personal Tab 签发一条新的 team_bot channel session。"""

    session_id = generate_teams_tab_session_id()
    with get_engine().begin() as connection:
        user_row = find_user_by_id(connection=connection, user_id=user_id)
        if user_row is None or bool(user_row.get("is_active")) is False:
            raise AuthFlowError(
                status_code=403,
                detail="teams personal tab access is limited to active company members",
            )
        create_session(
            connection=connection,
            payload={
                "id": session_id,
                "company_id": company_id,
                "actor_id": user_id,
                "actor_type": "user",
                "channel": Channel.TEAM_BOT.value,
                "expires_at": expires_at,
                "created_at": created_at,
            },
        )
        touch_user_last_login(
            connection=connection,
            user_id=user_id,
            last_login_at=created_at,
        )
    return session_id


def _load_user_email(*, user_id: str) -> str | None:
    """按 user_id 读取用户邮箱，供 Teams `tid/oid` 直连命中时回填响应。"""

    with get_engine().begin() as connection:
        user_row = find_user_by_id(connection=connection, user_id=user_id)
    return _normalize_optional_email(user_row.get("email") if user_row is not None else None)


def _validate_session_row(session_row: RowMapping) -> None:
    """校验持久化 session 行是否已撤销或已过期。"""

    # 历史 session 允许 `expires_at = null` 继续工作；
    # 只有真实过期或被主动撤销的 session 才会被拒绝。
    revoked_at = session_row.get("revoked_at")
    if revoked_at is not None:
        raise AuthContextError(status_code=401, detail="session has been revoked")
    expires_at = session_row.get("expires_at")
    if expires_at is None:
        return
    if isinstance(expires_at, datetime):
        expires_at_dt = expires_at
    else:
        expires_at_dt = datetime.fromisoformat(str(expires_at))
    if expires_at_dt.tzinfo is None:
        expires_at_dt = expires_at_dt.replace(tzinfo=UTC)
    if expires_at_dt <= datetime.now(UTC):
        raise AuthContextError(status_code=401, detail="session has expired")
