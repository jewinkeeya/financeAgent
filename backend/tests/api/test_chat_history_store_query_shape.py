"""聊天历史查询 SQL 形态测试。

这组测试不验证业务数据，而是守护 Main Chat 历史分页的性能不变量：
读取消息页时必须保持 `(chat_session_id, sequence_no)` 复合索引友好的 WHERE / ORDER BY
形态，并避免把不参与回放的整行大 JSON 字段一起拉回。
"""

from __future__ import annotations

from keeya_api.infra.chat_history_store import _build_chat_session_messages_page_statement


def test_chat_message_page_statement_is_composite_index_friendly() -> None:
    """消息分页查询必须显式围绕 chat_session_id + sequence_no 复合索引组织。"""

    statement = _build_chat_session_messages_page_statement(
        chat_session_id="chat_session_1",
        limit=5,
        before_sequence_no=42,
    )

    compiled_sql = _normalize_sql(str(statement.compile()))

    assert compiled_sql.startswith(
        "SELECT chat_messages.sequence_no, chat_messages.payload_json FROM chat_messages"
    )
    assert "WHERE chat_messages.chat_session_id =" in compiled_sql
    assert "chat_messages.sequence_no <" in compiled_sql
    assert (
        "ORDER BY chat_messages.chat_session_id ASC, chat_messages.sequence_no DESC"
        in compiled_sql
    )
    assert "LIMIT" in compiled_sql


def _normalize_sql(sql: str) -> str:
    return " ".join(sql.split())
