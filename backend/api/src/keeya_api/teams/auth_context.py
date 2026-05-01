"""Teams Bot 绑定记录到鉴权上下文的共享恢复逻辑。"""

from __future__ import annotations

from sqlalchemy.engine import RowMapping

from keeya_api.auth.policy import build_role_policy, normalize_role, parse_session_identifier
from keeya_api.auth.repository import load_user_company_access
from keeya_contracts.auth import AuthContext
from keeya_domain import ActorType, Channel, RequestSource


def build_team_bot_auth_context(existing_binding: RowMapping) -> AuthContext:
    """根据 Teams 绑定关系恢复统一 AuthContext。

    中文注释：
    Teams Bot、后台 OCR 回刷和后续审批卡更新都需要同一套“绑定记录 -> 用户权限”
    的恢复逻辑。如果每个入口各自拼装 AuthContext，很容易让角色、allowed_actions
    或 session_id 语义出现分叉，最终导致同一张审批单在不同入口下权限不一致。
    因此这里把恢复逻辑抽成共享 helper，所有 Teams 审批卡链路都复用它。
    """

    company_id = str(existing_binding["company_id"])
    user_id = str(existing_binding["user_id"])
    membership = load_user_company_access(company_id=company_id, user_id=user_id)
    if membership is None:
        raise RuntimeError("teams binding has no active membership")

    role = normalize_role(str(membership["role"]))
    policy = build_role_policy(role, share_scope=None)
    session_subject = _string_or_none(existing_binding["binding_id"]) or user_id
    raw_session_id = f"teams:team_bot:{session_subject}"

    # 中文注释：
    # 这里显式把 channel 固定为 `team_bot`、request_source 固定为 `CHAT`，
    # 让审批详情读取、草稿保存和卡片回刷都使用与真实 Teams 会话一致的权限模型。
    return AuthContext(
        user_id=user_id,
        actor_id=user_id,
        actor_type=ActorType.USER,
        company_id=company_id,
        role=role,
        data_scope=policy.data_scope,
        allowed_actions=policy.allowed_actions,
        llm_view_scope=policy.llm_view_scope,
        masking_policy=policy.masking_policy,
        channel=Channel.TEAM_BOT,
        session_id=parse_session_identifier(raw_session_id, Channel.TEAM_BOT),
        request_source=RequestSource.CHAT,
        share_scope=None,
    )


def _string_or_none(value: object) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None
