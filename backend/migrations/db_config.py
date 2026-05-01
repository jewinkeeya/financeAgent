from __future__ import annotations

from collections.abc import Mapping

from sqlalchemy.engine import URL

EXPLICIT_DATABASE_URL_KEY = "KEEYA_DATABASE_URL"
DATABASE_DRIVER_KEY = "KEEYA_DB_DRIVER"
DATABASE_HOST_KEY = "KEEYA_DB_HOST"
DATABASE_PORT_KEY = "KEEYA_DB_PORT"
DATABASE_NAME_KEY = "KEEYA_DB_NAME"
DATABASE_USER_KEY = "KEEYA_DB_USER"
DATABASE_PASSWORD_KEY = "KEEYA_DB_PASSWORD"

_SPLIT_DATABASE_KEYS = (
    DATABASE_HOST_KEY,
    DATABASE_NAME_KEY,
    DATABASE_USER_KEY,
    DATABASE_PASSWORD_KEY,
)


def escape_configparser_value(value: str) -> str:
    return value.replace("%", "%%")


def resolve_database_url(env: Mapping[str, str], fallback_url: str | None) -> str:
    # 数据库切换入口（迁移与运行时公共解析层）：
    # 优先级 1：KEEYA_DATABASE_URL（建议外部 PostgreSQL 直接给完整 URL）。
    # 优先级 2：KEEYA_DB_HOST/PORT/NAME/USER/PASSWORD（可选 KEEYA_DB_DRIVER）。
    # 优先级 3：fallback_url（通常是本地 SQLite）。
    #
    # 切换示例：
    # export KEEYA_DATABASE_URL='postgresql+psycopg://user:pass@host:5432/db'
    # 或：
    # export KEEYA_DB_HOST='host'; export KEEYA_DB_PORT='5432'
    # export KEEYA_DB_NAME='db'; export KEEYA_DB_USER='user'
    # export KEEYA_DB_PASSWORD='pass'
    explicit_url = env.get(EXPLICIT_DATABASE_URL_KEY)
    if explicit_url:
        return explicit_url

    provided_split_keys = tuple(key for key in _SPLIT_DATABASE_KEYS if env.get(key))
    if provided_split_keys:
        missing_keys = tuple(key for key in _SPLIT_DATABASE_KEYS if not env.get(key))
        if missing_keys:
            missing = ", ".join(missing_keys)
            raise ValueError(f"missing required PostgreSQL env vars: {missing}")

        drivername = env.get(DATABASE_DRIVER_KEY, "postgresql+psycopg")
        port = int(env.get(DATABASE_PORT_KEY, "5432"))
        return URL.create(
            drivername=drivername,
            username=env[DATABASE_USER_KEY],
            password=env[DATABASE_PASSWORD_KEY],
            host=env[DATABASE_HOST_KEY],
            port=port,
            database=env[DATABASE_NAME_KEY],
        ).render_as_string(hide_password=False)

    if fallback_url is None:
        raise ValueError("database URL is not configured")

    return fallback_url
