"""鉴权模块对外导出入口。

该入口统一暴露鉴权上下文解析、路由依赖和 real-flow 相关服务函数，
方便 router / tests 只从一个稳定模块导入所需能力。
"""

from keeya_api.auth.dependencies import auth_guard, get_auth_context
from keeya_api.auth.real_flow import (
    AuthFlowError,
    complete_activation,
    issue_invitation,
    issue_login_challenge,
    logout,
    resolve_invitation,
    verify_login_challenge,
)
from keeya_api.auth.service import (
    AuthContextError,
    bootstrap_teams_tab_session,
    build_auth_session_context,
    resolve_session_auth_context,
    resolve_request_auth_context,
    resolve_teams_identity,
)

__all__ = [
    "AuthFlowError",
    "AuthContextError",
    "auth_guard",
    "build_auth_session_context",
    "bootstrap_teams_tab_session",
    "complete_activation",
    "get_auth_context",
    "issue_invitation",
    "issue_login_challenge",
    "logout",
    "resolve_session_auth_context",
    "resolve_request_auth_context",
    "resolve_invitation",
    "resolve_teams_identity",
    "verify_login_challenge",
]
