"""PCG 设置管理校验与归一化工具。

这些函数只做纯输入处理，不直接访问数据库。这样 service 层可以把“字段合法性”和
“数据库存在性/唯一性”两个责任拆开，既便于测试，也避免 router 里堆 if/else。
"""

from __future__ import annotations

from typing import Any

from keeya_api.settings.errors import SettingsFlowError
from keeya_api.settings.pcg_constants import (
    PCG_BALANCE_DIRECTIONS,
    PCG_CODE_MAX_LENGTH,
    PCG_COLOR_MAX_LENGTH,
    PCG_DEFAULT_ACCOUNTING_STANDARD,
    PCG_DEFAULT_CHART_VERSION,
    PCG_DEFAULT_INDUSTRY_SCOPE,
    PCG_ICON_MAX_LENGTH,
)


def normalize_pcg_code(raw_value: str) -> str:
    """归一化 PCG 编码。

    维护页允许新增科目，但不会允许带空格、大小写不稳定的编码直接进库。
    这里统一做 trim + upper，避免同一编码因为输入习惯不同出现重复记录。
    """

    value = raw_value.strip().upper()
    if not value:
        raise SettingsFlowError(status_code=400, detail="pcg code is required")
    if len(value) > PCG_CODE_MAX_LENGTH:
        raise SettingsFlowError(status_code=400, detail="pcg code is too long")
    if any(character.isspace() for character in value):
        raise SettingsFlowError(status_code=400, detail="pcg code cannot contain spaces")
    return value


def normalize_required_text(raw_value: str, *, field_label: str) -> str:
    """归一化必填文本字段。"""

    value = raw_value.strip()
    if not value:
        raise SettingsFlowError(status_code=400, detail=f"{field_label} is required")
    return value


def normalize_optional_text(raw_value: str | None, *, max_length: int | None = None) -> str | None:
    """归一化可选文本字段。

    页面表单里很多字段允许留空。这里把空字符串统一折叠成 `None`，避免数据库里
    同时存在 `''` 和 `NULL` 两套语义。
    """

    if raw_value is None:
        return None
    value = raw_value.strip()
    if not value:
        return None
    if max_length is not None and len(value) > max_length:
        raise SettingsFlowError(status_code=400, detail="optional text field is too long")
    return value


def normalize_pcg_class(raw_value: int) -> int:
    """校验 PCG 大类取值。"""

    if raw_value < 1 or raw_value > 7:
        raise SettingsFlowError(status_code=400, detail="pcg class must be between 1 and 7")
    return raw_value


def normalize_balance_direction(raw_value: str | None) -> str | None:
    """校验自然余额方向。"""

    value = normalize_optional_text(raw_value)
    if value is None:
        return None
    normalized = value.upper()
    if normalized not in PCG_BALANCE_DIRECTIONS:
        raise SettingsFlowError(status_code=400, detail="balance direction is not supported")
    return normalized


def normalize_industry_scope(raw_values: list[str] | None) -> list[str]:
    """归一化行业范围数组。

    分类链路依赖 `industry_scope` 做可见性过滤，所以这里会做三件事：
    1. 去空白，避免前端输入 `" generic "` 这种脏值。
    2. 统一转小写，避免 `Service/service` 命中不一致。
    3. 按首次出现顺序去重，保证页面再次打开时不会抖动排序。
    """

    normalized_items: list[str] = []
    seen: set[str] = set()
    for raw_value in raw_values or []:
        candidate = raw_value.strip().lower()
        if not candidate or candidate in seen:
            continue
        seen.add(candidate)
        normalized_items.append(candidate)
    return normalized_items or list(PCG_DEFAULT_INDUSTRY_SCOPE)


def normalize_pcg_payload(raw_payload: dict[str, Any]) -> dict[str, Any]:
    """把页面提交的 payload 转换成可直接落库的值对象。"""

    return {
        "pcg_class": normalize_pcg_class(int(raw_payload["pcg_class"])),
        "accounting_standard": normalize_required_text(
            raw_payload.get("accounting_standard") or PCG_DEFAULT_ACCOUNTING_STANDARD,
            field_label="accounting standard",
        ),
        "chart_version": normalize_required_text(
            raw_payload.get("chart_version") or PCG_DEFAULT_CHART_VERSION,
            field_label="chart version",
        ),
        "label_fr": normalize_required_text(raw_payload["label_fr"], field_label="label_fr"),
        "label_en": normalize_optional_text(raw_payload.get("label_en")),
        "label_zh": normalize_optional_text(raw_payload.get("label_zh")),
        "display_name_sme": normalize_required_text(
            raw_payload["display_name_sme"],
            field_label="display_name_sme",
        ),
        "display_name_fr": normalize_required_text(
            raw_payload["display_name_fr"],
            field_label="display_name_fr",
        ),
        "display_name_en": normalize_optional_text(raw_payload.get("display_name_en")),
        "display_name_zh": normalize_optional_text(raw_payload.get("display_name_zh")),
        "balance_direction": normalize_balance_direction(raw_payload.get("balance_direction")),
        "needs_invoice": bool(raw_payload.get("needs_invoice", True)),
        "industry_scope": normalize_industry_scope(raw_payload.get("industry_scope")),
        "report_bucket": normalize_optional_text(raw_payload.get("report_bucket")),
        "allow_manual_classification": bool(raw_payload.get("allow_manual_classification", True)),
        "legal_ref": normalize_optional_text(raw_payload.get("legal_ref")),
        "icon": normalize_optional_text(
            raw_payload.get("icon"),
            max_length=PCG_ICON_MAX_LENGTH,
        ),
        "color": normalize_optional_text(
            raw_payload.get("color"),
            max_length=PCG_COLOR_MAX_LENGTH,
        ),
        "is_active": bool(raw_payload.get("is_active", True)),
    }
