"""Teams 同步运行记录页的只读服务编排。"""

from __future__ import annotations

from datetime import datetime
from typing import cast

from sqlalchemy.engine import RowMapping
from sqlalchemy.exc import OperationalError, ProgrammingError

from keeya_api.infra.database import get_engine
from keeya_api.security.secrets import describe_secret_storage_status
from keeya_api.settings.errors import SettingsFlowError
from keeya_api.settings.repository import MissingSettingsTableError, load_teams_integration
from keeya_api.settings.team_sync_runs_repository import list_team_sync_runs
from keeya_contracts.auth import AuthContext

TEAM_SYNC_RUN_HISTORY_STORAGE_NOT_READY_DETAIL = (
    "Team sync run history storage is not initialized. Run the latest backend migrations."
)


def get_team_sync_run_history(auth_context: AuthContext) -> dict[str, object]:
    """返回当前企业的 Teams 同步运行记录快照。

    中文注释：
    这个接口只回答“当前企业有哪些同步运行记录，以及它们处于什么状态”，
    不负责复用或推导成员绑定诊断。`team_sync_runs` 缺表时必须直接报错，
    因为该页没有替代真相源，不能把“存储缺失”包装成“暂无历史记录”。
    """

    with get_engine().begin() as connection:
        try:
            integration_row = load_teams_integration(
                connection=connection,
                company_id=auth_context.company_id,
            )
        except MissingSettingsTableError:
            # 中文注释：集成摘要只是辅助阅读信息。旧环境如果尚未迁移到
            # `company_teams_integrations`，运行记录页仍应优先展示 `team_sync_runs`
            # 历史，而不是因为辅助摘要缺失就整体不可用。
            integration_row = None

        try:
            run_rows = list_team_sync_runs(
                connection=connection,
                company_id=auth_context.company_id,
            )
        except (OperationalError, ProgrammingError) as exc:
            raise SettingsFlowError(
                status_code=503,
                detail=TEAM_SYNC_RUN_HISTORY_STORAGE_NOT_READY_DETAIL,
            ) from exc

    runs = [_build_run_snapshot(row) for row in run_rows]
    return {
        "integration": _build_integration_snapshot(integration_row),
        "summary": _build_summary(runs),
        "runs": runs,
    }


def _build_integration_snapshot(row: RowMapping | None) -> dict[str, object]:
    # AI 编辑注释：
    # 运行记录页虽然是只读页，但页面顶部仍然提供“重新同步”动作。
    # 因此前端必须拿到与 `/settings/team` 完全一致的 secret storage 可用性结论，
    # 才能在本地直接禁用 resync，避免用户在密钥未配置时不断制造新的 failed run 记录。
    integration_ready, integration_block_reason = describe_secret_storage_status()
    return {
        "connection_status": (
            str(row["connection_status"])
            if row is not None
            else "not_configured"
        ),
        "integration_ready": integration_ready,
        "integration_block_reason": integration_block_reason,
        "last_synced_at": _to_iso_or_none(_value_or_none(row, "last_synced_at")),
        "last_sync_error": _string_or_none(row, "last_sync_error"),
    }


def _build_summary(runs: list[dict[str, object]]) -> dict[str, object]:
    success_runs = sum(1 for run in runs if run["status"] == "success")
    failed_runs = sum(1 for run in runs if run["status"] == "failed")
    running_runs = sum(1 for run in runs if run["status"] == "running")
    return {
        "total_runs": len(runs),
        "success_runs": success_runs,
        "failed_runs": failed_runs,
        "running_runs": running_runs,
    }


def _build_run_snapshot(row: RowMapping) -> dict[str, object]:
    return {
        "id": str(row["id"]),
        "status": str(row["status"]),
        "started_at": _to_iso_or_none(row["started_at"]),
        "finished_at": _to_iso_or_none(row["finished_at"]),
        "imported_count": int(row["imported_count"] or 0),
        "updated_count": int(row["updated_count"] or 0),
        "failed_count": int(row["failed_count"] or 0),
        "error_message": _string_or_none(row, "error_message"),
    }


def _string_or_none(row: RowMapping | None, key: str) -> str | None:
    value = _value_or_none(row, key)
    if value is None:
        return None
    return str(value)


def _value_or_none(row: RowMapping | None, key: str) -> object | None:
    if row is None:
        return None
    return cast(object, row[key])


def _to_iso_or_none(raw_value: object) -> str | None:
    if raw_value is None:
        return None
    if isinstance(raw_value, datetime):
        return raw_value.isoformat()
    return str(raw_value)
