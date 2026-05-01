from __future__ import annotations

import argparse
from dataclasses import dataclass

from sqlalchemy import Engine, select, update

from keeya_api.chat_history.utils import sanitize_chat_history_storage_values
from keeya_api.infra.database import get_engine
from migrations.schema import chat_messages


@dataclass(frozen=True)
class PruneHistoryPayloadResult:
    scanned_rows: int
    changed_rows: int


def prune_history_payloads(
    *,
    engine: Engine,
    apply: bool,
    batch_size: int,
    client_platform: str | None = None,
    company_id: str | None = None,
    limit: int | None = None,
    thread_id: str | None = None,
    user_id: str | None = None,
) -> PruneHistoryPayloadResult:
    """清理 Main Chat 历史里已归档的附件二进制内容。"""

    scanned_rows = 0
    changed_rows = 0
    with engine.begin() as connection:
        statement = (
            select(
                chat_messages.c.id,
                chat_messages.c.content_json,
                chat_messages.c.metadata_json,
                chat_messages.c.payload_json,
            )
            .where(chat_messages.c.entry_point == "main_chat")
            .order_by(chat_messages.c.created_at.asc(), chat_messages.c.id.asc())
        )
        if company_id is not None:
            statement = statement.where(chat_messages.c.company_id == company_id)
        if user_id is not None:
            statement = statement.where(chat_messages.c.user_id == user_id)
        if client_platform is not None:
            statement = statement.where(chat_messages.c.client_platform == client_platform)
        if thread_id is not None:
            statement = statement.where(chat_messages.c.thread_id == thread_id)
        if limit is not None:
            statement = statement.limit(limit)

        rows = connection.execute(
            statement
        ).mappings()
        for row in rows:
            scanned_rows += 1
            payload = row["payload_json"] if isinstance(row["payload_json"], dict) else {}
            sanitized_content_json, sanitized_metadata_json, next_payload = (
                sanitize_chat_history_storage_values(
                    content=row["content_json"],
                    metadata=row["metadata_json"],
                    payload=payload,
                )
            )
            if (
                next_payload == payload
                and sanitized_content_json == row["content_json"]
                and sanitized_metadata_json == row["metadata_json"]
            ):
                continue

            changed_rows += 1
            if apply:
                # AI 编辑注释：清理脚本只删除历史消息里的附件副本，不触碰 source_files。
                # 正式原件仍由上传链路和存储层持有；这里重写的是 Main Chat 回放快照。
                # 同时复用 append_chat_message 的同一套阈值压缩逻辑，避免旧 metadata/debug
                # 大对象继续留在 JSONB/TOAST 里拖慢 DBeaver `SELECT *`。
                connection.execute(
                    update(chat_messages)
                    .where(chat_messages.c.id == row["id"])
                    .values(
                        content_json=sanitized_content_json,
                        metadata_json=sanitized_metadata_json,
                        payload_json=next_payload,
                    )
                )
            if scanned_rows % max(1, batch_size) == 0:
                print(f"scanned={scanned_rows} changed={changed_rows} apply={apply}")
    return PruneHistoryPayloadResult(scanned_rows=scanned_rows, changed_rows=changed_rows)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--batch-size", type=int, default=500)
    parser.add_argument("--client-platform")
    parser.add_argument("--company-id")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--thread-id")
    parser.add_argument("--user-id")
    args = parser.parse_args()
    result = prune_history_payloads(
        engine=get_engine(),
        apply=args.apply,
        batch_size=max(1, args.batch_size),
        client_platform=args.client_platform,
        company_id=args.company_id,
        limit=args.limit,
        thread_id=args.thread_id,
        user_id=args.user_id,
    )
    mode = "apply" if args.apply else "dry-run"
    print(f"{mode}: scanned={result.scanned_rows} changed={result.changed_rows}")


if __name__ == "__main__":
    main()
