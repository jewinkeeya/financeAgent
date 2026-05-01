"""Local backend application config helpers."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from os import environ
from pathlib import Path

logger = logging.getLogger(__name__)

APPLICATION_LOCAL_CONFIG_FILE_ENV = "KEEYA_APPLICATION_LOCAL_CONFIG_FILE"
DEFAULT_APPLICATION_LOCAL_CONFIG_FILE = Path("config") / "application-local.yml"
_BACKEND_WORKSPACE_APPLICATION_LOCAL_CONFIG_FILE = (
    Path("backend") / DEFAULT_APPLICATION_LOCAL_CONFIG_FILE
)
_ABSOLUTE_BACKEND_APPLICATION_LOCAL_CONFIG_FILE = (
    Path(__file__).resolve().parents[4] / DEFAULT_APPLICATION_LOCAL_CONFIG_FILE
)


def load_application_local_config() -> Mapping[str, object]:
    """Load the local backend YAML config file, returning an empty mapping when missing."""

    config_path = resolve_application_local_config_path()
    if not config_path.exists():
        return {}
    try:
        raw_text = config_path.read_text(encoding="utf-8")
    except OSError as exc:
        logger.warning("读取本地应用配置失败，path=%s, error=%s", config_path, exc)
        return {}
    return parse_simple_yaml_mapping(raw_text)


def resolve_application_local_config_path(
    *,
    env_var_name: str = APPLICATION_LOCAL_CONFIG_FILE_ENV,
) -> Path:
    """Resolve the local config file path with stable fallbacks across startup cwd variants."""

    configured_path = environ.get(env_var_name, "").strip()
    if configured_path:
        return Path(configured_path)
    return _resolve_default_application_local_config_path()


def _resolve_default_application_local_config_path() -> Path:
    """Pick the first existing default config path, regardless of launcher cwd."""

    cwd = Path.cwd()
    candidates = (
        cwd / DEFAULT_APPLICATION_LOCAL_CONFIG_FILE,
        cwd / _BACKEND_WORKSPACE_APPLICATION_LOCAL_CONFIG_FILE,
        _ABSOLUTE_BACKEND_APPLICATION_LOCAL_CONFIG_FILE,
    )
    # 中文注释：本仓库存在两种常见本地启动方式：
    # 1) 站在 `backend/` 目录运行，配置文件位于 `config/application-local.yml`；
    # 2) 站在仓库根目录运行 `uv --project backend ...`，配置文件实际位于
    #    `backend/config/application-local.yml`。
    # 这里先按“当前工作目录下的两种相对位置”查找，再回退到基于源码位置推导出的
    # 绝对 backend/config 路径，避免页面是否能识别本地配置取决于启动命令所在目录。
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return candidates[0]


def read_value_from_config(
    config: Mapping[str, object],
    *,
    paths: Sequence[tuple[str, ...]],
) -> object | None:
    """Read the first matching value from a simple nested mapping config."""

    for path in paths:
        value = read_value_by_path(config, path=path)
        if value is not None:
            return value
    return None


def read_value_by_path(config: Mapping[str, object], *, path: Sequence[str]) -> object | None:
    """Read one nested config value using normalized path segments."""

    current: object = config
    for key in path:
        if not isinstance(current, Mapping):
            return None
        normalized_key = normalize_config_key(key)
        candidate = current.get(normalized_key)
        if candidate is None:
            return None
        current = candidate
    return current


def read_string_from_config(
    config: Mapping[str, object],
    *,
    paths: Sequence[tuple[str, ...]],
) -> str | None:
    """Read one normalized string value from local config."""

    value = read_value_from_config(config, paths=paths)
    return nullable_str(value)


def parse_simple_yaml_mapping(raw_text: str) -> dict[str, object]:
    """Parse a simple YAML mapping with indentation and `key: value` pairs only."""

    root: dict[str, object] = {}
    stack: list[tuple[int, dict[str, object]]] = [(-1, root)]

    for raw_line in raw_text.splitlines():
        # 本地配置当前只承载少量 operator-maintained 标量值，
        # 这里继续沿用“忽略注释/空行 + 缩进映射”的轻量解析口径，避免为了
        # 单个本地文件引入新的 YAML 运行时依赖。
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue

        indent = len(raw_line) - len(raw_line.lstrip(" "))
        content = raw_line.strip()
        if ":" not in content:
            continue

        key_raw, value_raw = content.split(":", 1)
        key = normalize_config_key(key_raw)
        if not key:
            continue
        value_text = value_raw.strip()

        while len(stack) > 1 and indent <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1]

        if not value_text:
            child: dict[str, object] = {}
            parent[key] = child
            stack.append((indent, child))
            continue
        parent[key] = parse_yaml_scalar(value_text)

    return root


def parse_yaml_scalar(raw_value: str) -> object:
    """解析一个本地 YAML 标量值，并吸收环境变量占位符语法。"""

    normalized_value = strip_inline_comment(raw_value).strip()
    if not normalized_value:
        return ""
    if (
        normalized_value.startswith(("'", '"'))
        and normalized_value.endswith(("'", '"'))
        and len(normalized_value) >= 2
    ):
        normalized_value = normalized_value[1:-1]
    normalized_value = resolve_env_placeholder_scalar(normalized_value)
    if not normalized_value:
        return ""
    lower = normalized_value.lower()
    if lower in {"true", "false"}:
        return lower == "true"
    try:
        return int(normalized_value)
    except ValueError:
        return normalized_value


def resolve_env_placeholder_scalar(raw_value: str) -> str:
    """解析本地 YAML 中的 `${ENV:default}` 环境变量占位符。"""

    if not (raw_value.startswith("${") and raw_value.endswith("}")):
        return raw_value
    placeholder_body = raw_value[2:-1]
    env_key, separator, default_value = placeholder_body.partition(":")
    normalized_env_key = env_key.strip()
    if not normalized_env_key:
        return default_value if separator else raw_value

    # 这个解析器只处理整段标量就是一个占位符的简单形态，正好覆盖
    # `application-local.yml` 中 secret 字段的使用方式。环境变量存在且非空时
    # 优先使用环境变量；未设置或空字符串时再回退到冒号后的默认值，避免把
    # `${...}` 字面量误当成真实密钥传给阿里云邮件发送器。
    env_value = environ.get(normalized_env_key)
    if env_value is not None and env_value.strip():
        return env_value.strip()
    if separator:
        return default_value
    return raw_value


def strip_inline_comment(raw_value: str) -> str:
    """Strip YAML inline comments while preserving quoted `#` content."""

    in_single = False
    in_double = False
    for index, char in enumerate(raw_value):
        if char == "'" and not in_double:
            in_single = not in_single
            continue
        if char == '"' and not in_single:
            in_double = not in_double
            continue
        if char != "#" or in_single or in_double:
            continue
        if index == 0 or raw_value[index - 1].isspace():
            return raw_value[:index].rstrip()
    return raw_value.rstrip()


def normalize_config_key(raw_key: str) -> str:
    """Normalize local config keys to a stable snake_case-ish form."""

    return raw_key.strip().replace("-", "_").lower()


def nullable_str(value: object) -> str | None:
    """Return a trimmed string or `None` for empty values."""

    if value is None:
        return None
    if isinstance(value, str):
        normalized = value.strip()
        return normalized or None
    return str(value)
