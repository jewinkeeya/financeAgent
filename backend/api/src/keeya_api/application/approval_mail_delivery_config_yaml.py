from __future__ import annotations

from os import environ

from keeya_api.infra.local_config import (
    normalize_config_key,
    nullable_str,
    parse_yaml_scalar,
    read_string_from_config,
    read_value_by_path,
    read_value_from_config,
    strip_inline_comment,
)
from keeya_api.infra.local_config import (
    parse_simple_yaml_mapping as _parse_simple_yaml_mapping,
)


def parse_simple_yaml_mapping(raw_text: str) -> dict[str, object]:
    """解析本地 YAML 映射；实现委托给共享 local_config 轻量解析器。"""

    return _parse_simple_yaml_mapping(raw_text)


def first_non_empty_env(*keys: str, default: str = "") -> str:
    """读取第一组非空环境变量，避免配置 loader 分散处理空字符串。"""

    for key in keys:
        value = environ.get(key)
        if value is None:
            continue
        normalized = value.strip()
        if normalized:
            return normalized
    return default


def parse_bool_value(raw_value: object, *, default: bool) -> bool:
    """把 YAML/env 标量转成 bool；未知值回退默认值。"""

    if isinstance(raw_value, bool):
        return raw_value
    if isinstance(raw_value, str):
        return parse_bool_env(raw_value, default=default)
    return default


def parse_int_value(raw_value: object, *, default: int) -> int:
    """把 YAML/env 标量转成 int；未知值回退默认值。"""

    if isinstance(raw_value, int):
        return raw_value
    if isinstance(raw_value, str):
        return parse_int_env(raw_value, default=default)
    return default


def parse_bool_env(raw_value: str | None, *, default: bool) -> bool:
    """解析布尔环境变量，保持 DirectMail/SMTP loader 的容错口径一致。"""

    if raw_value is None:
        return default
    normalized = raw_value.strip().lower()
    if normalized in {"1", "true", "yes", "y", "on"}:
        return True
    if normalized in {"0", "false", "no", "n", "off"}:
        return False
    return default


def parse_int_env(raw_value: str | None, *, default: int) -> int:
    """解析整型环境变量，非法输入不抛出 secret/config 原文。"""

    if raw_value is None:
        return default
    normalized = raw_value.strip()
    if not normalized:
        return default
    try:
        return int(normalized)
    except ValueError:
        return default


__all__ = [
    "first_non_empty_env",
    "normalize_config_key",
    "nullable_str",
    "parse_bool_env",
    "parse_bool_value",
    "parse_int_env",
    "parse_int_value",
    "parse_simple_yaml_mapping",
    "parse_yaml_scalar",
    "read_string_from_config",
    "read_value_by_path",
    "read_value_from_config",
    "strip_inline_comment",
]
