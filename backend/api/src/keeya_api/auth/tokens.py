"""Auth real-flow 使用的令牌与标识生成辅助函数。

这里仅放纯计算/生成型方法，不耦合数据库、事务或业务状态，
便于测试和在 service 层复用。
"""

from __future__ import annotations

import hashlib
import secrets
from hmac import compare_digest

from keeya_api.auth.constants import SESSION_ID_PREFIX


def build_login_challenge_secret_value(raw_secret: str) -> str:
    """生成登录挑战应写入数据库的密钥值。

    Args:
        raw_secret: 用户邮件里看到并输入的原始验证码或 token。

    Returns:
        应写入 `auth_login_challenges.secret_hash` 列的持久化值。

    `secret_hash` 是历史列名；本次需求明确要求新 challenge
    直接落用户提交时要校验的明文 secret。这里故意不再引入环境开关，
    让签发与校验在所有环境里都共享同一套持久化语义，避免“某些环境落 hash、
    某些环境落明文”导致排障和回归验证口径分叉。
    """

    return raw_secret


def login_challenge_secret_matches(
    *,
    raw_secret: str,
    persisted_secret: str,
) -> bool:
    """判断用户提交的登录密钥是否与数据库中的持久化值匹配。

    Args:
        raw_secret: 用户本次提交的验证码或 token 明文。
        persisted_secret: 数据库列里当前保存的值。

    Returns:
        ``True`` 表示校验通过；``False`` 表示明文不匹配。
    """

    return compare_digest(persisted_secret, raw_secret)


def generate_invite_code() -> str:
    """生成供人工输入的全大写邀请码。

    Returns:
        8 位十六进制大写邀请码，兼顾人工输入长度与演示可读性。
    """

    return secrets.token_hex(4).upper()


def generate_magic_link_token() -> str:
    """生成激活或登录 Magic Link 中承载的原始 token。

    Returns:
        URL 安全的随机字符串，适合直接拼到 query 参数中。
    """

    return secrets.token_urlsafe(24)


def generate_email_code() -> str:
    """生成固定宽度的 6 位邮件验证码。

    Returns:
        左侧补零后的 6 位数字字符串，便于用户在邮件中识别和输入。
    """

    return f"{secrets.randbelow(1_000_000):06d}"


def generate_short_id(prefix: str) -> str:
    """生成带稳定前缀的短业务 ID。

    Args:
        prefix: 业务实体前缀，例如 ``company``、``invite``、``user``。

    Returns:
        形如 ``prefix_<random>`` 的短 ID，用于 demo/轻量业务实体主键。
    """

    return f"{prefix}_{secrets.token_hex(8)}"


def generate_teams_binding_id(*, company_id: str, teams_user_id: str) -> str:
    """生成满足 `teams_user_bindings.id` 长度约束的稳定主键。

    Args:
        company_id: 当前租户 ID。
        teams_user_id: Teams/Graph 侧的用户标识。

    Returns:
        不超过 64 个字符的稳定 binding id。

    中文注释：
    旧实现直接把 `company_id + teams_user_id` 整段拼进主键。
    当公司 ID 变长、而 Graph user id 又常常接近 UUID 长度时，最终字符串会超过
    `teams_user_bindings.id VARCHAR(64)`，导致 resync/身份补绑在落库阶段直接报错。
    这里改成对“公司 + Teams 用户”做稳定摘要：
    1. 同一个逻辑绑定每次都会拿到同一个 ID，便于重试与排障；
    2. 主键长度固定且明显低于 64；
    3. 不再把原始外部标识直接暴露到数据库主键中。
    """

    digest = hashlib.sha256(f"{company_id}:{teams_user_id}".encode()).hexdigest()
    return f"binding_{digest[:24]}"


def build_teams_binding_source_id(
    *,
    teams_tenant_id: str | None,
    teams_object_id: str | None,
) -> str | None:
    """拼装 Teams 侧稳定外部身份键。

    Args:
        teams_tenant_id: Teams/Azure tenant id。
        teams_object_id: Graph user object id。

    Returns:
        当 `tid` 与 `oid` 都存在时，返回 `tid:oid`；否则返回 ``None``。

    中文注释：
    `teams_user_bindings.id` 是项目内部主键，只保证库内稳定；
    这里新增的 `binding_id` 则承载“Teams 外部身份真相”，便于：
    1. 在不同同步批次里稳定识别同一个外部用户；
    2. 后续审批链或组织关系按 `tid:oid` 串联上下级；
    3. 避免调用方再次拼装并散落同一规则。
    """

    normalized_tenant_id = str(teams_tenant_id or "").strip()
    normalized_object_id = str(teams_object_id or "").strip()
    if not normalized_tenant_id or not normalized_object_id:
        return None
    return f"{normalized_tenant_id}:{normalized_object_id}"


def generate_session_id() -> str:
    """生成兼容现有 auth 解析逻辑的 session 标识。

    Returns:
        形如 ``web:desktop:<random>`` 的 session 标识。
    """

    return f"{SESSION_ID_PREFIX}:{secrets.token_urlsafe(18)}"


def generate_teams_tab_session_id() -> str:
    """生成用于 Teams Personal Tab 的 session 标识。"""

    # 中文注释：Teams Personal Tab 不应该继续复用 `web:desktop:*` 这类桌面前缀，
    # 否则后续审计、memory scope 或跨端排障看到原始 session id 时会误判来源。
    # 这里单独固定为 `teams:tab:*`，让“宿主来自 Teams Personal Tab”在日志和
    # 调试输出里一眼可见，同时仍兼容现有 `namespace:subject:opaque_id` 解析规则。
    return f"teams:tab:{secrets.token_urlsafe(18)}"
