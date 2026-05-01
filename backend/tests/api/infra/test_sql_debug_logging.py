from __future__ import annotations

import logging
from pathlib import Path

import pytest
from sqlalchemy import text

from keeya_api.infra.sql_debug_logging import _render_sql_with_parameters


def test_runtime_database_engine_logs_executed_sql_with_parameter_values(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """SQL debug 日志只打印带参数值的 SQL，不追加参数 JSON、耗时或 rowcount。"""

    from keeya_api.infra.database import get_engine, reset_engine_cache

    database_path = tmp_path / "sql_debug_logging.db"
    monkeypatch.setenv("KEEYA_DATABASE_URL", f"sqlite:///{database_path}")
    reset_engine_cache()
    caplog.set_level(logging.DEBUG, logger="keeya_api.infra.sql_debug_logging")

    try:
        engine = get_engine()
        with engine.begin() as connection:
            connection.execute(
                text("SELECT :visible_value AS visible_value, :password AS password"),
                {"visible_value": "debug-visible", "password": "plain-password"},
            ).mappings().all()
    finally:
        reset_engine_cache()

    sql_debug_messages = [
        record.getMessage()
        for record in caplog.records
        if record.name == "keeya_api.infra.sql_debug_logging"
    ]

    assert sql_debug_messages == [
        "this is debug info SELECT 'debug-visible' AS visible_value, "
        "'plain-password' AS password"
    ]
    rendered = "\n".join(sql_debug_messages)
    assert "event_type" not in rendered
    assert "parameters" not in rendered
    assert "rowcount" not in rendered
    assert "duration_ms" not in rendered
    assert "executemany" not in rendered
    assert "debug-visible" in rendered
    assert "plain-password" in rendered


def test_sql_debug_logging_renders_psycopg_named_parameters() -> None:
    """PostgreSQL/psycopg 的命名占位符也要在单行 SQL 中带出参数值。"""

    rendered_sql = _render_sql_with_parameters(
        "SELECT * FROM chat_messages WHERE chat_session_id = "
        "%(chat_session_id_1)s::VARCHAR ORDER BY sequence_no DESC "
        "LIMIT %(param_1)s::INTEGER",
        {
            "chat_session_id_1": "chat_session_o'hara",
            "param_1": 6,
        },
    )

    assert rendered_sql == (
        "SELECT * FROM chat_messages WHERE chat_session_id = "
        "'chat_session_o''hara'::VARCHAR ORDER BY sequence_no DESC LIMIT 6::INTEGER"
    )
