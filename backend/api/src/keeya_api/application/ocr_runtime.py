from __future__ import annotations

from typing import Literal

from keeya_contracts.shared import OcrRuntimeContextContract
from keeya_domain import (
    AppRole,
    Channel,
    DesktopSurface,
    RequiredActionType,
    SourceChannel,
    TaskState,
    TeamBotMode,
    VerificationStatus,
)

DEFAULT_COMPANY_ID = "local-demo-company"
DEFAULT_LOCALE = "en-US"
MODULE_HINT_OCR = "ocr"
OcrRuntimeOperation = Literal["parse_invoice_document", "confirm_parsed_fields"]
OCR_PARSE_OPERATION: OcrRuntimeOperation = "parse_invoice_document"
OCR_CONFIRM_OPERATION: OcrRuntimeOperation = "confirm_parsed_fields"
BankStatementRuntimeOperation = Literal["parse_bank_statement"]
BANK_STATEMENT_PARSE_OPERATION: BankStatementRuntimeOperation = "parse_bank_statement"

_EMPLOYEE_ALLOWED_ACTIONS = ["task.view_self", "expense.submit", "expense.supplement"]
_FINANCE_ALLOWED_ACTIONS = ["task.view_self", "ocr.confirm", "ocr.correct"]


class InvalidOcrRuntimeContextError(ValueError):
    pass


class InvalidBankStatementRuntimeContextError(ValueError):
    pass


def build_ocr_runtime_context(
    *,
    actor_id: str,
    role: str | AppRole,
    channel: str | Channel,
    source_channel: str | SourceChannel | None = None,
    locale: str | None = None,
    company_id: str | None = None,
    operation: OcrRuntimeOperation = OCR_PARSE_OPERATION,
) -> OcrRuntimeContextContract:
    normalized_channel = Channel(channel)
    normalized_source_channel = SourceChannel(source_channel or normalized_channel.value)
    normalized_role = _normalize_ocr_role(role)
    desktop_surface, team_bot_mode, allowed_actions = _resolve_actor_runtime_defaults(
        role=normalized_role,
        channel=normalized_channel,
    )
    task_state, verification_status, requires_user_action_type = _resolve_operation_defaults(
        role=normalized_role,
        operation=operation,
    )

    runtime_context = OcrRuntimeContextContract(
        actor_id=actor_id,
        company_id=company_id or DEFAULT_COMPANY_ID,
        role=normalized_role,
        channel=normalized_channel,
        source_channel=normalized_source_channel,
        locale=locale or DEFAULT_LOCALE,
        module_hint=MODULE_HINT_OCR,
        desktop_surface=desktop_surface,
        team_bot_mode=team_bot_mode,
        surface=desktop_surface.value if desktop_surface is not None else None,
        mode=team_bot_mode.value if team_bot_mode is not None else None,
        task_state=task_state,
        verification_status=verification_status,
        requires_user_action_type=requires_user_action_type,
        allowed_actions=allowed_actions,
    )
    return runtime_context


def build_bank_statement_runtime_context(
    *,
    actor_id: str,
    role: str | AppRole,
    channel: str | Channel,
    source_channel: str | SourceChannel | None = None,
    locale: str | None = None,
    company_id: str | None = None,
    operation: BankStatementRuntimeOperation = BANK_STATEMENT_PARSE_OPERATION,
) -> OcrRuntimeContextContract:
    normalized_channel = Channel(channel)
    normalized_source_channel = SourceChannel(source_channel or normalized_channel.value)
    normalized_role = _normalize_bank_statement_role(role)
    desktop_surface, team_bot_mode, allowed_actions = _resolve_bank_statement_runtime_defaults(
        role=normalized_role,
        channel=normalized_channel,
        source_channel=normalized_source_channel,
    )
    task_state, verification_status = _resolve_bank_statement_operation_defaults(
        operation=operation,
    )

    return OcrRuntimeContextContract(
        actor_id=actor_id,
        company_id=company_id or DEFAULT_COMPANY_ID,
        role=normalized_role,
        channel=normalized_channel,
        source_channel=normalized_source_channel,
        locale=locale or DEFAULT_LOCALE,
        module_hint=MODULE_HINT_OCR,
        desktop_surface=desktop_surface,
        team_bot_mode=team_bot_mode,
        surface=desktop_surface.value if desktop_surface is not None else None,
        mode=team_bot_mode.value if team_bot_mode is not None else None,
        task_state=task_state,
        verification_status=verification_status,
        requires_user_action_type=None,
        allowed_actions=allowed_actions,
    )


def _normalize_ocr_role(role: str | AppRole) -> str:
    normalized_role = role.value if isinstance(role, AppRole) else role
    if normalized_role in {
        "employee",
        AppRole.EMPLOYEE.value,
        "department_head",
        AppRole.DEPARTMENT_HEAD.value,
    }:
        # AI 编辑注释：department_head 是新的审批角色，但其本人提交报销、
        # 补件和查看自助 OCR 任务时仍复用 employee 运行时边界，避免
        # “被提升为部门负责人后反而不能提交自己的报销材料”。
        return "employee"
    if normalized_role in {
        "finance",
        AppRole.FINANCE.value,
        AppRole.OWNER.value,
    }:
        return "finance"
    raise InvalidOcrRuntimeContextError(
        "OCR intake currently only supports employee/finance compatible roles"
    )


