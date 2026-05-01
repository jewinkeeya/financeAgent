"""Auth real-flow 服务。

本模块实现从邀请发放、激活完成，到登录挑战签发/校验、会话撤销的
完整后端链路。它位于 router 与 repository 之间，负责：

1. 组装输入校验与状态机推进；
2. 约束事务边界内的 repository 调用顺序；
3. 产生对前端/BFF 可消费的契约响应；
4. 将匿名失败路径与正式审计路径区分开来。
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy.engine import Connection, RowMapping

from keeya_api.auth.config import is_login_code_preview_enabled
from keeya_api.auth.constants import (
    DEFAULT_INVITATION_DELIVERY_MODE,
    INVITATION_ACTIVE_STATUSES,
    INVITATION_TTL,
    LOGIN_CHALLENGE_ACTIVE_STATUS,
    LOGIN_CHALLENGE_COOLDOWN_SECONDS_BY_DELIVERY_COUNT,
    LOGIN_CHALLENGE_MAX_ATTEMPTS,
    LOGIN_CHALLENGE_TERMINAL_STATUSES,
    LOGIN_CHALLENGE_TTL,
    SESSION_TTL,
)
from keeya_api.auth.delivery import (
    build_login_magic_link_url,
    build_magic_link_url,
    send_invitation_email,
    send_login_challenge_email,
)
from keeya_api.auth.invitation_tokens import (
    build_invitation_magic_link_token,
    build_invite_code_digest,
    derive_invite_code_for_invitation,
    magic_link_token_matches_invitation,
    parse_invitation_magic_link_token,
)
from keeya_api.auth.repository import (
    create_company_shell,
    create_invitation,
    create_login_challenge,
    create_or_update_user,
    create_session,
    delete_login_challenge,
    find_active_invitation_by_email,
    find_active_login_challenge,
    find_invitation_by_code,
    find_login_challenge_by_persisted_secret,
    find_primary_user_company_access_for_user,
    find_session_by_id_for_update,
    find_user_by_email_global,
    insert_audit_log,
    revoke_session,
    touch_user_last_login,
    update_company_consent,
    update_company_profile,
    update_invitation,
    update_login_challenge,
    upsert_company_accounting_profile,
    upsert_user_company_access,
)
from keeya_api.auth.tokens import (
    build_login_challenge_secret_value,
    generate_email_code,
    generate_magic_link_token,
    generate_session_id,
    generate_short_id,
    login_challenge_secret_matches,
)
from keeya_api.infra.database import get_engine
from keeya_contracts.auth import (
    ActivationCompleteRequestContract,
    ActivationCompleteResponseContract,
    InvitationIssueRequestContract,
    InvitationIssueResponseContract,
    InvitationResolveRequestContract,
    InvitationResolveResponseContract,
    LoginChallengeIssueRequestContract,
    LoginChallengeIssueResponseContract,
    LoginChallengeVerifyRequestContract,
    LoginChallengeVerifyResponseContract,
    LogoutResponseContract,
)
from keeya_contracts.shared import AuthContext
from keeya_domain import AppRole, Channel, RequestSource

EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")

logger = logging.getLogger(__name__)


class AuthFlowError(RuntimeError):
    """表示 real-flow 领域错误，并携带可直接映射到 HTTP 的状态码。"""

    def __init__(self, status_code: int, detail: str) -> None:
        """初始化供 router 构建 API 响应的错误对象。"""

        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def issue_invitation(
    request: InvitationIssueRequestContract,
    *,
    public_web_base_url: str | None = None,
) -> InvitationIssueResponseContract:
    """签发或重发目标邮箱的 invitation。

    Args:
        request: 包含目标邮箱和投递方式的 invitation 签发请求。

    Returns:
        发放后的 invitation 元数据，以及供平台运营人工兜底转发的邀请码与 Magic Link URL。

    Raises:
        AuthFlowError: 当邮箱格式非法，或该邮箱已被真实激活时抛出。
    """

    normalized_email = _normalize_email(request.target_email)
    if not EMAIL_PATTERN.match(normalized_email):
        raise AuthFlowError(status_code=400, detail="invalid target email")

    now = datetime.now(UTC)
    delivery_mode = request.delivery_mode or DEFAULT_INVITATION_DELIVERY_MODE
    delivery_status = "sent"

    with get_engine().begin() as connection:
        # 已存在真实 user 代表该邮箱已经完成激活，不允许再次发送 demo invitation。
        existing_user = find_user_by_email_global(connection=connection, email=normalized_email)
        if existing_user is not None:
            raise AuthFlowError(status_code=409, detail="company has already been activated")

        existing_invitation = find_active_invitation_by_email(
            connection=connection,
            email=normalized_email,
            active_statuses=INVITATION_ACTIVE_STATUSES,
        )
        if existing_invitation is not None and _is_expired(
            existing_invitation["expires_at"],
            now=now,
        ):
            # “有效 invitation 才复用”：pending 行如果已经过期，必须先进入
            # terminal 状态再重新签发，避免重发操作悄悄延长失效邀请码。
            update_invitation(
                connection=connection,
                invitation_id=str(existing_invitation["id"]),
                values={
                    "status": "expired",
                    "updated_at": now,
                },
            )
            existing_invitation = None

        if existing_invitation is None:
            invitation_id = str(uuid4())
            expires_at = now + INVITATION_TTL
            invite_code = derive_invite_code_for_invitation(
                invitation_id=invitation_id,
                target_email=normalized_email,
            )
            invite_code_digest = build_invite_code_digest(invite_code)
            # issue 阶段只创建临时 invitation，不创建 company shell。
            # 邀请码本身仍然由 invitation id + email + 服务端密钥稳定派生，
            # 这样重发时可以复用同一短码；但 `invite_code_digest` 这个历史列名
            # 现在直接保存邀请码明文，不再承担数据库脱敏职责。
            create_invitation(
                connection=connection,
                payload={
                    "id": invitation_id,
                    "target_email": normalized_email,
                    "invite_code_digest": invite_code_digest,
                    "delivery_mode": delivery_mode,
                    "status": "pending",
                    "expires_at": expires_at,
                    "sent_at": None,
                    "created_at": now,
                    "updated_at": now,
                },
            )
        else:
            invitation_id = str(existing_invitation["id"])
            existing_expires_at = _to_utc_datetime(existing_invitation["expires_at"])
            if existing_expires_at is None:
                raise AuthFlowError(status_code=410, detail="invitation has expired")
            expires_at = existing_expires_at
            invite_code = derive_invite_code_for_invitation(
                invitation_id=invitation_id,
                target_email=normalized_email,
            )
            invite_code_digest = build_invite_code_digest(invite_code)
            update_values: dict[str, object] = {
                "delivery_mode": delivery_mode,
                "status": "pending",
                "last_delivery_error": None,
                "updated_at": now,
            }
            if str(existing_invitation["invite_code_digest"]) != invite_code_digest:
                # `invite_code_digest` 现在保存的是邀请码明文。
                # 这里继续保留“不同值则覆盖”的行为，目的是让仍处于 pending
                # 的旧摘要记录在下一次重发时被显式切到明文值；用户已接受
                # 不兼容旧摘要，所以我们不做解析兼容，只允许通过重发恢复。
                update_values["invite_code_digest"] = invite_code_digest
            # 有效重发不刷新 expires_at，也不更换当前邀请码列值；这样第一次
            # 邮件中的邀请码和 Magic Link 在第二次发送后仍然可以继续完成激活。
            update_invitation(
                connection=connection,
                invitation_id=invitation_id,
                values=update_values,
            )
        magic_link_token = build_invitation_magic_link_token(
            invite_code_digest=invite_code_digest,
            target_email=normalized_email,
            expires_at=expires_at,
        )
        # AI 编辑注释：激活 Magic Link 的 host 属于“当前 Web 入口”语义，
        # 不是 invitation 数据模型本身的一部分；real-flow 只接收 router
        # 解析出的本次请求 base URL，并把无请求来源的兜底交给 delivery 层。
        magic_link_url = build_magic_link_url(
            magic_link_token=magic_link_token,
            public_web_base_url=public_web_base_url,
        )
        try:
            # 邮件投递在 invitation 行已存在后执行；投递失败会写回
            # last_delivery_error，但不会阻断 code/link 返回，确保运营可人工兜底。
            send_invitation_email(
                target_email=normalized_email,
                invite_code=invite_code,
                magic_link_url=magic_link_url,
                expires_at=expires_at,
            )
        except Exception as exc:  # noqa: BLE001 - adapter 边界需要收敛任意投递异常。
            delivery_error = str(exc) or exc.__class__.__name__
            delivery_status = "failed"
            update_invitation(
                connection=connection,
                invitation_id=invitation_id,
                values={
                    "sent_at": None,
                    "last_delivery_error": delivery_error,
                },
            )
        else:
            update_invitation(
                connection=connection,
                invitation_id=invitation_id,
                values={
                    "sent_at": now,
                    "last_delivery_error": None,
                },
            )

    # 成功响应刻意只暴露人工可复制的 invite_code 与完整 magic_link_url：
    # company_id 在首次激活前尚不存在，invitation_id 是内部临时凭证，raw token
    # 只允许嵌在 URL 内；delivery_status 让调用方在自动邮件失败时转人工发送。
    return InvitationIssueResponseContract(
        status="issued",
        delivery_status=delivery_status,
        target_email=normalized_email,
        delivery_mode=delivery_mode,
        invite_code=invite_code,
        magic_link_url=magic_link_url,
        expires_at=expires_at.isoformat(),
    )


def resolve_invitation(
    request: InvitationResolveRequestContract,
) -> InvitationResolveResponseContract:
    """通过邀请码或 Magic Link token 解析 invitation。

    Args:
        request: 邀请定位信息，允许传邀请码或 magic link token。

    Returns:
        进入激活页所需的 invitation/company 基础信息。

    Raises:
        AuthFlowError: 当 invitation 不存在、已过期或状态不可继续时抛出。
    """

    now = datetime.now(UTC)
    pending_error: AuthFlowError | None = None
    with get_engine().begin() as connection:
        try:
            # resolve 只验证临时凭证是否仍为 pending；不推进状态，
            # 防止“打开激活页”本身改变一次性凭证语义。
            invitation = _load_invitation(
                request=request,
                now=now,
                connection=connection,
            )
        except AuthFlowError as exc:
            pending_error = exc
            invitation = None
    if pending_error is not None or invitation is None:
        raise pending_error or AuthFlowError(status_code=404, detail="invitation was not found")

    return InvitationResolveResponseContract(
        status="ready",
        invitation_id=str(invitation["id"]),
        company_id=None,
        target_email=str(invitation["target_email"]),
        company_name=None,
        expires_at=_to_iso(invitation["expires_at"]),
    )


def complete_activation(
    request: ActivationCompleteRequestContract,
) -> ActivationCompleteResponseContract:
    """完成企业首次激活，并签发 owner 会话。

    Args:
        request: 激活表单提交内容，包含 invitation locator 与公司信息。

    Returns:
        激活成功后的会话签发结果。

    Raises:
        AuthFlowError: 当 consent 未确认、表单缺失或 invitation 无效时抛出。
    """

    if not request.consent_agreed:
        raise AuthFlowError(status_code=400, detail="consent must be agreed before activation")
    if not request.company_name.strip():
        raise AuthFlowError(status_code=400, detail="company name is required")
    company_scale_code = (request.company_scale_code or request.company_scale or "").strip()
    main_business_code = (request.main_business_code or request.company_type or "").strip()
    default_locale = (request.default_locale or "en-US").strip()
    if not company_scale_code:
        raise AuthFlowError(status_code=400, detail="company scale is required")
    if not main_business_code:
        raise AuthFlowError(status_code=400, detail="main business is required")
    if default_locale not in {"en-US", "fr-FR"}:
        raise AuthFlowError(status_code=400, detail="default locale is not supported")

    now = datetime.now(UTC)
    expires_at = now + SESSION_TTL
    pending_error: AuthFlowError | None = None
    with get_engine().begin() as connection:
        try:
            invitation = _load_invitation(
                request=InvitationResolveRequestContract(
                    invite_code=request.invite_code,
                    magic_link_token=request.magic_link_token,
                ),
                now=now,
                connection=connection,
            )
        except AuthFlowError as exc:
            pending_error = exc
            invitation = None

        if pending_error is not None or invitation is None:
            user_id = ""
            session_id = ""
            company_id = ""
        else:
            # 首次激活是 company / owner / user_company_access 的唯一创建入口；
            # invitation 一旦 activated，会被状态机拒绝重放，不再补签新 session。
            existing_user = find_user_by_email_global(
                connection=connection,
                email=str(invitation["target_email"]),
            )
            if existing_user is not None:
                pending_error = AuthFlowError(
                    status_code=409,
                    detail="email has already been activated",
                )
                user_id = ""
                session_id = ""
                company_id = ""
            else:
                company_id = generate_short_id("company")
                user_id = generate_short_id("user")
                create_company_shell(
                    connection=connection,
                    company_id=company_id,
                    company_name=request.company_name.strip(),
                )
                # 企业激活必须同时初始化企业主数据和会计画像：`companies`
                # 现在既保存展示主数据，也保存设置页读取的 workspace 级字段；
                # `company_accounting_profiles` 则继续承担分类/报表/期间计算的
                # 会计画像入口。两者必须在同一事务内写入，避免出现“租户已创建、
                # 但 profile 或设置字段仍缺失”的半初始化状态。
                upsert_company_accounting_profile(
                    connection=connection,
                    company_id=company_id,
                    industry_type=main_business_code,
                    updated_at=now,
                )
                create_or_update_user(
                    connection=connection,
                    user_id=user_id,
                    email=str(invitation["target_email"]),
                    name=_name_from_email(str(invitation["target_email"])),
                    last_login_at=now,
                )
                update_company_consent(
                    connection=connection,
                    company_id=company_id,
                    consent_agreed_at=now,
                )
                update_company_profile(
                    connection=connection,
                    company_id=company_id,
                    main_business_code=main_business_code,
                    company_scale_code=company_scale_code,
                    default_locale=default_locale,
                    updated_at=now,
                )
                upsert_user_company_access(
                    connection=connection,
                    access_id=generate_short_id("access"),
                    company_id=company_id,
                    user_id=user_id,
                    role=AppRole.OWNER.value,
                    granted_at=now,
                )
                session_id = generate_session_id()
                create_session(
                    connection=connection,
                    payload={
                        "id": session_id,
                        "company_id": company_id,
                        "actor_id": user_id,
                        "actor_type": "user",
                        "channel": Channel.DESKTOP.value,
                        "expires_at": expires_at,
                        "created_at": now,
                    },
                )
                # 激活成功后不删除 invitation，而是推进到 activated 并回填
                # company_id。这样平台后续可以直接基于邀请表统计发放量、
                # 激活量和转化率，同时 `pending` 索引仍然保证活跃邀请码唯一。
                update_invitation(
                    connection=connection,
                    invitation_id=str(invitation["id"]),
                    values={
                        "status": "activated",
                        "company_id": company_id,
                        "updated_at": now,
                    },
                )
                insert_audit_log(
                    connection=connection,
                    company_id=company_id,
                    actor_id=user_id,
                    actor_role=AppRole.OWNER.value,
                    action="auth.activation.complete",
                    object_type="company_invitation",
                    object_id=str(invitation["id"]),
                    request_source=RequestSource.PAGE_ACTION,
                )
    if pending_error is not None or invitation is None:
        raise pending_error or AuthFlowError(status_code=404, detail="invitation was not found")

    return ActivationCompleteResponseContract(
        status="activated",
        session_id=session_id,
        expires_at=expires_at.isoformat(),
        company_id=company_id,
        user_id=user_id,
        email=str(invitation["target_email"]),
    )


def issue_login_challenge(
    request: LoginChallengeIssueRequestContract,
    *,
    public_web_base_url: str | None = None,
) -> LoginChallengeIssueResponseContract:
    """签发邮箱验证码或 Magic Link 登录挑战。

    Args:
        request: 登录挑战请求，包含邮箱和挑战类型。

    Returns:
        挑战签发结果；对不存在邮箱也返回 accepted，以避免泄露账户存在性。

    Raises:
        AuthFlowError: 当邮箱格式非法或挑战类型不支持时抛出。
    """

    normalized_email = _normalize_email(request.email)
    if not EMAIL_PATTERN.match(normalized_email):
        raise AuthFlowError(status_code=400, detail="invalid email")
    if request.challenge_type not in {"email_code", "magic_link"}:
        raise AuthFlowError(status_code=400, detail="unsupported challenge type")

    now = datetime.now(UTC)
    user_payload: RowMapping | None = None
    access_payload: RowMapping | None = None
    with get_engine().begin() as connection:
        user_payload = find_user_by_email_global(connection=connection, email=normalized_email)
        if user_payload is not None and bool(user_payload.get("is_active")) is False:
            user_payload = None
        if user_payload is not None:
            access_payload = find_primary_user_company_access_for_user(
                connection=connection,
                user_id=str(user_payload["id"]),
            )
        if user_payload is None or access_payload is None:
            # 对未知邮箱走静默 accepted，避免把“账号存在性”暴露给外部调用方。
            _log_pre_auth_event(
                event_type="auth.login_challenge.unknown_email",
                email=normalized_email,
                challenge_type=request.challenge_type,
            )
            return LoginChallengeIssueResponseContract(
                status="accepted",
                email=normalized_email,
                challenge_type=request.challenge_type,
                preview_code=None,
                preview_magic_link_token=None,
            )

        existing = find_active_login_challenge(
            connection=connection,
            company_id=str(access_payload["company_id"]),
            email=normalized_email,
            challenge_type=request.challenge_type,
            status=LOGIN_CHALLENGE_ACTIVE_STATUS,
        )
        if existing is not None and not _is_expired(existing["expires_at"], now=now):
            existing_delivery_count = int(existing["delivery_count"] or 1)
            existing_last_sent_at = _to_utc_datetime(existing["last_sent_at"])
            existing_cooldown_seconds = _login_challenge_cooldown_seconds(
                existing_delivery_count,
            )
            if existing_last_sent_at is not None:
                resend_available_at = existing_last_sent_at + timedelta(
                    seconds=existing_cooldown_seconds,
                )
                if now < resend_available_at:
                    # 冷却期内不刷新 secret，也不递增 delivery_count；响应继续保持
                    # 模糊 accepted，不向前端暴露真实冷却窗口或验证码有效期。
                    # AI 编辑注释：当前 Demo 登录接口要求 `preview_code` 默认可见。
                    # 冷却期复用同一条有效 challenge 时不能生成新验证码，但可以回传
                    # 这条仍可校验的既有邮箱验证码，保证接口调用方不会拿到空值。
                    existing_secret = existing["secret_hash"]
                    existing_preview_code = (
                        str(existing_secret)
                        if (
                            request.challenge_type == "email_code"
                            and existing_secret is not None
                        )
                        else None
                    )
                    return LoginChallengeIssueResponseContract(
                        status="accepted",
                        email=normalized_email,
                        challenge_type=request.challenge_type,
                        preview_code=existing_preview_code,
                        preview_magic_link_token=None,
                    )
        raw_secret: str
        delivery_code: str | None = None
        delivery_magic_link_url: str | None = None
        login_code_debug_log_enabled = (
            request.challenge_type == "email_code" and is_login_code_preview_enabled()
        )
        if request.challenge_type == "email_code":
            raw_secret = generate_email_code()
            delivery_code = raw_secret
        else:
            raw_secret = generate_magic_link_token()
            # AI 编辑注释：登录 Magic Link 与邀请链接共用同一 Web base URL 规则，
            # 确保用户从哪个页面触发邮件，邮件回跳就落回同一个 Web origin。
            delivery_magic_link_url = build_login_magic_link_url(
                email=normalized_email,
                magic_link_token=raw_secret,
                public_web_base_url=public_web_base_url,
            )
        challenge_id = generate_short_id("challenge")
        delivery_count = int(existing["delivery_count"] or 1) + 1 if existing is not None else 1
        if existing is not None:
            # 这里必须先把旧 challenge 退役，再插入新的活跃 challenge：
            # 1. 旧记录若仍是 issued，会命中“同公司+邮箱+类型只能有一个活跃 challenge”
            #    的唯一索引，导致新 challenge 无法落库；
            # 2. 但又不能在新行入库前就回写 superseded_by_challenge_id，否则
            #    Postgres 会因为自引用外键目标尚不存在而报错。
            # 因此 supersede 过程必须拆成两步 update，中间夹着 create。
            update_login_challenge(
                connection=connection,
                challenge_id=str(existing["id"]),
                values={
                    "status": "superseded",
                },
            )
        expires_at = now + LOGIN_CHALLENGE_TTL
        create_login_challenge(
            connection=connection,
            payload={
                "id": challenge_id,
                "company_id": str(access_payload["company_id"]),
                "user_id": str(user_payload["id"]),
                "email": normalized_email,
                "challenge_type": request.challenge_type,
                # `secret_hash` 是历史列名。本次需求明确要求所有新
                # challenge 都直接落用户最终提交时要校验的明文 secret；
                # preview 开关只允许影响“接口是否回显验证码”，不能再影响
                # 数据库持久化语义，否则同一条登录链路会在不同环境里走出两套
                # 校验规则，导致排障与回归验证口径不一致。
                "secret_hash": build_login_challenge_secret_value(raw_secret),
                "status": LOGIN_CHALLENGE_ACTIVE_STATUS,
                "expires_at": expires_at,
                "attempt_count": 0,
                "max_attempts": LOGIN_CHALLENGE_MAX_ATTEMPTS,
                "delivery_count": delivery_count,
                "last_sent_at": now,
                "created_at": now,
            },
        )
        if existing is not None:
            # replacement challenge 已经真实落库后，旧 challenge 才允许回写
            # superseded_by_challenge_id。这样既满足自引用 FK，又保留旧记录
            # 可追溯到哪一次重新签发替换了它。
            update_login_challenge(
                connection=connection,
                challenge_id=str(existing["id"]),
                values={
                    "superseded_by_challenge_id": challenge_id,
                },
            )
        try:
            # 登录 secret 与邀请 secret 一样只经过邮件投递边界；投递失败时
            # 回滚本次 challenge，避免数据库留下用户永远收不到的活跃 secret。
            send_login_challenge_email(
                target_email=normalized_email,
                challenge_type=request.challenge_type,
                expires_at=expires_at,
                code=delivery_code,
                magic_link_url=delivery_magic_link_url,
            )
        except Exception as exc:  # noqa: BLE001 - 邮件 adapter 边界需要收敛任意异常。
            raise AuthFlowError(
                status_code=503,
                detail="login challenge delivery failed",
            ) from exc
        if login_code_debug_log_enabled:
            # 只有在本地调试预览模式里，才允许把明文验证码写入应用日志。
            # 这里故意放在 challenge 落库且邮件发送成功之后，确保：
            # 1. unknown email 这类静默 accepted 路径不会泄露任何不存在账号的验证码；
            # 2. 投递失败的异常路径不会把一个最终无效的验证码写进日志，避免排障时误用。
            logger.info(
                "debug preview login code issued email=%s challenge_id=%s code=%s",
                normalized_email,
                challenge_id,
                delivery_code,
            )

    # AI 编辑注释：`preview_code` 现在是封闭 Demo 登录体验的默认返回字段，
    # 不再依赖 `KEEYA_AUTH_DEBUG_LOGIN_CODE_PREVIEW`；该环境变量只继续控制是否
    # 写明文验证码日志。未知邮箱仍在上方提前返回空值，避免账号枚举。
    preview_code = delivery_code if request.challenge_type == "email_code" else None

    return LoginChallengeIssueResponseContract(
        status="accepted",
        email=normalized_email,
        challenge_type=request.challenge_type,
        preview_code=preview_code,
        preview_magic_link_token=None,
    )


def verify_login_challenge(
    request: LoginChallengeVerifyRequestContract,
) -> LoginChallengeVerifyResponseContract:
    """校验登录挑战，并在成功后签发会话。

    Args:
        request: 用户提交的挑战校验请求。

    Returns:
        校验通过后签发的会话信息。

    Raises:
        AuthFlowError: 当挑战不存在、已过期、已失效或明文 secret 不匹配时抛出。
    """

    normalized_email = _normalize_email(request.email)
    if request.challenge_type not in {"email_code", "magic_link"}:
        raise AuthFlowError(status_code=400, detail="unsupported challenge type")
    raw_secret = (
        request.code.strip() if request.code is not None else request.magic_link_token or ""
    )
    if not raw_secret:
        raise AuthFlowError(status_code=400, detail="login challenge secret is required")

    now = datetime.now(UTC)
    expires_at = now + SESSION_TTL
    # 校验阶段必须与签发阶段共享同一套“明文落库、明文比对”规则，
    # 这样 preview 开关、邮件模式或运行环境都不会改变 challenge 的验证路径。
    persisted_secret = build_login_challenge_secret_value(raw_secret)
    pending_error: AuthFlowError | None = None
    with get_engine().begin() as connection:
        user_payload = find_user_by_email_global(connection=connection, email=normalized_email)
        if user_payload is not None and bool(user_payload.get("is_active")) is False:
            user_payload = None
        if user_payload is None:
            _log_pre_auth_event(
                event_type="auth.login_challenge.verify_unknown_email",
                email=normalized_email,
                challenge_type=request.challenge_type,
            )
            raise AuthFlowError(status_code=401, detail="invalid login challenge")
        access_payload = find_primary_user_company_access_for_user(
            connection=connection,
            user_id=str(user_payload["id"]),
        )
        if access_payload is None:
            raise AuthFlowError(status_code=401, detail="invalid login challenge")

        active_challenge = find_active_login_challenge(
            connection=connection,
            company_id=str(access_payload["company_id"]),
            email=normalized_email,
            challenge_type=request.challenge_type,
            status=LOGIN_CHALLENGE_ACTIVE_STATUS,
        )
        matched_challenge = find_login_challenge_by_persisted_secret(
            connection=connection,
            email=normalized_email,
            challenge_type=request.challenge_type,
            persisted_secret=persisted_secret,
        )
        # 如果 secret 曾经存在但当前已是终态，要明确给出“已失效”而不是继续按不存在处理。
        if matched_challenge is not None and str(matched_challenge["status"]) in (
            "consumed",
            "superseded",
            *LOGIN_CHALLENGE_TERMINAL_STATUSES,
        ):
            raise AuthFlowError(status_code=401, detail="login challenge is no longer active")
        if active_challenge is None:
            raise AuthFlowError(status_code=401, detail="invalid login challenge")
        if _is_expired(active_challenge["expires_at"], now=now):
            # 过期在校验时落库，保证后续读取不再把它当作 issued。
            update_login_challenge(
                connection=connection,
                challenge_id=str(active_challenge["id"]),
                values={"status": "expired"},
            )
            pending_error = AuthFlowError(status_code=401, detail="login challenge has expired")
            session_id = ""
        elif not login_challenge_secret_matches(
            raw_secret=raw_secret,
            persisted_secret=str(active_challenge["secret_hash"]),
        ):
            # 校验失败会增加 attempt_count；到达上限后推进到 attempts_exhausted。
            next_attempt_count = int(active_challenge["attempt_count"]) + 1
            values: dict[str, object] = {"attempt_count": next_attempt_count}
            if next_attempt_count >= int(active_challenge["max_attempts"]):
                values["status"] = "attempts_exhausted"
            update_login_challenge(
                connection=connection,
                challenge_id=str(active_challenge["id"]),
                values=values,
            )
            pending_error = AuthFlowError(status_code=401, detail="invalid login challenge")
            session_id = ""
        else:
            # AI 编辑注释：成功分支不再把验证码记录标记为 consumed 后长期保留。
            # 本事务先签发 session、更新用户登录时间并写审计，再物理删除 challenge；
            # 这样既保证登录闭环可追溯，又避免已使用的明文 secret 留在
            # auth_login_challenges 表中被后续读取或重放。
            session_id = generate_session_id()
            create_session(
                connection=connection,
                payload={
                    "id": session_id,
                    "company_id": str(access_payload["company_id"]),
                    "actor_id": str(user_payload["id"]),
                    "actor_type": "user",
                    "channel": Channel.DESKTOP.value,
                    "expires_at": expires_at,
                    "created_at": now,
                },
            )
            touch_user_last_login(
                connection=connection,
                user_id=str(user_payload["id"]),
                last_login_at=now,
            )
            insert_audit_log(
                connection=connection,
                company_id=str(access_payload["company_id"]),
                actor_id=str(user_payload["id"]),
                actor_role=str(access_payload["role"]),
                action="auth.login.verify",
                object_type="auth_login_challenge",
                object_id=str(active_challenge["id"]),
                request_source=RequestSource.PAGE_ACTION,
            )
            delete_login_challenge(
                connection=connection,
                challenge_id=str(active_challenge["id"]),
            )
    if pending_error is not None:
        raise pending_error

    return LoginChallengeVerifyResponseContract(
        status="authenticated",
        session_id=session_id,
        expires_at=expires_at.isoformat(),
        company_id=str(access_payload["company_id"]),
        user_id=str(user_payload["id"]),
        email=normalized_email,
    )


def logout(auth_context: AuthContext) -> LogoutResponseContract:
    """撤销当前 session，并补写审计轨迹。

    Args:
        auth_context: 已解析完成的请求身份上下文。

    Returns:
        固定返回 ``revoked`` 状态，便于前端统一处理。

    Raises:
        AuthFlowError: 当目标 session 不存在时抛出。
    """

    now = datetime.now(UTC)
    with get_engine().begin() as connection:
        session_row = find_session_by_id_for_update(
            connection=connection,
            session_id=auth_context.session_id.raw,
        )
        if session_row is None:
            raise AuthFlowError(status_code=401, detail="session not found")
        revoke_session(
            connection=connection,
            session_id=auth_context.session_id.raw,
            revoked_at=now,
        )
        insert_audit_log(
            connection=connection,
            company_id=auth_context.company_id,
            actor_id=auth_context.actor_id,
            actor_role=auth_context.role.value,
            action="auth.logout",
            object_type="session",
            object_id=auth_context.session_id.raw,
            request_source=auth_context.request_source,
        )
    return LogoutResponseContract(status="revoked")


def _load_invitation(
    *,
    request: InvitationResolveRequestContract,
    now: datetime,
    connection: Connection,
) -> RowMapping:
    """读取 invitation，并执行状态机约束校验。

    Args:
        request: invitation locator。
        request: invitation 定位信息。
        now: 当前 UTC 时间，用于过期判断。
        connection: 当前事务连接。

    Returns:
        满足当前操作要求的 invitation 行。

    Raises:
        AuthFlowError: 当 invitation 不存在、已过期或状态不允许继续时抛出。
    """

    invitation = _find_invitation(connection=connection, request=request)
    if invitation is None:
        raise AuthFlowError(status_code=404, detail="invitation was not found")
    if _is_expired(invitation["expires_at"], now=now):
        update_invitation(
            connection=connection,
            invitation_id=str(invitation["id"]),
            values={
                "status": "expired",
                "updated_at": now,
            },
        )
        raise AuthFlowError(status_code=410, detail="invitation has expired")
    status = str(invitation["status"])
    if status not in INVITATION_ACTIVE_STATUSES:
        # 邀请记录现在要保留用于统计，因此重复激活不再表现成
        # “查无此记录”，而是明确提示该记录已不处于可继续的活跃态。
        raise AuthFlowError(status_code=409, detail="invitation is not active")
    return invitation


def _find_invitation(
    *,
    connection: Connection,
    request: InvitationResolveRequestContract,
) -> RowMapping | None:
    """按邀请码或 Magic Link token 查找 invitation。

    Raises:
        AuthFlowError: 当请求没有提供任何定位信息时抛出。
    """

    if request.invite_code is not None:
        return find_invitation_by_code(
            connection=connection,
            invite_code_digest=build_invite_code_digest(request.invite_code),
        )
    if request.magic_link_token is not None:
        payload = parse_invitation_magic_link_token(request.magic_link_token)
        if payload is None:
            return None
        invitation = find_invitation_by_code(
            connection=connection,
            invite_code_digest=payload.invite_code_digest,
        )
        if invitation is None:
            return None
        if not magic_link_token_matches_invitation(
            token=request.magic_link_token,
            invitation=invitation,
        ):
            return None
        return invitation
    raise AuthFlowError(status_code=400, detail="invitation locator is required")


def _normalize_email(email: str) -> str:
    """把邮箱文本归一为适合大小写无关比较的形式。"""

    return email.strip().lower()


def _name_from_email(email: str) -> str:
    """Generate a readable initial owner name from the invited email.

    激活表单目前没有单独联系人姓名字段，因此 owner 用户名从邮箱 local-part
    派生；只影响展示，不参与权限或身份判断，后续用户资料页可以覆盖。
    """

    local_part = email.split("@", 1)[0]
    words = [part for part in re.split(r"[._+-]+", local_part) if part]
    if not words:
        return email
    return " ".join(word[:1].upper() + word[1:] for word in words)


def _is_expired(raw_expires_at: object, *, now: datetime) -> bool:
    """判断给定过期时间是否已经早于当前时刻。"""

    if raw_expires_at is None:
        return False
    expires_at = _to_utc_datetime(raw_expires_at)
    if expires_at is None:
        return False
    return expires_at <= now


def _to_utc_datetime(raw_value: object) -> datetime | None:
    """把数据库中的日期时间值归一为带时区的 UTC 时间。"""

    if raw_value is None:
        return None
    if isinstance(raw_value, datetime):
        value = raw_value
    else:
        value = datetime.fromisoformat(str(raw_value))
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _login_challenge_cooldown_seconds(delivery_count: int) -> int:
    """根据成功投递次数返回当前挑战的重发冷却窗口秒数。"""

    # delivery_count 表示已经真正签发/投递的次数；冷却窗口随次数递增，
    # 超出配置后使用最后一档，避免恶意连点导致无限制地刷新验证码。
    max_index = len(LOGIN_CHALLENGE_COOLDOWN_SECONDS_BY_DELIVERY_COUNT) - 1
    index = max(0, min(delivery_count - 1, max_index))
    return LOGIN_CHALLENGE_COOLDOWN_SECONDS_BY_DELIVERY_COUNT[index]


def _to_iso(raw_value: object) -> str:
    """把日期时间类值转换为 contract（API 响应契约）使用的 ISO-8601 字符串。"""

    if isinstance(raw_value, datetime):
        return raw_value.isoformat()
    return str(raw_value)


def _log_pre_auth_event(
    *,
    event_type: str,
    email: str,
    challenge_type: str,
) -> None:
    """把匿名预认证拒绝路径记录为结构化应用日志。

    这里刻意不写 ``audit_logs``，因为在用户尚未完成身份确认前，
    失败路径只需要运维可观察性，不应扩大正式审计边界。
    """

    # 预认证 deny-path 只记结构化应用日志，不写 audit_logs，
    # 避免为了匿名失败路径扩大 DB 审计语义边界。
    logger.info(
        event_type,
        extra={
            "auth_email": email,
            "challenge_type": challenge_type,
        },
    )
