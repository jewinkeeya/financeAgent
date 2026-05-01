from __future__ import annotations

from configparser import ConfigParser

from migrations.db_config import resolve_database_url


def test_resolve_database_url_prefers_explicit_database_url() -> None:
    """
    测试说明：
    测试场景标识：
    test_resolve_database_url_prefers_explicit_database_url
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    env = {
        "KEEYA_DATABASE_URL": "postgresql+psycopg://explicit-user:example-pass@db.example.invalid:5432/keeya"
    }

    assert resolve_database_url(env, "sqlite:///:memory:") == env["KEEYA_DATABASE_URL"]


def test_resolve_database_url_builds_postgres_url_from_split_env_vars() -> None:
    """
    测试说明：
    测试场景标识：
    test_resolve_database_url_builds_postgres_url_from_split_env_vars
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    env = {
        "KEEYA_DB_HOST": "pg.example.invalid",
        "KEEYA_DB_PORT": "5432",
        "KEEYA_DB_NAME": "keeya",
        "KEEYA_DB_USER": "keeya_app",
        "KEEYA_DB_PASSWORD": "example-pass!",
    }

    assert (
        resolve_database_url(env, "sqlite:///:memory:")
        == "postgresql+psycopg://keeya_app:example-pass%21@pg.example.invalid:5432/keeya"
    )


def test_resolve_database_url_raises_when_split_env_vars_are_partial() -> None:
    """
    测试说明：
    测试场景标识：
    test_resolve_database_url_raises_when_split_env_vars_are_partial
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    env = {
        "KEEYA_DB_HOST": "pg.example.invalid",
        "KEEYA_DB_NAME": "keeya",
        "KEEYA_DB_USER": "keeya_app",
    }

    try:
        resolve_database_url(env, "sqlite:///:memory:")
    except ValueError as exc:
        assert "KEEYA_DB_PASSWORD" in str(exc)
    else:
        raise AssertionError("expected ValueError when required PostgreSQL env vars are missing")


def test_escape_configparser_value_preserves_percent_encoded_database_url() -> None:
    """
    测试说明：
    测试场景标识：
    test_escape_configparser_value_preserves_percent_encoded_database_url
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from migrations.db_config import escape_configparser_value

    env = {
        "KEEYA_DB_HOST": "pg.example.invalid",
        "KEEYA_DB_PORT": "5432",
        "KEEYA_DB_NAME": "keeya",
        "KEEYA_DB_USER": "keeya_app",
        "KEEYA_DB_PASSWORD": "example-pass!",
    }
    database_url = resolve_database_url(env, "sqlite:///:memory:")
    parser = ConfigParser()
    parser.add_section("alembic")

    parser.set("alembic", "sqlalchemy.url", escape_configparser_value(database_url))

    assert parser.get("alembic", "sqlalchemy.url") == database_url
