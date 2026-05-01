from __future__ import annotations

import logging
import os
import sys
from collections.abc import Mapping

PROJECT_LOG_LEVEL_ENV = "KEEYA_LOG_LEVEL"
DEFAULT_PROJECT_LOG_LEVEL = "info"

_PROJECT_LOG_HANDLER_MARKER = "_keeya_project_log_handler"
_LOG_LEVELS = {
    "trace": logging.DEBUG,
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "warning": logging.WARNING,
    "warn": logging.WARNING,
    "error": logging.ERROR,
    "critical": logging.CRITICAL,
}
_PROJECT_LOGGER_NAMES = ("keeya_api", "keeya_worker", "keeya_skills")


def configure_project_logging(
    environ: Mapping[str, str] | None = None,
    *,
    override: str | None = None,
    default_level: str = DEFAULT_PROJECT_LOG_LEVEL,
) -> str:
    """Configure root/project loggers from the shared project log level env."""

    level_name = resolve_project_log_level_name(
        environ,
        override=override,
        default_level=default_level,
    )
    level = _LOG_LEVELS[level_name]
    root_logger = logging.getLogger()
    _ensure_project_console_handler(root_logger, level)
    root_logger.setLevel(level)

    # AI 编辑注释：项目代码主要使用 `logging.getLogger(__name__)`，日志名称会落在
    # keeya_api / keeya_worker / keeya_skills 包命名空间下。这里统一设置包级阈值，
    # 让 `make dev LOG_LEVEL=debug` 能影响非 LLM 模块，而不是只调 uvicorn access log。
    for logger_name in _PROJECT_LOGGER_NAMES:
        project_logger = logging.getLogger(logger_name)
        project_logger.setLevel(level)

    # AI 编辑注释：uvicorn 自身的启动日志和 access log 会继续以 `INFO:` 前缀输出；
    # 这不代表项目级阈值没有切到 DEBUG。这里在配置完成后打一条应用侧 DEBUG
    # 诊断，给 `make dev LOG_LEVEL=debug` 一个稳定可见的验证点，同时在 info/warning
    # 模式下自然被阈值过滤，避免日常启动多出噪音。
    logging.getLogger(__name__).debug("project.logging.debug_enabled level=%s", level_name)
    return level_name


def resolve_project_log_level_name(
    environ: Mapping[str, str] | None = None,
    *,
    override: str | None = None,
    default_level: str = DEFAULT_PROJECT_LOG_LEVEL,
) -> str:
    """Return normalized project log level name accepted by uvicorn and logging."""

    source = os.environ if environ is None else environ
    raw_value = _preferred_log_level_value(source, override=override, default_level=default_level)
    normalized = str(raw_value).strip().casefold()
    if normalized in _LOG_LEVELS:
        return "warning" if normalized == "warn" else normalized
    return default_level


def resolve_project_log_level(
    environ: Mapping[str, str] | None = None,
    *,
    override: str | None = None,
    default_level: str = DEFAULT_PROJECT_LOG_LEVEL,
) -> int:
    return _LOG_LEVELS[
        resolve_project_log_level_name(
            environ,
            override=override,
            default_level=default_level,
        )
    ]


def _preferred_log_level_value(
    environ: Mapping[str, str],
    *,
    override: str | None,
    default_level: str,
) -> str:
    if override is not None and override.strip():
        return override.strip()

    primary_value = environ.get(PROJECT_LOG_LEVEL_ENV)
    if isinstance(primary_value, str) and primary_value.strip():
        return primary_value.strip()

    return default_level


def _ensure_project_console_handler(root_logger: logging.Logger, level: int) -> None:
    for handler in root_logger.handlers:
        if getattr(handler, _PROJECT_LOG_HANDLER_MARKER, False):
            handler.setLevel(level)
            return

    # AI 编辑注释：uvicorn 的默认配置通常只覆盖 uvicorn.* logger；项目自己的
    # application logger 需要一个 root stderr handler，才能在 dev 终端看到
    # `keeya_api.*` 的 INFO/DEBUG 输出。该 handler 不打印 env 值或 secret。
    handler = logging.StreamHandler(sys.stderr)
    setattr(handler, _PROJECT_LOG_HANDLER_MARKER, True)
    handler.setLevel(level)
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s %(message)s"))
    root_logger.addHandler(handler)
