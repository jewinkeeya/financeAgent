"""PCG 科目设置管理应用服务。"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.exc import IntegrityError

from keeya_api.infra.database import get_engine
from keeya_api.settings.errors import SettingsFlowError
from keeya_api.settings.pcg_repository import (
    insert_pcg_category_for_settings,
    list_pcg_categories_for_settings,
    load_pcg_category_for_settings,
    update_pcg_category_for_settings,
)
from keeya_api.settings.pcg_validation import (
    normalize_pcg_code,
    normalize_pcg_payload,
)


def list_pcg_settings_snapshot() -> dict[str, object]:
    """返回 PCG 科目维护页需要的完整目录。

    维护页必须拿到“完整主数据 + 停用项”，所以这里不会走分类目录那套
    行业过滤逻辑。页面自己再做搜索、筛选和编辑，而不是让服务端把数据裁掉。
    """

    with get_engine().begin() as connection:
        rows = list_pcg_categories_for_settings(connection=connection)
    items = [_serialize_pcg_row(row) for row in rows]
    return {"items": items, "total": len(items)}


def create_pcg_category(raw_payload: dict[str, object]) -> dict[str, object]:
    """创建一条新的 PCG 主数据。"""

    pcg_code = normalize_pcg_code(str(raw_payload["pcg_code"]))
    payload = normalize_pcg_payload(raw_payload)
    now = datetime.now(UTC)
    with get_engine().begin() as connection:
        existing_row = load_pcg_category_for_settings(connection=connection, pcg_code=pcg_code)
        if existing_row is not None:
            raise SettingsFlowError(status_code=409, detail="pcg code already exists")
        try:
            insert_pcg_category_for_settings(
                connection=connection,
                values={
                    "pcg_code": pcg_code,
                    "created_at": now,
                    "updated_at": now,
                    **payload,
                },
            )
        except IntegrityError as exc:
            # 虽然上面已经做了显式存在性判断，但并发创建仍可能撞唯一键。
            # 这里再用数据库异常兜底，避免把 500 暴露给管理页。
            raise SettingsFlowError(status_code=409, detail="pcg code already exists") from exc
        created_row = load_pcg_category_for_settings(connection=connection, pcg_code=pcg_code)
    if created_row is None:
        raise SettingsFlowError(status_code=500, detail="pcg category was not persisted")
    return {"item": _serialize_pcg_row(created_row)}


def patch_pcg_category(pcg_code: str, raw_payload: dict[str, object]) -> dict[str, object]:
    """更新一条既有 PCG 主数据。"""

    normalized_code = normalize_pcg_code(pcg_code)
    payload = normalize_pcg_payload(raw_payload)
    now = datetime.now(UTC)
    with get_engine().begin() as connection:
        existing_row = load_pcg_category_for_settings(
            connection=connection,
            pcg_code=normalized_code,
        )
        if existing_row is None:
            raise SettingsFlowError(status_code=404, detail="pcg category not found")
        update_pcg_category_for_settings(
            connection=connection,
            pcg_code=normalized_code,
            values={
                **payload,
                "updated_at": now,
            },
        )
        updated_row = load_pcg_category_for_settings(
            connection=connection,
            pcg_code=normalized_code,
        )
    if updated_row is None:
        raise SettingsFlowError(status_code=500, detail="pcg category update failed")
    return {"item": _serialize_pcg_row(updated_row)}


def _serialize_pcg_row(row: object) -> dict[str, object]:
    """把数据库行转换成稳定的 JSON 结构。"""

    mapping = dict(row)
    return {
        "pcg_code": str(mapping["pcg_code"]),
        "pcg_class": int(mapping["pcg_class"]),
        "accounting_standard": str(mapping["accounting_standard"]),
        "chart_version": str(mapping["chart_version"]),
        "label_fr": str(mapping["label_fr"]),
        "label_en": _nullable_str(mapping.get("label_en")),
        "label_zh": _nullable_str(mapping.get("label_zh")),
        "display_name_sme": str(mapping["display_name_sme"]),
        "display_name_fr": str(mapping["display_name_fr"]),
        "display_name_en": _nullable_str(mapping.get("display_name_en")),
        "display_name_zh": _nullable_str(mapping.get("display_name_zh")),
        "balance_direction": _nullable_str(mapping.get("balance_direction")),
        "needs_invoice": bool(mapping["needs_invoice"]),
        "industry_scope": [str(value) for value in mapping.get("industry_scope") or []],
        "report_bucket": _nullable_str(mapping.get("report_bucket")),
        "allow_manual_classification": bool(mapping["allow_manual_classification"]),
        "legal_ref": _nullable_str(mapping.get("legal_ref")),
        "icon": _nullable_str(mapping.get("icon")),
        "color": _nullable_str(mapping.get("color")),
        "is_active": bool(mapping["is_active"]),
        "created_at": _isoformat(mapping.get("created_at")),
        "updated_at": _isoformat(mapping.get("updated_at")),
    }


def _nullable_str(value: object) -> str | None:
    if value is None:
        return None
    return str(value)


def _isoformat(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)
