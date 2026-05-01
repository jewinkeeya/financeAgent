"""鉴权运行时配置常量。

本模块集中维护正式会话恢复链路使用的标准请求头，避免在 service / router
中散落字符串字面量，降低拼写错误和跨模块漂移风险。
"""

from __future__ import annotations

from os import environ
from urllib.parse import urlparse

from keeya_api.application.approval_mail_delivery_config import (
    load_aliyun_mail_config,
    load_smtp_mail_config,
    normalize_provider,
    resolve_mail_provider,
)

# runtime 鉴权已经统一为“只接受真实 session”，因此这里只保留
# 正式链路仍在使用的标准请求头；旧的 local 调试头不再作为服务端真相源。
SESSION_ID_HEADER = "X-Keeya-Session-Id"
REQUEST_SOURCE_HEADER = "X-Keeya-Request-Source"
AUTH_MAIL_MODE_ENV = "KEEYA_AUTH_MAIL_MODE"
AUTH_DEBUG_LOGIN_CODE_PREVIEW_ENV = "KEEYA_AUTH_DEBUG_LOGIN_CODE_PREVIEW"
TEAMS_TAB_SSO_AUDIENCE_ENV = "KEEYA_TEAMS_SSO_AUDIENCE"
TEAMS_TAB_SSO_RESOURCE_ENV = "KEEYA_TEAMS_SSO_RESOURCE"
TEAMS_TAB_SSO_APP_ID_ENV = "KEEYA_TEAMS_SSO_APP_ID"
TEAMS_PUBLIC_WEB_BASE_URL_ENV = "KEEYA_PUBLIC_WEB_BASE_URL"
TEAMS_BOT_ID_ENV = "KEEYA_TEAMS_BOT_ID"


def _read_truthy_env(env_key: str, default: str = "false") -> bool:
    """读取布尔型环境变量，统一吸收大小写和空白差异。"""

    return environ.get(env_key, default).strip().lower() in {"1", "true", "yes", "on"}


def get_auth_mail_mode() -> str:
    """返回 auth 邮件投递模式。

    这里保留 auth 邮件投递与登录调试预览的配置读取能力；
    它只影响 delivery / debug preview，不会重新引入 runtime local auth fallback。
    """

    configured_mode = environ.get(AUTH_MAIL_MODE_ENV)
    if configured_mode is not None and configured_mode.strip():
        return configured_mode.strip().lower()

    # 未显式设置 `KEEYA_AUTH_MAIL_MODE` 时，默认复用 workflow.mail.provider。
    # 这样登录验证码链路和审批邮件链路共用同一套发送器配置，避免出现“审批已切到
    # aliyun，登录验证码仍停留 preview”这种配置漂移。
    # 同时这里会先检查 provider 的必要配置是否就绪；若未就绪就退回 preview，
    # 保证本地无密钥环境不会因为自动探测直接触发外部发送失败。
    provider = normalize_provider(resolve_mail_provider(None))
    if provider == "noop":
        return "noop"
    if provider == "aliyun":
        return "aliyun" if load_aliyun_mail_config().is_available else "preview"
    if provider == "smtp":
        return "smtp" if load_smtp_mail_config().is_available else "preview"
    return "preview"


def is_login_code_preview_enabled() -> bool:
    """判断当前环境是否允许把登录验证码明文回传给本地调试端。"""

    return get_auth_mail_mode() in {"preview", "disabled", "noop"} and _read_truthy_env(
        AUTH_DEBUG_LOGIN_CODE_PREVIEW_ENV
    )


def get_teams_tab_sso_audiences() -> tuple[str, ...]:
    """返回 Teams Personal Tab SSO token 允许命中的 audience 列表。"""

    values: list[str] = []
    for env_key in (
        TEAMS_TAB_SSO_AUDIENCE_ENV,
        TEAMS_TAB_SSO_RESOURCE_ENV,
    ):
        raw_value = environ.get(env_key, "").strip()
        if raw_value and raw_value not in values:
            values.append(raw_value)
    derived_resource = _build_teams_tab_sso_resource_from_public_url()
    if derived_resource and derived_resource not in values:
        values.append(derived_resource)
    derived_bot_resource = _build_teams_tab_sso_bot_resource_from_public_url()
    if derived_bot_resource and derived_bot_resource not in values:
        values.append(derived_bot_resource)
    raw_app_id = environ.get(TEAMS_TAB_SSO_APP_ID_ENV, "").strip()
    if raw_app_id and raw_app_id not in values:
        values.append(raw_app_id)
    return tuple(values)


def _build_teams_tab_sso_resource_from_public_url() -> str | None:
    """从公开 Web 地址和 Teams SSO app id 派生当前 Personal Tab audience。"""

    public_web_base_url = environ.get(TEAMS_PUBLIC_WEB_BASE_URL_ENV, "").strip()
    sso_app_id = environ.get(TEAMS_TAB_SSO_APP_ID_ENV, "").strip()

    if not public_web_base_url or not sso_app_id:
        return None

    # 中文注释：Teams SSO 的 audience/resource 与 tab host 域名绑定。
    # 后端只从 `KEEYA_PUBLIC_WEB_BASE_URL` 派生当前 host，避免本地 dev tunnel 换域名后
    # 还依赖一份手写的 `KEEYA_TEAMS_SSO_RESOURCE`。显式 resource 仍作为兼容 audience
    # 保留，但不再是唯一真相源。
    parsed_url = urlparse(public_web_base_url if "://" in public_web_base_url else f"https://{public_web_base_url}")
    if not parsed_url.netloc:
        return None
    return f"api://{parsed_url.netloc}/{sso_app_id}"


def _build_teams_tab_sso_bot_resource_from_public_url() -> str | None:
    """从公开 Web 地址和 Bot app id 派生 Teams tab+bot SSO audience。"""

    public_web_base_url = environ.get(TEAMS_PUBLIC_WEB_BASE_URL_ENV, "").strip()
    bot_id = environ.get(TEAMS_BOT_ID_ENV, "").strip()

    if not public_web_base_url or not bot_id:
        return None

    # 中文注释：同一个 Teams app 同时声明 Personal Tab 与 Bot 时，Entra 的
    # Application ID URI 使用 `botid-<bot app id>` 后缀；后端必须把这个 audience
    # 放进允许列表，才能接受 Teams host 换回来的 SSO token。
    parsed_url = urlparse(public_web_base_url if "://" in public_web_base_url else f"https://{public_web_base_url}")
    if not parsed_url.netloc:
        return None
    return f"api://{parsed_url.netloc}/botid-{bot_id}"
