from __future__ import annotations

from functools import lru_cache
from os import environ

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

from keeya_api.infra.sql_debug_logging import attach_sql_debug_logging
from migrations.db_config import resolve_database_url

# 运行时兜底库：当未设置 KEEYA_DATABASE_URL 与 KEEYA_DB_* 时使用本地 SQLite。
# 如需切外部 PostgreSQL，请在启动前设置：
# export KEEYA_DATABASE_URL='postgresql+psycopg://user:pass@host:5432/db'
DEFAULT_DATABASE_URL = "sqlite:///./output/keeya_demo.db"
_OPEN_ENGINE_URLS: set[str] = set()


def resolve_runtime_database_url() -> str:
    # 数据库选择逻辑统一复用 migrations/db_config.py 的优先级解析。
    return resolve_database_url(environ, DEFAULT_DATABASE_URL)


def _engine_kwargs(database_url: str) -> dict[str, object]:
    # SQLite 本地调试模式：仅禁用单线程校验，不涉及远程连接池配置。
    if database_url.startswith("sqlite"):
        return {
            "connect_args": {"check_same_thread": False},
        }
    # PostgreSQL / 远程数据库：配置连接池探活与回收策略，避免跨网络时分发死连接。
    # pool_pre_ping=True 在每次 checkout 时先发一条轻量 SELECT 1 验证连接是否存活；
    # pool_recycle=1800（30 分钟）主动回收超过该时间的连接，防止 RDS/防火墙中间设备静默断开。
    return {
        "pool_pre_ping": True,
        "pool_recycle": 1800,
        "connect_args": {
            "connect_timeout": 5,
        },
    }


@lru_cache(maxsize=4)
def _get_engine(database_url: str) -> Engine:
    _OPEN_ENGINE_URLS.add(database_url)
    # AI 编辑注释：运行时所有正式数据库访问都经由这个 engine 工厂。
    # 在这里统一挂载极简 SQL debug 日志，避免每个 store 单独接线，同时日志只打印 SQL 本体。
    return attach_sql_debug_logging(
        create_engine(database_url, future=True, **_engine_kwargs(database_url))
    )


def get_engine() -> Engine:
    return _get_engine(resolve_runtime_database_url())


def reset_engine_cache() -> None:
    for database_url in tuple(_OPEN_ENGINE_URLS):
        _get_engine(database_url).dispose()
    _get_engine.cache_clear()
    _OPEN_ENGINE_URLS.clear()
