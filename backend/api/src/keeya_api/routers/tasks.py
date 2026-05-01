from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status

from keeya_api.application.task_inbox import (
    TaskInboxItemNotFoundError,
    get_task_inbox_item,
    list_task_inbox,
)
from keeya_api.application.task_inbox_models import (
    TaskInboxItemContract,
    TaskInboxListResponseContract,
)
from keeya_api.application.task_inbox_visibility import TaskInboxSurfaceMismatchError
from keeya_api.auth import auth_guard
from keeya_contracts.auth import AuthContext

router = APIRouter(prefix="/tasks", tags=["tasks"])
TASK_INBOX_AUTH = Depends(auth_guard(required_actions=("task.view_self",), share_mode="deny"))


@router.get("/inbox", response_model=TaskInboxListResponseContract)
def list_inbox_tasks(
    surface: Literal["desktop", "teams"] | None = Query(None),
    item_status: Literal["abnormal"] | None = Query(None),
    page: int = Query(default=1, ge=1),
    page_size: int | None = Query(default=None, ge=1, le=100),
    job_type: str | None = Query(default=None),
    assignee_scope: Literal["assigned_to_me", "role_queue"] | None = Query(default=None),
    search: str | None = Query(default=None),
    auth_context: AuthContext = TASK_INBOX_AUTH,
) -> TaskInboxListResponseContract:
    """读取当前用户的统一任务 Inbox。"""

    # router 只负责鉴权依赖和 HTTP 错误映射；任务可见性、版本
    # 去重、abnormal 过滤与 action token 暴露全部在 application 层完成，
    # 避免 handler 堆业务逻辑。
    try:
        return list_task_inbox(
            auth_context=auth_context,
            surface=surface,
            item_status=item_status,
            page=page,
            page_size=page_size,
            job_type=job_type,
            assignee_scope=assignee_scope,
            search=search,
        )
    except TaskInboxSurfaceMismatchError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="surface is not compatible with authenticated channel",
        ) from exc


@router.get("/inbox/{item_id}", response_model=TaskInboxItemContract)
def get_inbox_task(
    item_id: str,
    surface: Literal["desktop", "teams"] | None = Query(None),
    ref_type: Literal["notification", "job", "work_item"] | None = Query(None),
    message_version: int | None = Query(None, ge=1),
    auth_context: AuthContext = TASK_INBOX_AUTH,
) -> TaskInboxItemContract:
    """读取单条 Inbox 任务详情，兼容旧 notification/job/work item 入口。"""

    try:
        return get_task_inbox_item(
            auth_context=auth_context,
            item_id=item_id,
            surface=surface,
            ref_type=ref_type,
            message_version=message_version,
        )
    except TaskInboxSurfaceMismatchError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="surface is not compatible with authenticated channel",
        ) from exc
    except TaskInboxItemNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="task inbox item not found",
        ) from exc
