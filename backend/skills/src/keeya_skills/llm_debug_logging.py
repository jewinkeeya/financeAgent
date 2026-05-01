from __future__ import annotations

import logging
import os
import sys
from collections.abc import Mapping, Sequence
from uuid import uuid4

LLM_DEBUG_LOGGER_NAME = "keeya.llm_debug"
LLM_DEBUG_ENV = "KEEYA_LLM_DEBUG_LOGGING"
LLM_DEBUG_MAX_STRING_ENV = "KEEYA_LLM_DEBUG_MAX_STRING_CHARS"
PROJECT_LOG_LEVEL_ENV = "KEEYA_LOG_LEVEL"

_DEFAULT_MAX_STRING_CHARS = 12_000
_LLM_DEBUG_CONSOLE_HANDLER_MARKER = "_keeya_llm_debug_console_handler"
_TRUE_VALUES = {"1", "true", "yes", "on"}
_LOG_LEVELS = {
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "warning": logging.WARNING,
    "warn": logging.WARNING,
    "error": logging.ERROR,
    "critical": logging.CRITICAL,
}
_SENSITIVE_KEY_PARTS = (
    "api-key",
    "apikey",
    "api_key",
    "authorization",
    "password",
    "secret",
    "access-token",
    "refresh-token",
    "bearer-token",
)
_SENSITIVE_EXACT_KEYS = {"token"}
_BINARY_OR_BASE64_KEYS = {
    "data",
    "bytes",
    "file-bytes",
    "raw-bytes",
    "content-bytes",
}


def log_llm_request(
    *,
    call_site: str,
    provider: str,
    model: str | None,
    request: object,
) -> str | None:
    """Emit one sanitized LLM request event when local debug logging is enabled."""

    if not llm_debug_logging_enabled():
        return None

    call_id = uuid4().hex
    _llm_debug_logger().info(
        "llm.request %s%s",
        {
            "event_type": "llm.request",
            "call_id": call_id,
            "call_site": call_site,
            "provider": provider,
            "model": model,
            "request": sanitize_llm_debug_payload(request),
        },
        "",
    )
    return call_id


def log_llm_response(
    *,
    call_id: str | None,
    call_site: str,
    provider: str,
    model: str | None,
    response: object,
) -> None:
    """Emit one sanitized LLM response/error event paired with the request event."""

    if not llm_debug_logging_enabled():
        return

    _llm_debug_logger().info(
        "llm.response %s%s",
        {
            "event_type": "llm.response",
            "call_id": call_id,
            "call_site": call_site,
            "provider": provider,
            "model": model,
            "response": sanitize_llm_debug_payload(response),
        },
        "",
    )


def llm_debug_logging_enabled(environ: Mapping[str, str] | None = None) -> bool:
    """Return whether full provider request/response debug logging is enabled."""

    source = os.environ if environ is None else environ
    value = source.get(LLM_DEBUG_ENV)
    return isinstance(value, str) and value.strip().casefold() in _TRUE_VALUES


def sanitize_llm_debug_payload(value: object) -> object:
    """Redact secrets and binary/base64 blobs before writing provider debug logs.

    中文注释：该日志面向本地开发调试，会保留 prompt 和模型文本结果，便于定位
    provider 行为；但 API key、Authorization、base64 文件正文必须在统一入口脱敏，
    防止调试日志把凭证或原始文件字节扩散出去。
    """

    return _sanitize_value(value, depth=0)


def _sanitize_value(value: object, *, depth: int) -> object:
    if depth > 10:
        return f"<redacted:max-depth:{type(value).__name__}>"

    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return _truncate_string(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<redacted:bytes:{len(value)}>"
    if isinstance(value, Mapping):
        sanitized: dict[str, object] = {}
        for raw_key, raw_item in value.items():
            key = str(raw_key)
            normalized_key = _normalize_key(key)
            if normalized_key in _BINARY_OR_BASE64_KEYS:
                sanitized[key] = "<redacted:binary-or-base64>"
            elif _is_sensitive_key(normalized_key):
                sanitized[key] = "<redacted>"
            else:
                sanitized[key] = _sanitize_value(raw_item, depth=depth + 1)
        return sanitized
    if isinstance(value, Sequence):
        return [_sanitize_value(item, depth=depth + 1) for item in value]

    return _truncate_string(_object_summary(value))


def _llm_debug_logger() -> logging.Logger:
    logger = logging.getLogger(LLM_DEBUG_LOGGER_NAME)
    _ensure_llm_debug_console_handler(logger)
    return logger


def _ensure_llm_debug_console_handler(logger: logging.Logger) -> None:
    """Make local LLM debug logs visible even when the app logger is minimal."""

    # 中文注释：本地 uvicorn 启动时不一定给 root logger 安装 console handler，
    # 因此调试开关打开后需要由 LLM debug logger 自己把日志写到 stderr。
    level = _project_log_level(os.environ)
    for handler in logger.handlers:
        if getattr(handler, _LLM_DEBUG_CONSOLE_HANDLER_MARKER, False):
            handler.setLevel(level)
            _ensure_project_level(logger, level)
            return

    handler = logging.StreamHandler(sys.stderr)
    setattr(handler, _LLM_DEBUG_CONSOLE_HANDLER_MARKER, True)
    handler.setLevel(level)
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    _ensure_project_level(logger, level)


def _ensure_project_level(logger: logging.Logger, level: int) -> None:
    # AI 编辑注释：LLM debug 日志是否记录 request/response 由 KEEYA_LLM_DEBUG_LOGGING
    # 控制；记录后的可见性则跟随项目级 KEEYA_LOG_LEVEL，避免本地 dev 出现
    # “普通应用日志是 warning，但模型 prompt 仍按 INFO 强行刷屏”的分叉。
    logger.setLevel(level)


def _project_log_level(environ: Mapping[str, str]) -> int:
    raw_value = environ.get(PROJECT_LOG_LEVEL_ENV, "info")
    normalized = str(raw_value).strip().casefold()
    return _LOG_LEVELS.get(normalized, logging.INFO)


def _is_sensitive_key(normalized_key: str) -> bool:
    return normalized_key in _SENSITIVE_EXACT_KEYS or any(
        part in normalized_key for part in _SENSITIVE_KEY_PARTS
    )


def _normalize_key(key: str) -> str:
    return key.strip().casefold().replace("_", "-")


def _truncate_string(value: str) -> str:
    max_chars = _max_string_chars(os.environ)
    if len(value) <= max_chars:
        return value
    omitted = len(value) - max_chars
    return f"{value[:max_chars]}<truncated:{omitted} chars>"


def _max_string_chars(environ: Mapping[str, str]) -> int:
    raw_value = environ.get(LLM_DEBUG_MAX_STRING_ENV)
    if raw_value is None:
        return _DEFAULT_MAX_STRING_CHARS
    try:
        parsed = int(raw_value)
    except ValueError:
        return _DEFAULT_MAX_STRING_CHARS
    return max(1_000, parsed)


def _object_summary(value: object) -> str:
    text = repr(value)
    if text.startswith("<") and text.endswith(">"):
        return text
    return f"{type(value).__name__}({text})"
