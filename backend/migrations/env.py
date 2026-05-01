from __future__ import annotations

import logging
from configparser import ConfigParser
from logging.config import fileConfig
from os import environ

from alembic import context
from sqlalchemy import engine_from_config, pool
from sqlalchemy.engine import Connection

from migrations.db_config import escape_configparser_value, resolve_database_url
from migrations.schema import metadata

logger = logging.getLogger(__name__)

config = context.config

if config.config_file_name is not None:
    # 这里必须保留应用侧既有 logger，原因是测试与运行时会在 Alembic 之外先导入
    # API 模块；如果沿用 fileConfig 的默认行为，它会把这些已创建但未在
    # alembic.ini 显式声明的 logger 全部标记为 disabled，随后像 posting telemetry
    # 这样的业务审计日志就会“接口成功但日志静默”，形成跨测试文件的隐式污染。
    fileConfig(config.config_file_name, disable_existing_loggers=False)


def _read_file_default_database_url(config_file_name: str | None) -> str | None:
    """读取磁盘 alembic.ini 中声明的原始 URL，用于识别程序化覆盖。"""

    if not config_file_name:
        return None
    parser = ConfigParser()
    parser.read(config_file_name)
    if not parser.has_section("alembic"):
        return None
    if not parser.has_option("alembic", "sqlalchemy.url"):
        return None
    return parser.get("alembic", "sqlalchemy.url")


def _resolve_alembic_database_url() -> str:
    """为 Alembic 解析最终数据库 URL。

    中文注释：运行时允许 `KEEYA_DB_*` 覆盖仓库里的默认 SQLite 配置；但 migration
    测试会通过 `Config.set_main_option("sqlalchemy.url", "...sqlite...")` 显式传入
    临时库。如果这里仍然无条件优先宿主环境变量，就会把所有 SQLite 用例劫持到外部
    PostgreSQL，表现为 `PostgresqlImpl` + 空 SQLite 文件。程序化覆盖应当优先于
    宿主环境，只有当当前 config 仍等于磁盘 alembic.ini 默认值时才允许 env 覆盖。
    """

    configured_url = config.get_main_option("sqlalchemy.url")
    file_default_url = _read_file_default_database_url(config.config_file_name)
    if configured_url and file_default_url and configured_url != file_default_url:
        return configured_url
    return resolve_database_url(environ, configured_url)


database_url = _resolve_alembic_database_url()
config.set_main_option("sqlalchemy.url", escape_configparser_value(database_url))

target_metadata = metadata


def _inline_ddl_export_enabled() -> bool:
    """读取是否启用“迁移后自动导出展示版 DDL”。"""

    raw_value = environ.get("KEEYA_EXPORT_INLINE_DDL_AFTER_MIGRATION", "1").strip().lower()
    return raw_value not in {"0", "false", "no", "off"}


def _export_inline_comment_preview_after_migration(connection: Connection) -> None:
    """在 PostgreSQL 在线迁移完成后导出“行内注释展示版 DDL”。

    中文注释：
    - 这里导出的文件只用于人眼对照（字段名/类型/注释同屏），不是可执行 SQL；
    - 仅在 PostgreSQL 下启用，避免影响 SQLite 单测与本地轻量场景；
    - 导出失败不能阻断迁移提交，否则会把“结构已变更但导出目录写权限不足”放大成迁移失败。
    """

    if not _inline_ddl_export_enabled():
        return
    if connection.dialect.name != "postgresql":
        return

    schema_name = environ.get("KEEYA_INLINE_DDL_SCHEMA", "public").strip() or "public"
    output_path = (
        environ.get("KEEYA_INLINE_DDL_OUTPUT", "output/all-tables-inline-comment-onlyRead.sql")
        .strip()
        or "output/all-tables-inline-comment-onlyRead.sql"
    )
    try:
        from scripts.export_inline_comment_ddl import export_inline_comment_preview

        exported_path = export_inline_comment_preview(
            connection,
            schema=schema_name,
            output=output_path,
        )
        logger.info("inline comment preview DDL exported: %s", exported_path)
    except Exception:  # noqa: BLE001 - 导出是增强能力，不能影响迁移主流程。
        logger.exception(
            "failed to export inline comment preview DDL "
            "(schema=%s, output=%s, database_url=%s)",
            schema_name,
            output_path,
            config.get_main_option("sqlalchemy.url"),
        )


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)

        with context.begin_transaction():
            context.run_migrations()
            _export_inline_comment_preview_after_migration(connection)


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
