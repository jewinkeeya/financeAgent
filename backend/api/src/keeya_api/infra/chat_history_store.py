"""聊天历史持久化原语。

本模块只负责 `chat_sessions` / `chat_messages` 的单次读写，不承担鉴权、
平台判定或 Main Chat / Teams Bot 业务语义。上层 service 负责决定何时写入、
写入哪类消息，以及哪些入口端应该互相隔离。
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime

from sqlalchemy import Select, func, select, update
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.chat_history.utils import (
    build_chat_message_id,
    build_chat_session_id,
    ensure_json_mapping,
    extract_text_preview,
    sanitize_chat_history_storage_values,
)
from migrations.schema import chat_messages, chat_sessions


def ensure_chat_session(
    *,
    connection: Connection,
    company_id: str,
    user_id: str,
    agent_id: str,
    thread_id: str,
    channel: str,
    client_platform: str,
    entry_point: str,
    session_ref: str | None,
    occurred_at: datetime | None = None,
) -> RowMapping:
    """按“用户 + 平台 + 入口 + thread”确保存在一条聊天会话记录。"""

    normalized_occurred_at = occurred_at or datetime.now(UTC)
    existing = connection.execute(
        select(chat_sessions).where(
            chat_sessions.c.company_id == company_id,
            chat_sessions.c.user_id == user_id,
            chat_sessions.c.agent_id == agent_id,
            chat_sessions.c.thread_id == thread_id,
            chat_sessions.c.client_platform == client_platform,
            chat_sessions.c.entry_point == entry_point,
        )
    ).mappings().one_or_none()

    if existing is not None:
        connection.execute(
            update(chat_sessions)
            .where(chat_sessions.c.id == existing["id"])
            .values(
                channel=channel,
                session_ref=session_ref,
                last_message_at=normalized_occurred_at,
                updated_at=normalized_occurred_at,
            )
        )
        return connection.execute(
            select(chat_sessions).where(chat_sessions.c.id == existing["id"])
        ).mappings().one()

    chat_session_id = build_chat_session_id()
    connection.execute(
        chat_sessions.insert().values(
            id=chat_session_id,
            company_id=company_id,
            user_id=user_id,
            agent_id=agent_id,
            thread_id=thread_id,
            channel=channel,
            client_platform=client_platform,
            entry_point=entry_point,
            session_ref=session_ref,
            last_message_at=normalized_occurred_at,
            created_at=normalized_occurred_at,
            updated_at=normalized_occurred_at,
        )
    )
    return connection.execute(
        select(chat_sessions).where(chat_sessions.c.id == chat_session_id)
    ).mappings().one()


def append_chat_message(
    *,
    connection: Connection,
    chat_session_id: str,
    company_id: str,
    user_id: str,
    agent_id: str,
    thread_id: str,
    channel: str,
    client_platform: str,
    entry_point: str,
    message_role: str,
    content: object,
    metadata: Mapping[str, object] | None,
    payload: Mapping[str, object],
    source_message_id: str | None = None,
    occurred_at: datetime | None = None,
) -> None:
    """向指定聊天会话顺序追加一条消息。"""

    normalized_occurred_at = occurred_at or datetime.now(UTC)
    sanitized_content, sanitized_metadata, sanitized_payload = sanitize_chat_history_storage_values(
        content=content,
        metadata=metadata,
        payload=payload,
    )
    next_sequence_no = _resolve_next_sequence_no(
        connection=connection,
        chat_session_id=chat_session_id,
    )
    # 中文注释：消息表把 `payload_json` 与 `text_preview` 同时保存：
    # 1. `payload_json` 作为 Main Chat 恢复渲染的直接真相源；
    # 2. `text_preview` 只用于后续检索、排查和列表摘要，不参与业务计算；
    # 3. `metadata_json` 单独拆出，便于排查 `keeya_run_result` 等结构化字段。
    # AI 编辑注释：所有进入 chat_messages 的 JSON 都先经过 storage sanitizer。
    # 这让 Main Chat、Teams Bot 和后续新增入口共用同一道附件/大 payload 硬保护：
    # 数据库只保存可回放摘要和业务引用，正式文件原件仍只由 source_files 链路持有。
    connection.execute(
        chat_messages.insert().values(
            id=build_chat_message_id(),
            chat_session_id=chat_session_id,
            company_id=company_id,
            user_id=user_id,
            agent_id=agent_id,
            thread_id=thread_id,
            channel=channel,
            client_platform=client_platform,
            entry_point=entry_point,
            message_role=message_role,
            sequence_no=next_sequence_no,
            source_message_id=source_message_id,
            content_json=sanitized_content,
            metadata_json=ensure_json_mapping(sanitized_metadata),
            payload_json=sanitized_payload,
            text_preview=extract_text_preview(sanitized_content),
            created_at=normalized_occurred_at,
        )
    )
    connection.execute(
        update(chat_sessions)
        .where(chat_sessions.c.id == chat_session_id)
        .values(
            last_message_at=normalized_occurred_at,
            updated_at=normalized_occurred_at,
        )
    )


def load_recent_chat_session(
    *,
    connection: Connection,
    company_id: str,
    user_id: str,
    agent_id: str,
    client_platform: str,
    entry_point: str,
) -> RowMapping | None:
    """读取当前用户在指定入口端下最近活跃的一条聊天会话。"""

    statement: Select[tuple[object, ...]] = (
        select(chat_sessions)
        .where(
            chat_sessions.c.company_id == company_id,
            chat_sessions.c.user_id == user_id,
            chat_sessions.c.agent_id == agent_id,
            chat_sessions.c.client_platform == client_platform,
            chat_sessions.c.entry_point == entry_point,
        )
        .order_by(
            chat_sessions.c.last_message_at.desc(),
            chat_sessions.c.updated_at.desc(),
            chat_sessions.c.created_at.desc(),
        )
    )
    return connection.execute(statement).mappings().first()


def load_chat_session_messages(
    *,
    connection: Connection,
    chat_session_id: str,
    limit: int,
    before_sequence_no: int | None = None,
) -> tuple[list[RowMapping], bool]:
    """按写入顺序读取一页聊天消息，并返回是否仍有更早历史。"""

    # 中文注释：回拉历史时我们总是先按 `sequence_no desc` 倒序取 `limit + 1` 条：
    # 1. 倒序可以天然从“最新一页”向更早历史滑动；
    # 2. 多取 1 条只用于判断是否还有下一页，不把它返回给前端；
    # 3. 最终再 reverse 回正序，保证聊天窗口仍按原始会话顺序渲染。
    statement = _build_chat_session_messages_page_statement(
        chat_session_id=chat_session_id,
        limit=limit,
        before_sequence_no=before_sequence_no,
    )
    rows = list(connection.execute(statement).mappings().all())
    has_more = len(rows) > limit
    page_rows = rows[:limit]
    page_rows.reverse()
    return page_rows, has_more


def _build_chat_session_messages_page_statement(
    *,
    chat_session_id: str,
    limit: int,
    before_sequence_no: int | None = None,
) -> Select[tuple[object, ...]]:
    """构造 Main Chat 消息页查询，并保持复合索引友好的 SQL 形态。"""

    # 中文注释：历史回放实际只需要 `payload_json` 和分页游标 `sequence_no`。
    # 原来 `select(chat_messages)` 会把 content_json / metadata_json / text_preview 等整行字段
    # 一起拉回，聊天卡片或 OCR metadata 较大时会造成额外 heap / 网络 I/O；这里收窄投影，
    # 同时把 ORDER BY 写成 `(chat_session_id, sequence_no desc)`，让 SQL 形态显式贴合
    # `ix_chat_messages_session_sequence(chat_session_id, sequence_no)`。
    statement: Select[tuple[object, ...]] = select(
        chat_messages.c.sequence_no,
        chat_messages.c.payload_json,
    ).where(chat_messages.c.chat_session_id == chat_session_id)

    if before_sequence_no is not None:
        statement = statement.where(chat_messages.c.sequence_no < before_sequence_no)

    return statement.order_by(
        chat_messages.c.chat_session_id.asc(),
        chat_messages.c.sequence_no.desc(),
    ).limit(limit + 1)


def _resolve_next_sequence_no(
    *,
    connection: Connection,
    chat_session_id: str,
) -> int:
    current_max_sequence_no = connection.execute(
        select(func.max(chat_messages.c.sequence_no)).where(
            chat_messages.c.chat_session_id == chat_session_id
        )
    ).scalar_one()
    if current_max_sequence_no is None:
        return 1
    return int(current_max_sequence_no) + 1
