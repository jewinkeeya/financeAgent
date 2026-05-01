"""银行账户基础配置页应用服务。"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy.engine import Connection, RowMapping
from sqlalchemy.exc import IntegrityError

from keeya_api.infra.database import get_engine
from keeya_api.settings.bank_account_settings_repository import (
    insert_bank_account_row_for_settings,
    list_bank_account_enterprise_types,
    list_bank_account_rows_for_settings,
    load_bank_account_routing_profile_row,
    load_bank_account_row_for_settings,
    update_bank_account_row_for_settings,
)
from keeya_api.settings.bank_account_settings_validation import (
    build_bank_account_routing_summary,
    validate_bank_account_settings_payload,
)
from keeya_api.settings.errors import SettingsFlowError
from keeya_api.settings.repository import MissingSettingsTableError
from keeya_contracts.auth import AuthContext

BANK_ACCOUNT_SETTINGS_MISSING_TABLE_DETAIL = (
    "bank_accounts table is missing. Run the latest backend migrations."
)


def list_bank_account_settings_snapshot(auth_context: AuthContext) -> dict[str, object]:
    """返回当前公司银行账户基础配置页所需的完整快照。"""

    with get_engine().begin() as connection:
        try:
            return _build_bank_account_settings_snapshot(
                connection=connection,
                company_id=auth_context.company_id,
            )
        except MissingSettingsTableError as exc:
            raise SettingsFlowError(
                status_code=503,
                detail=BANK_ACCOUNT_SETTINGS_MISSING_TABLE_DETAIL,
            ) from exc


def create_bank_account_settings(
    *,
    auth_context: AuthContext,
    display_name: str,
    enterprise_type: str | None,
    country_code: str,
) -> dict[str, object]:
    """创建一条新的银行账户基础配置，并返回刷新后的完整快照。"""

    validated_payload = validate_bank_account_settings_payload(
        display_name=display_name,
        enterprise_type=enterprise_type,
        country_code=country_code,
    )
    now = datetime.now(UTC)
    bank_account_id = f"bank_account_{uuid4().hex}"

    with get_engine().begin() as connection:
        try:
            # 中文注释：bank_accounts 是银行账户基础配置的唯一真相源，所以这里
            # 先完成正式写入，再统一读取刷新后的快照；这样写入和展示总是看同一份
            # 数据，不会在 API 层自己拼出“已创建但列表没刷新”的半成品状态。
            insert_bank_account_row_for_settings(
                connection=connection,
                values={
                    "id": bank_account_id,
                    "company_id": auth_context.company_id,
                    "created_at": now,
                    "updated_at": now,
                    **validated_payload,
                },
            )
            return _build_bank_account_settings_snapshot(
                connection=connection,
                company_id=auth_context.company_id,
            )
        except MissingSettingsTableError as exc:
            raise SettingsFlowError(
                status_code=503,
                detail=BANK_ACCOUNT_SETTINGS_MISSING_TABLE_DETAIL,
            ) from exc
        except IntegrityError as exc:
            # 中文注释：理论上新增时我们已经用 uuid 规避了主键碰撞，但并发或脏库
            # 仍可能把唯一键冲突推到数据库层；这里显式转成可读的业务异常，避免
            # settings 页吞到 500 却看不到可执行的处理信息。
            raise SettingsFlowError(status_code=409, detail="bank account already exists") from exc


def patch_bank_account_settings(
    *,
    auth_context: AuthContext,
    bank_account_id: str,
    display_name: str,
    enterprise_type: str | None,
    country_code: str,
) -> dict[str, object]:
    """更新一条既有银行账户基础配置，并返回刷新后的完整快照。"""

    validated_payload = validate_bank_account_settings_payload(
        display_name=display_name,
        enterprise_type=enterprise_type,
        country_code=country_code,
    )
    now = datetime.now(UTC)

    with get_engine().begin() as connection:
        try:
            existing_row = load_bank_account_row_for_settings(
                connection=connection,
                company_id=auth_context.company_id,
                bank_account_id=bank_account_id,
            )
            if existing_row is None:
                raise SettingsFlowError(status_code=404, detail="bank account not found")

            # 中文注释：PATCH 只允许在当前 company 作用域内更新既有账户，避免把
            # 外部 company 的 bank_account_id 当成可写引用；company_id 是固定从
            # auth_context 取，不接受客户端回填。
            update_bank_account_row_for_settings(
                connection=connection,
                company_id=auth_context.company_id,
                bank_account_id=bank_account_id,
                values={
                    **validated_payload,
                    "updated_at": now,
                },
            )
            return _build_bank_account_settings_snapshot(
                connection=connection,
                company_id=auth_context.company_id,
            )
        except MissingSettingsTableError as exc:
            raise SettingsFlowError(
                status_code=503,
                detail=BANK_ACCOUNT_SETTINGS_MISSING_TABLE_DETAIL,
            ) from exc


def _build_bank_account_settings_snapshot(
    *,
    connection: Connection,
    company_id: str,
) -> dict[str, object]:
    """把数据库行收口成页面要消费的稳定快照。"""

    bank_account_rows = list_bank_account_rows_for_settings(
        connection=connection,
        company_id=company_id,
    )
    enterprise_types = list_bank_account_enterprise_types(
        connection=connection,
        company_id=company_id,
    )
    profile_row = load_bank_account_routing_profile_row(
        connection=connection,
        company_id=company_id,
    )
    report_regime = _read_text(profile_row, "report_regime") if profile_row is not None else None
    routing_summary = build_bank_account_routing_summary(
        enterprise_types=enterprise_types,
        report_regime=report_regime,
        profile_context_available=profile_row is not None,
    )
    return {
        "accounts": [_serialize_bank_account_row(row) for row in bank_account_rows],
        "routing_summary": routing_summary,
    }


def _serialize_bank_account_row(row: RowMapping) -> dict[str, object]:
    """把单条 bank_accounts 数据行转成前端稳定的 JSON 结构。"""

    mapping = dict(row)
    return {
        "id": str(mapping["id"]),
        "display_name": str(mapping["display_name"]),
        "enterprise_type": _nullable_str(mapping.get("enterprise_type")),
        "country_code": _normalize_country_code_for_response(mapping.get("country_code")),
        "created_at": _isoformat(mapping.get("created_at")),
        "updated_at": _isoformat(mapping.get("updated_at")),
    }


def _normalize_country_code_for_response(value: object) -> str:
    """保证 response 里的国家码永远是两位大写，和写入规范保持一致。"""

    country_code = _nullable_str(value)
    if country_code is None:
        return ""
    return country_code.strip().upper()


def _read_text(row: RowMapping | None, key: str) -> str | None:
    """安全读取 row 中的文本字段，方便 routing summary 处理可空上下文。"""

    if row is None:
        return None
    mapping = dict(row)
    value = mapping.get(key)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _nullable_str(value: object) -> str | None:
    """把数据库里的空值统一压成 None，避免 response 混入空字符串。"""

    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _isoformat(value: object) -> str | None:
    """把时间字段序列化成稳定的 ISO-8601 字符串。"""

    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)
