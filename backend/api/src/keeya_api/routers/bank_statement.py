"""银行流水任务路由。

本模块只负责 HTTP 入参与鉴权收口，不在 router 内堆叠 OCR、对账或分类逻辑。
关键目标是守住 auth_context 与请求体身份一致，并把不同人工动作稳定映射到应用层。
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict

from keeya_api.application.bank_statement import (
    BankStatementActionRequestContract,
    BankStatementBankAccountNotFoundError,
    BankStatementConflictError,
    BankStatementParseRequestContract,
    BankStatementSourceFileNotFoundError,
    BankStatementTaskAcceptedResponseContract,
    BankStatementTaskNotFoundError,
    BankStatementTaskSummaryResponseContract,
    BankStatementUserDecisionRequestContract,
    InvalidBankStatementRuntimeContextError,
    OcrPromptReferenceError,
    OcrPromptReferenceNotFoundError,
    get_bank_statement_task,
    submit_bank_statement_action,
    submit_bank_statement_parse,
    submit_bank_statement_user_decision,
)
from keeya_api.application.ocr_runtime import build_bank_statement_runtime_context
from keeya_api.application.source_file import (
    SourceFileApplicationError,
    download_source_file,
)
from keeya_api.application.task_action_token_validator import (
    is_action_lifecycle_reason,
    public_action_lifecycle_reason,
)
from keeya_api.auth import auth_guard
from keeya_api.infra.source_file_store import load_source_file_for_company
from keeya_contracts.auth import AuthContext
from keeya_domain import Channel, LlmViewScope, MaskingPolicy, RequiredActionType, SourceChannel
from keeya_skills.ingestion.bank_statement_pdf_text_extractor import (
    extract_bank_statement_pdf_text,
    fail_closed_pdf_snapshot_text,
)

router = APIRouter(prefix="/bank-statements", tags=["bank-statements"])
PARSE_BANK_STATEMENT_AUTH = Depends(
    auth_guard(
        required_actions=("ocr.confirm",),
        allowed_llm_scopes=(LlmViewScope.SUMMARY_ONLY, LlmViewScope.AUTHORIZED_DETAIL),
        allowed_masking_policies=(MaskingPolicy.NONE, MaskingPolicy.PARTIAL_MASK),
        share_mode="deny",
    )
)
GET_BANK_STATEMENT_TASK_AUTH = Depends(
    auth_guard(
        required_actions=("ocr.confirm",),
        allowed_llm_scopes=(LlmViewScope.SUMMARY_ONLY, LlmViewScope.AUTHORIZED_DETAIL),
        allowed_masking_policies=(MaskingPolicy.NONE, MaskingPolicy.PARTIAL_MASK),
        share_mode="deny",
    )
)
DECIDE_BANK_STATEMENT_AUTH = Depends(
    auth_guard(
        required_actions=("ocr.confirm",),
        allowed_llm_scopes=(LlmViewScope.SUMMARY_ONLY, LlmViewScope.AUTHORIZED_DETAIL),
        allowed_masking_policies=(MaskingPolicy.NONE, MaskingPolicy.PARTIAL_MASK),
        share_mode="deny",
    )
)


class BankStatementParseRequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_file_id: str
    bank_account_id: str | None = None
    source_channel: SourceChannel
    actor_id: str
    role: str
    channel: Channel
    locale: str | None = None
    company_id: str | None = None
    file_text: str | None = None
    file_name: str | None = None
    mime_type: str | None = None


BankStatementParseRequestModel.model_rebuild()


@dataclass(frozen=True, slots=True)
class _BankStatementSourceSnapshot:
    file_text: str
    file_name: str
    mime_type: str
    file_bytes_base64: str | None = None


def _assert_request_auth_match(
    *,
    actor_id: str,
    role: str,
    channel: str,
    company_id: str | None,
    auth_context: AuthContext,
) -> None:
    """校验请求体中的身份字段与鉴权上下文一致。

    bank statement 的动作请求会把 actor/role/channel/company_id 一并带回后端；
    这里必须逐项比对，防止客户端伪造跨身份、跨公司或跨渠道的人工确认。
    """

    if actor_id != auth_context.actor_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="request actor_id does not match auth context",
        )
    if role != auth_context.role.value:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="request role does not match auth context",
        )
    if channel != auth_context.channel.value:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="request channel does not match auth context",
        )
    if company_id is not None and company_id != auth_context.company_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="request company_id does not match auth context",
        )


def _assert_summary_auth_context(auth_context: AuthContext) -> None:
    """复用 runtime context 校验，确保摘要查询仍满足 OCR 入口的鉴权前提。"""

    build_bank_statement_runtime_context(
        actor_id=auth_context.actor_id,
        role=auth_context.role,
        channel=auth_context.channel,
        # 中文注释：摘要读取同样按当前端入口构造 runtime；端只影响动作承接，
        # 不能把 finance/owner 的 Teams 入口误判成桌面 source_channel 不匹配。
        source_channel=SourceChannel(auth_context.channel.value),
        company_id=auth_context.company_id,
    )


def _raise_conflict(exc: BankStatementConflictError) -> HTTPException:
    """把领域冲突统一翻译成 HTTP 状态码。

    中文说明：
    action token 生命周期拒绝按 merge-plan 对外返回 410，提示调用方刷新当前
    Task Inbox 状态，不允许用同一 token 自动重试；普通 payload/required-action
    构造错误仍保留 409，避免扩大旧接口语义。
    """

    detail = dict(exc.detail)
    reason_code = str(detail.get("reason_code") or "")
    status_code = status.HTTP_409_CONFLICT
    if is_action_lifecycle_reason(reason_code):
        detail["reason_code"] = public_action_lifecycle_reason(reason_code)
        detail["internal_reason_code"] = reason_code
        status_code = status.HTTP_410_GONE
    return HTTPException(
        status_code=status_code,
        detail=detail,
    )


@router.post(
    "/parse",
    response_model=BankStatementTaskAcceptedResponseContract,
    status_code=status.HTTP_202_ACCEPTED,
)
def parse_bank_statement(
    request: BankStatementParseRequestModel,
    auth_context: AuthContext = PARSE_BANK_STATEMENT_AUTH,
) -> BankStatementTaskAcceptedResponseContract:
    """提交银行流水解析任务。"""

    _assert_request_auth_match(
        actor_id=request.actor_id,
        role=request.role,
        channel=request.channel.value,
        company_id=request.company_id,
        auth_context=auth_context,
    )
    try:
        return submit_bank_statement_parse(
            _build_application_parse_request(
                request=request,
                auth_context=auth_context,
            ),
            auth_context=auth_context,
        )
    except SourceFileApplicationError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"message": str(exc), "reason_code": exc.reason_code},
        ) from exc
    except InvalidBankStatementRuntimeContextError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except (OcrPromptReferenceError, OcrPromptReferenceNotFoundError) as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc
    except (BankStatementSourceFileNotFoundError, BankStatementBankAccountNotFoundError) as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except BankStatementConflictError as exc:
        raise _raise_conflict(exc) from exc


def _build_application_parse_request(
    *,
    request: BankStatementParseRequestModel,
    auth_context: AuthContext,
) -> BankStatementParseRequestContract:
    """把外部 HTTP 请求收口为应用层银行流水解析契约。

    中文注释：桌面端只允许把刚上传的 `source_file_id` 交给银行流水任务。
    即使旧调用方仍携带 `file_text/file_name/mime_type`，这里也不信任这些
    客户端字段，而是重新读取已鉴权 SourceFile 来派生 worker 会持久化的
    source_file_snapshot，避免 `source_file_id` 与解析文本错配破坏审计边界。
    """

    build_bank_statement_runtime_context(
        actor_id=request.actor_id,
        role=request.role,
        channel=request.channel,
        source_channel=request.source_channel,
        company_id=request.company_id,
    )
    snapshot = _derive_bank_statement_source_snapshot(
        source_file_id=request.source_file_id,
        auth_context=auth_context,
    )
    return BankStatementParseRequestContract(
        source_file_id=request.source_file_id,
        bank_account_id=request.bank_account_id,
        source_channel=request.source_channel,
        actor_id=request.actor_id,
        role=request.role,
        channel=request.channel,
        file_text=snapshot.file_text,
        file_name=snapshot.file_name,
        mime_type=snapshot.mime_type,
        file_bytes_base64=snapshot.file_bytes_base64,
        locale=request.locale,
        company_id=request.company_id,
    )


def _derive_bank_statement_source_snapshot(
    *,
    source_file_id: str,
    auth_context: AuthContext,
) -> _BankStatementSourceSnapshot:
    source_file = download_source_file(
        source_file_id=source_file_id,
        auth_context=auth_context,
    )
    mime_type = source_file.mime_type
    file_name = _source_file_storage_leaf_name(
        source_file_id=source_file_id,
        auth_context=auth_context,
        fallback=source_file.file_name,
    )

    if _is_text_statement_source(mime_type=mime_type, file_name=file_name):
        return _BankStatementSourceSnapshot(
            file_text=_decode_text_statement_source(source_file.content),
            file_name=file_name,
            mime_type=mime_type,
        )
    if _is_pdf_statement_source(mime_type=mime_type, file_name=file_name):
        pdf_text = _extract_pdf_statement_text(source_file.content)
        # 中文注释：PDF snapshot 只能来自已持久化 SourceFile 原始字节。电子 PDF
        # 写入真实 text-layer/table 文本；扫描、损坏、依赖缺失或超限 PDF 写入
        # 受控 text-layer 标记，同时保留原始 PDF bytes 给银行流水 OCR provider 兜底。
        return _BankStatementSourceSnapshot(
            file_text=pdf_text,
            file_name=file_name,
            mime_type=mime_type,
            file_bytes_base64=base64.b64encode(source_file.content).decode("ascii"),
        )
    raise _unsupported_source_file_format()


def _is_text_statement_source(*, mime_type: str, file_name: str) -> bool:
    normalized_mime_type = mime_type.lower().split(";", maxsplit=1)[0].strip()
    normalized_file_name = file_name.lower()
    suffix = Path(normalized_file_name).suffix
    if _is_rejected_text_statement_wrapper(suffix=suffix, mime_type=normalized_mime_type):
        # 中文注释：`/bank-statements/parse` 只能信任 SourceFile 中明确白名单格式。
        # `.txt`、TSV、QIF 或 text/plain 包装不因 MIME 看似 CSV/OFX 而放行，
        # 防止客户端/上传端元数据把非 PRD 格式伪装成可持久化流水。
        return False
    return (
        normalized_mime_type in {"text/csv", "application/csv"}
        or "ofx" in normalized_mime_type
        or normalized_file_name.endswith((".csv", ".ofx"))
    )


def _is_rejected_text_statement_wrapper(*, suffix: str, mime_type: str) -> bool:
    return suffix in {".qif", ".tsv", ".txt"} or mime_type in {
        "application/qif",
        "application/x-qif",
        "text/qif",
        "text/plain",
        "text/tab-separated-values",
    }


def _is_pdf_statement_source(*, mime_type: str, file_name: str) -> bool:
    return mime_type.lower() == "application/pdf" or file_name.lower().endswith(".pdf")


def _decode_text_statement_source(content: bytes) -> str:
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        # 中文注释：SourceFile intake 当前只接受可验证 UTF-8 文本类 CSV/OFX。
        # 若存储对象读出后无法按该边界解码，应作为不支持格式处理，而不是
        # 用替换字符继续解析并污染后续交易候选。
        raise _unsupported_source_file_format() from exc


def _extract_pdf_statement_text(content: bytes) -> str:
    extraction = extract_bank_statement_pdf_text(content)
    if extraction is not None and extraction.text is not None:
        return extraction.text
    return fail_closed_pdf_snapshot_text()


def _source_file_storage_leaf_name(
    *,
    source_file_id: str,
    auth_context: AuthContext,
    fallback: str,
) -> str:
    record = load_source_file_for_company(
        company_id=auth_context.company_id,
        source_file_id=source_file_id,
    )
    if record is None:
        return fallback
    # 中文注释：银行流水格式白名单必须以 source_file 持久化记录为准。
    # `download_source_file()` 的兼容文件名来自 MIME 后缀，不能用于识别
    # `.txt`/TSV/QIF 包装，否则会把非 PRD 格式误判为 CSV/OFX。
    return Path(record.storage_key).name or fallback


def _unsupported_source_file_format() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail={
            "message": "source file format is not supported for bank statement parsing",
            "reason_code": "UNSUPPORTED_FORMAT",
        },
    )


@router.post(
    "/resolve-duplicate",
    response_model=BankStatementTaskAcceptedResponseContract,
    status_code=status.HTTP_202_ACCEPTED,
)
def resolve_duplicate_bank_statement_candidate(
    request: BankStatementActionRequestContract,
    auth_context: AuthContext = DECIDE_BANK_STATEMENT_AUTH,
) -> BankStatementTaskAcceptedResponseContract:
    """处理重复候选冲突。"""

    _assert_request_auth_match(
        actor_id=request.actor_id,
        role=request.role,
        channel=request.channel.value,
        company_id=request.company_id,
        auth_context=auth_context,
    )
    try:
        return submit_bank_statement_action(
            request,
            auth_context=auth_context,
            action_type=RequiredActionType.RESOLVE_DUPLICATE,
        )
    except InvalidBankStatementRuntimeContextError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except BankStatementTaskNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except BankStatementConflictError as exc:
        raise _raise_conflict(exc) from exc


@router.post(
    "/mark-invalid",
    response_model=BankStatementTaskAcceptedResponseContract,
    status_code=status.HTTP_202_ACCEPTED,
)
def mark_invalid_bank_statement_candidate(
    request: BankStatementActionRequestContract,
    auth_context: AuthContext = DECIDE_BANK_STATEMENT_AUTH,
) -> BankStatementTaskAcceptedResponseContract:
    """将当前候选标记为无效。"""

    _assert_request_auth_match(
        actor_id=request.actor_id,
        role=request.role,
        channel=request.channel.value,
        company_id=request.company_id,
        auth_context=auth_context,
    )
    try:
        return submit_bank_statement_action(
            request,
            auth_context=auth_context,
            action_type=RequiredActionType.MARK_INVALID,
        )
    except InvalidBankStatementRuntimeContextError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except BankStatementTaskNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except BankStatementConflictError as exc:
        raise _raise_conflict(exc) from exc


@router.post(
    "/confirm",
    response_model=BankStatementTaskAcceptedResponseContract,
    status_code=status.HTTP_202_ACCEPTED,
)
def confirm_bank_statement_candidate(
    request: BankStatementUserDecisionRequestContract,
    auth_context: AuthContext = DECIDE_BANK_STATEMENT_AUTH,
) -> BankStatementTaskAcceptedResponseContract:
    """确认当前银行流水候选。"""

    _assert_request_auth_match(
        actor_id=request.actor_id,
        role=request.role,
        channel=request.channel.value,
        company_id=request.company_id,
        auth_context=auth_context,
    )
    if request.decision != "confirm":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="request decision must be confirm for /bank-statements/confirm",
        )
    try:
        return submit_bank_statement_user_decision(
            request,
            auth_context=auth_context,
            decision="confirm",
        )
    except InvalidBankStatementRuntimeContextError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except BankStatementTaskNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except BankStatementConflictError as exc:
        raise _raise_conflict(exc) from exc


@router.post(
    "/reject",
    response_model=BankStatementTaskAcceptedResponseContract,
    status_code=status.HTTP_202_ACCEPTED,
)
def reject_bank_statement_candidate(
    request: BankStatementUserDecisionRequestContract,
    auth_context: AuthContext = DECIDE_BANK_STATEMENT_AUTH,
) -> BankStatementTaskAcceptedResponseContract:
    """拒绝当前银行流水候选。"""

    _assert_request_auth_match(
        actor_id=request.actor_id,
        role=request.role,
        channel=request.channel.value,
        company_id=request.company_id,
        auth_context=auth_context,
    )
    if request.decision != "reject":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="request decision must be reject for /bank-statements/reject",
        )
    try:
        return submit_bank_statement_user_decision(
            request,
            auth_context=auth_context,
            decision="reject",
        )
    except InvalidBankStatementRuntimeContextError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except BankStatementTaskNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except BankStatementConflictError as exc:
        raise _raise_conflict(exc) from exc


@router.get(
    "/tasks/{job_id}",
    response_model=BankStatementTaskSummaryResponseContract,
)
def get_bank_statement_task_summary(
    job_id: str,
    company_id: str | None = Query(None),
    auth_context: AuthContext = GET_BANK_STATEMENT_TASK_AUTH,
) -> BankStatementTaskSummaryResponseContract:
    """查询银行流水任务摘要。"""

    if company_id is not None and company_id != auth_context.company_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="request company_id does not match auth context",
        )
    try:
        _assert_summary_auth_context(auth_context)
        return get_bank_statement_task(auth_context=auth_context, job_id=job_id)
    except InvalidBankStatementRuntimeContextError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except BankStatementTaskNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