def _normalize_bank_statement_role(role: str | AppRole) -> str:
    normalized_role = role.value if isinstance(role, AppRole) else role
    if normalized_role in {
        "employee",
        AppRole.EMPLOYEE.value,
        "department_head",
        AppRole.DEPARTMENT_HEAD.value,
    }:
        # 中文注释：银行流水是企业级资金数据，当前 PRD08 口径只允许
        # finance/owner 发起解析；employee/department_head 即使来自 Teams
        # 附件入口也不能获得流水 runtime，避免把端入口误当成权限边界。
        raise InvalidBankStatementRuntimeContextError(
            "bank statement intake only allows finance or owner role"
        )
    if normalized_role in {
        "finance",
        AppRole.FINANCE.value,
        AppRole.OWNER.value,
    }:
        # 中文注释：owner 与 finance 在银行流水录入上共享 finance runtime。
        # 这里仅归一化角色；实际可见数据与后续确认仍由 AuthContext、checker
        # 和任务状态机继续收口。
        return "finance"
    raise InvalidBankStatementRuntimeContextError(
        "bank statement intake only allows finance or owner role"
    )


def _resolve_actor_runtime_defaults(
    *,
    role: str,
    channel: Channel,
) -> tuple[DesktopSurface | None, TeamBotMode | None, list[str]]:
    if role == "employee" and channel not in {Channel.DESKTOP, Channel.TEAM_BOT}:
        raise InvalidOcrRuntimeContextError(
            "employee-compatible role can only use desktop or Teams OCR intake"
        )
    if role == "finance" and channel is not Channel.DESKTOP:
        raise InvalidOcrRuntimeContextError("finance role must use desktop OCR intake")
    if role not in {"employee", "finance"}:
        raise InvalidOcrRuntimeContextError(
            "OCR intake currently only supports employee or finance roles"
        )

    if role == "employee":
        if channel is Channel.DESKTOP:
            # AI 编辑注释：员工和部门负责人在网页主聊天发起本人报销时，需要先创建
            # invoice_ocr 解析任务，后续仍由审批确认页和财务确认动作守住可信边界。
            # 因此 desktop 这里只给 approvals 展示上下文和员工自助动作，不授予
            # `ocr.confirm` / `ocr.correct` 等财务复核权限。
            return DesktopSurface.APPROVALS, None, _EMPLOYEE_ALLOWED_ACTIONS
        return None, TeamBotMode.UPLOAD_ENTRY, _EMPLOYEE_ALLOWED_ACTIONS

    return DesktopSurface.OCR_REVIEW, None, _FINANCE_ALLOWED_ACTIONS


def _resolve_bank_statement_runtime_defaults(
    *,
    role: str,
    channel: Channel,
    source_channel: SourceChannel,
) -> tuple[DesktopSurface | None, TeamBotMode | None, list[str]]:
    if role != "finance":
        raise InvalidBankStatementRuntimeContextError(
            "bank statement intake only allows finance or owner role"
        )

    if channel not in {Channel.DESKTOP, Channel.TEAM_BOT}:
        raise InvalidBankStatementRuntimeContextError(
            "bank statement intake does not support this channel"
        )
    if source_channel.value != channel.value:
        raise InvalidBankStatementRuntimeContextError(
            "bank statement intake source_channel must match request channel"
        )
    if channel is Channel.TEAM_BOT:
        # 中文注释：Teams 只描述本次动作承接形态，不改变银行流水的角色权限。
        # finance/owner 的 Teams 附件可以进入解析，但 runtime 仍保留财务动作集合。
        return None, TeamBotMode.UPLOAD_ENTRY, _FINANCE_ALLOWED_ACTIONS
    return DesktopSurface.OCR_REVIEW, None, _FINANCE_ALLOWED_ACTIONS


def _resolve_operation_defaults(
    *,
    role: str,
    operation: OcrRuntimeOperation,
) -> tuple[TaskState, VerificationStatus, RequiredActionType | None]:
    if operation == OCR_PARSE_OPERATION:
        return TaskState.PENDING, VerificationStatus.PENDING, None

    if operation == OCR_CONFIRM_OPERATION:
        if role != "finance":
            raise InvalidOcrRuntimeContextError(
                "confirm_parsed_fields currently only supports finance role"
            )
        return (
            TaskState.REQUIRES_USER_ACTION,
            VerificationStatus.PENDING,
            RequiredActionType.CONFIRM_FIELDS,
        )

    raise InvalidOcrRuntimeContextError(f"unsupported OCR runtime operation: {operation}")


def _resolve_bank_statement_operation_defaults(
    *,
    operation: BankStatementRuntimeOperation,
) -> tuple[TaskState, VerificationStatus]:
    if operation == BANK_STATEMENT_PARSE_OPERATION:
        return TaskState.PENDING, VerificationStatus.PENDING
    raise InvalidBankStatementRuntimeContextError(
        f"unsupported bank statement runtime operation: {operation}"
    )
