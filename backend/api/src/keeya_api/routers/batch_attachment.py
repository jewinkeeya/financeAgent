from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, ConfigDict

from keeya_api.application.batch_attachment import (
    BatchAttachmentApplicationError,
    BatchAttachmentConflictError,
    BatchAttachmentNotFoundError,
    get_batch_attachment_summary,
    process_batch_attachments,
)
from keeya_api.auth.dependencies import AUTH_CONTEXT_DEPENDENCY
from keeya_contracts.auth import AuthContext
from keeya_domain import AppRole, Channel, SourceChannel

router = APIRouter(prefix="/batch-attachments", tags=["batch-attachments"])

BATCH_ATTACHMENT_AUTH = AUTH_CONTEXT_DEPENDENCY


class BatchAttachmentProcessRequestModel(BaseModel):
    # 运行时仍用 application 层返回结构化 BATCH_ID_REQUIRED，避免 FastAPI 默认
    # validation error 破坏桌面端错误码；OpenAPI schema 通过 required 显式标注该字段必填。
    model_config = ConfigDict(
        json_schema_extra={
            "required": [
                "source_file_ids",
                "source_batch_id",
                "source_channel",
                "actor_id",
                "role",
                "channel",
                "company_id",
            ]
        }
    )

    source_file_ids: list[str]
    source_batch_id: str | None = None
    source_channel: SourceChannel
    actor_id: str
    role: str
    channel: Channel
    locale: str | None = None
    company_id: str


class BatchAttachmentItemModel(BaseModel):
    file_id: str
    status: Literal["processing", "confirmed", "requires_user_action", "failed"]
    job_ref: str
    next_action: str | None = None
    error_code: str | None = None
    failure_reason: str | None = None


class BatchAttachmentSummaryModel(BaseModel):
    source_batch_id: str
    status: Literal["processing", "completed"]
    total_files: int
    auto_confirmed_count: int
    requires_user_action_count: int
    failed_count: int
    processing_count: int
    items: list[BatchAttachmentItemModel]


@router.post(
    "/process",
    response_model=BatchAttachmentSummaryModel,
    status_code=status.HTTP_202_ACCEPTED,
)
def process_batch_attachment_documents(
    request: BatchAttachmentProcessRequestModel,
    auth_context: AuthContext = BATCH_ATTACHMENT_AUTH,
) -> BatchAttachmentSummaryModel:
    _assert_batch_auth_allowed(auth_context)
    _assert_batch_request_auth_match(
        actor_id=request.actor_id,
        role=request.role,
        channel=request.channel,
        company_id=request.company_id,
        auth_context=auth_context,
    )
    if request.source_channel is not SourceChannel.DESKTOP:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "message": "batch attachment process requires desktop source channel",
                "reason_code": "SOURCE_CHANNEL_INVALID",
            },
        )
    try:
        summary = process_batch_attachments(
            source_file_ids=request.source_file_ids,
            source_batch_id=request.source_batch_id,
            source_channel=request.source_channel,
            actor_id=request.actor_id,
            role=request.role,
            channel=request.channel,
            locale=request.locale,
            company_id=request.company_id,
            auth_context=auth_context,
        )
    except BatchAttachmentConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"message": str(exc), "reason_code": exc.reason_code},
        ) from exc
    except BatchAttachmentApplicationError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"message": str(exc), "reason_code": exc.reason_code},
        ) from exc
    return BatchAttachmentSummaryModel.model_validate(summary)


@router.get(
    "/{source_batch_id}",
    response_model=BatchAttachmentSummaryModel,
)
def get_batch_attachment_documents(
    source_batch_id: str,
    auth_context: AuthContext = BATCH_ATTACHMENT_AUTH,
) -> BatchAttachmentSummaryModel:
    _assert_batch_auth_allowed(auth_context)
    try:
        summary = get_batch_attachment_summary(
            source_batch_id=source_batch_id,
            auth_context=auth_context,
        )
    except BatchAttachmentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"message": str(exc), "reason_code": exc.reason_code},
        ) from exc
    except BatchAttachmentApplicationError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"message": str(exc), "reason_code": exc.reason_code},
        ) from exc
    return BatchAttachmentSummaryModel.model_validate(summary)


def _assert_batch_auth_allowed(auth_context: AuthContext) -> None:
    # PRD 08 将批量凭证处理限定为桌面端财务工作台能力。老板只读、
    # 员工和 Teams Bot 上传入口都不能复用这个企业级批量接口，否则会绕开角色边界。
    if auth_context.role is not AppRole.FINANCE or auth_context.channel is not Channel.DESKTOP:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "message": "batch attachment process requires finance desktop context",
                "reason_code": "BATCH_FORBIDDEN",
            },
        )


def _assert_batch_request_auth_match(
    *,
    actor_id: str,
    role: str,
    channel: Channel,
    company_id: str,
    auth_context: AuthContext,
) -> None:
    # 批量端点会创建 parent batch job 并批量复用 invoice_ocr job，body 中的
    # 身份镜像必须和 header 恢复出的 AuthContext 一致，避免跨公司或跨角色复用 batch id。
    if (
        actor_id != auth_context.actor_id
        or role != auth_context.role.value
        or channel is not auth_context.channel
        or company_id != auth_context.company_id
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "message": "batch attachment request auth fields do not match context",
                "reason_code": "BATCH_FORBIDDEN",
            },
        )
