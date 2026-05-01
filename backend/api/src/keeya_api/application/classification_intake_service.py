"""PRD09 分类批处理 intake guard 服务。

AI 拆分将批量分类入口的 company scope 与执行者权限 backstop 放在这里。
这些 guard 只校验正式 AuthContext 和请求 company_id，不从聊天文本、页面状态或
临时缓存推断分类任务权限。
"""

from __future__ import annotations

from fastapi import HTTPException, status

from keeya_contracts.auth import AuthContext
from keeya_domain import AppRole


def assert_company_scope(*, auth_context: AuthContext, company_id: str) -> None:
    """阻止非 system actor 跨 company 触发 PRD09 分类任务。"""

    if auth_context.role is AppRole.SYSTEM:
        return
    if company_id != auth_context.company_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="request company_id does not match auth context",
        )


def assert_classification_batch_actor(*, auth_context: AuthContext) -> None:
    """批量分类只允许 finance/system，并拒绝 share-scoped session。"""

    if auth_context.share_scope is not None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="share scoped session cannot access this route",
        )
    if "classification.run" not in auth_context.allowed_actions:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="required action is not allowed",
        )
    if auth_context.role not in {AppRole.FINANCE, AppRole.SYSTEM}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="write access is restricted for this target",
        )
