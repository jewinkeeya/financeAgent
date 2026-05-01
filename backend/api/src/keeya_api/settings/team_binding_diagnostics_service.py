"""Teams 绑定诊断页的只读服务编排。"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import cast

from sqlalchemy.engine import RowMapping
from sqlalchemy.exc import OperationalError, ProgrammingError

from keeya_api.infra.database import get_engine
from keeya_api.security.secrets import describe_secret_storage_status
from keeya_api.settings.errors import SettingsFlowError
from keeya_api.settings.repository import MissingSettingsTableError, load_teams_integration
from keeya_api.settings.team_binding_diagnostics_repository import (
    list_orphan_team_bindings,
    list_team_binding_members,
    load_latest_team_sync_run,
)
from keeya_contracts.auth import AuthContext

TEAM_BINDING_DIAGNOSTICS_STORAGE_NOT_READY_DETAIL = (
    "Team binding diagnostics storage is not initialized. Run the latest backend migrations."
)


def get_team_binding_diagnostics(auth_context: AuthContext) -> dict[str, object]:
    """返回当前企业的 Teams 绑定诊断快照。

    中文注释：
    这个接口的职责是把多张身份/同步表收敛成“管理员可以直接阅读的诊断视图”，
    不是重新定义绑定状态机。所有原始 `binding_status` / `matched_by` / `tid+oid`
    都必须被保留下来，前端只能做展示解释，不能把它们压成新的业务真相源。
    """

    with get_engine().begin() as connection:
        try:
            integration_row = load_teams_integration(
                connection=connection,
                company_id=auth_context.company_id,
            )
        except MissingSettingsTableError:
            # 中文注释：旧环境可能尚未补 `company_teams_integrations` 或 `team_sync_runs`
            # 相关迁移。诊断页应优先展示“当前已知的成员/绑定快照”，而不是因为
            # 集成摘要缺失就整体 503。
            integration_row = None

        try:
            latest_sync_run = load_latest_team_sync_run(
                connection=connection,
                company_id=auth_context.company_id,
            )
        except (OperationalError, ProgrammingError):
            # 中文注释：同步运行记录页是单独需求；这里最多展示“最近一次运行摘要”。
            # 如果历史运行表暂时不可读，诊断主页面退化为“无最近运行摘要”，
            # 但不影响成员绑定矩阵的主阅读路径。
            latest_sync_run = None

        try:
            member_rows = list_team_binding_members(
                connection=connection,
                company_id=auth_context.company_id,
            )
            orphan_rows = list_orphan_team_bindings(
                connection=connection,
                company_id=auth_context.company_id,
            )
        except (OperationalError, ProgrammingError) as exc:
            raise SettingsFlowError(
                status_code=503,
                detail=TEAM_BINDING_DIAGNOSTICS_STORAGE_NOT_READY_DETAIL,
            ) from exc

    members = [_build_member_diagnostic(row) for row in member_rows]
    orphan_bindings = [_build_orphan_binding(row) for row in orphan_rows]

    return {
        "integration": _build_integration_snapshot(
            integration_row=integration_row,
            latest_sync_run=latest_sync_run,
        ),
        "summary": _build_summary(
            members=members,
            orphan_bindings=orphan_bindings,
        ),
        "members": members,
        "orphan_bindings": orphan_bindings,
    }


def _build_integration_snapshot(
    *,
    integration_row: RowMapping | None,
    latest_sync_run: RowMapping | None,
) -> dict[str, object]:
    # AI 编辑注释：
    # 绑定诊断页同样允许管理员从当前页面触发 resync，因此这里也要返回
    # secret storage 的 readiness 与阻塞原因；否则专页只能在点击失败后被动展示报错，
    # 无法像 company/team 设置页一样在动作前 fail-closed。
    integration_ready, integration_block_reason = describe_secret_storage_status()
    connection_status = (
        str(integration_row["connection_status"])
        if integration_row is not None
        else "not_configured"
    )
    return {
        "connection_status": connection_status,
        "integration_ready": integration_ready,
        "integration_block_reason": integration_block_reason,
        "teams_tenant_id": _string_or_none(integration_row, "teams_tenant_id"),
        "client_id": _string_or_none(integration_row, "client_id"),
        "secret_last_four": _string_or_none(integration_row, "secret_last_four"),
        "last_synced_at": _to_iso_or_none(_value_or_none(integration_row, "last_synced_at")),
        "last_sync_error": _string_or_none(integration_row, "last_sync_error"),
        "created_at": _to_iso_or_none(_value_or_none(integration_row, "created_at")),
        "updated_at": _to_iso_or_none(_value_or_none(integration_row, "updated_at")),
        "latest_sync_run": _build_sync_run_snapshot(latest_sync_run),
    }


def _build_sync_run_snapshot(row: RowMapping | None) -> dict[str, object] | None:
    if row is None:
        return None
    return {
        "status": str(row["status"]),
        "started_at": _to_iso_or_none(row["started_at"]),
        "finished_at": _to_iso_or_none(row["finished_at"]),
        "imported_count": int(row["imported_count"] or 0),
        "updated_count": int(row["updated_count"] or 0),
        "failed_count": int(row["failed_count"] or 0),
        "error_message": _string_or_none(row, "error_message"),
    }


def _build_summary(
    *,
    members: list[dict[str, object]],
    orphan_bindings: list[dict[str, object]],
) -> dict[str, object]:
    stable_bindings = sum(1 for member in members if member["diagnosis_code"] == "stable")
    temporary_email_matches = sum(
        1 for member in members if member["diagnosis_code"] == "temporary_email_match"
    )
    manual_review_required = sum(
        1 for member in members if member["diagnosis_code"] == "manual_review_required"
    )
    pending_bindings = sum(1 for member in members if member["diagnosis_code"] == "pending_binding")
    missing_bindings = sum(1 for member in members if member["diagnosis_code"] == "missing_binding")
    attention_members = sum(1 for member in members if bool(member["action_required"]))
    healthy_members = len(members) - attention_members
    return {
        "total_members": len(members),
        "healthy_members": healthy_members,
        "attention_members": attention_members + len(orphan_bindings),
        "stable_bindings": stable_bindings,
        "temporary_email_matches": temporary_email_matches,
        "manual_review_required": manual_review_required,
        "pending_bindings": pending_bindings,
        "missing_bindings": missing_bindings,
        "orphan_bindings": len(orphan_bindings),
    }


def _build_member_diagnostic(row: RowMapping) -> dict[str, object]:
    diagnosis_code = _classify_member_binding(row)
    return {
        "access_id": str(row["access_id"]),
        "company_id": str(row["company_id"]),
        "user_id": str(row["user_id"]),
        "name": _resolve_member_name(row),
        "email": _string_or_none(row, "email") or "",
        "role": str(row["role"]),
        "teams_user_name": _string_or_none(row, "teams_user_name"),
        "teams_user_id": _string_or_none(row, "teams_user_id"),
        "teams_tenant_id": _string_or_none(row, "teams_tenant_id"),
        "teams_object_id": _string_or_none(row, "teams_object_id"),
        "teams_conversation_id": _string_or_none(row, "teams_conversation_id"),
        "has_conversation_reference": bool(row["conversation_reference"]),
        "conversation_reference_summary": _summarize_conversation_reference(
            row["conversation_reference"]
        ),
        "binding_status_raw": _string_or_none(row, "binding_status"),
        "matched_by": _string_or_none(row, "matched_by"),
        "diagnosis_code": diagnosis_code,
        "diagnosis_level": _diagnosis_level(diagnosis_code),
        "action_required": diagnosis_code != "stable",
        "binding_created_at": _to_iso_or_none(row["binding_created_at"]),
        "binding_updated_at": _to_iso_or_none(row["binding_updated_at"]),
    }


def _build_orphan_binding(row: RowMapping) -> dict[str, object]:
    return {
        "binding_id": str(row["binding_id"]),
        "company_id": str(row["company_id"]),
        "user_id": str(row["user_id"]),
        "name": _resolve_member_name(row),
        "email": _string_or_none(row, "email") or "",
        "teams_user_name": _string_or_none(row, "teams_user_name"),
        "teams_user_id": _string_or_none(row, "teams_user_id"),
        "teams_tenant_id": _string_or_none(row, "teams_tenant_id"),
        "teams_object_id": _string_or_none(row, "teams_object_id"),
        "teams_conversation_id": _string_or_none(row, "teams_conversation_id"),
        "has_conversation_reference": bool(row["conversation_reference"]),
        "conversation_reference_summary": _summarize_conversation_reference(
            row["conversation_reference"]
        ),
        "binding_status_raw": _string_or_none(row, "binding_status"),
        "matched_by": _string_or_none(row, "matched_by"),
        "diagnosis_code": "orphan_binding",
        "diagnosis_level": "critical",
        "action_required": True,
        "binding_created_at": _to_iso_or_none(row["binding_created_at"]),
        "binding_updated_at": _to_iso_or_none(row["binding_updated_at"]),
    }


def _classify_member_binding(row: RowMapping) -> str:
    raw_status = _string_or_none(row, "binding_status")
    has_tid_oid = bool(row["teams_tenant_id"]) and bool(row["teams_object_id"])

    # 中文注释：
    # 诊断页的核心目标是保留 PRD 里的绑定链路层次：
    # 1. `active + tid_oid` 才是稳定绑定；
    # 2. `temporary_email_match` 仍只是邮箱回退链路；
    # 3. `manual_review_required` / 缺 binding / orphan 都属于需要人工跟进的异常。
    if raw_status is None:
        return "missing_binding"
    if raw_status == "active":
        return "stable" if has_tid_oid else "active_missing_tid_oid"
    if raw_status == "temporary_email_match":
        return "temporary_email_match"
    if raw_status == "manual_review_required":
        return "manual_review_required"
    if raw_status == "pending":
        return "pending_binding"
    return "unknown_binding_status"


def _diagnosis_level(code: str) -> str:
    if code == "stable":
        return "healthy"
    if code in {"manual_review_required", "missing_binding"}:
        return "critical"
    return "warning"


def _summarize_conversation_reference(
    raw_value: object,
) -> dict[str, object] | None:
    if not isinstance(raw_value, Mapping):
        return None

    conversation_payload = raw_value.get("conversation")
    bot_payload = raw_value.get("bot")
    return {
        "service_url": _object_string(raw_value.get("service_url")),
        "conversation_id": _object_string(
            conversation_payload.get("id")
            if isinstance(conversation_payload, Mapping)
            else raw_value.get("conversation_id")
        ),
        "bot_id": _object_string(
            bot_payload.get("id") if isinstance(bot_payload, Mapping) else raw_value.get("bot_id")
        ),
    }


def _resolve_member_name(row: RowMapping) -> str:
    display_name = _string_or_none(row, "name")
    email = _string_or_none(row, "email")
    return display_name or email or str(row["user_id"])


def _value_or_none(row: RowMapping | None, field_name: str) -> object | None:
    if row is None:
        return None
    return cast(object, row[field_name])


def _string_or_none(row: RowMapping | None, field_name: str) -> str | None:
    value = _value_or_none(row, field_name)
    return _object_string(value)


def _object_string(value: object | None) -> str | None:
    if value is None:
        return None
    return str(value)


def _to_iso_or_none(raw_value: object) -> str | None:
    if raw_value is None:
        return None
    if isinstance(raw_value, datetime):
        return raw_value.isoformat()
    return str(raw_value)
