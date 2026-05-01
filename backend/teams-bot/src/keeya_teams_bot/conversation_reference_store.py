from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import Select, or_, select
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.auth.tokens import build_teams_binding_source_id, generate_teams_binding_id
from migrations.schema import teams_user_bindings

_ACTIVE_BINDING_STATUS = "active"
_DEFAULT_CHANNEL = "team_bot"


@dataclass(frozen=True, slots=True)
class TeamsConversationReference:
    company_id: str
    user_id: str
    teams_user_id: str
    tenant_id: str
    user_aad_id: str
    channel: str
    service_url: str
    conversation_id: str
    bot_id: str | None
    source: str | None = None


def normalize_conversation_reference(value: object) -> dict[str, object]:
    """把 Teams/Bot Framework conversation reference 归一为最小发送字段。

    中文说明：
    真实 Teams 租户回调里常见字段是 `serviceUrl`、`conversation.id`、
    `bot.id`；历史 fake/测试数据又可能已经是 snake_case。store 对外只暴露
    `service_url/conversation_id/bot_id`，避免 proactive 发送端理解多种 shape。
    """

    raw_reference = _mapping_value(value)
    service_url = _string_value(raw_reference.get("service_url") or raw_reference.get("serviceUrl"))
    conversation = _mapping_value(raw_reference.get("conversation"))
    conversation_id = _string_value(
        raw_reference.get("conversation_id")
        or raw_reference.get("conversationId")
        or conversation.get("id")
    )
    bot = _mapping_value(raw_reference.get("bot"))
    bot_id = _string_value(
        raw_reference.get("bot_id") or raw_reference.get("botId") or bot.get("id")
    )
    if not service_url or not conversation_id:
        return {}
    normalized: dict[str, object] = {
        "service_url": service_url,
        "conversation_id": conversation_id,
    }
    if bot_id:
        normalized["bot_id"] = bot_id
    return normalized


def upsert_conversation_reference(
    connection: Connection,
    *,
    company_id: str,
    user_id: str,
    teams_user_id: str,
    tenant_id: str,
    user_aad_id: str,
    channel: str,
    conversation_reference: object,
    source: str,
    now: datetime | None = None,
) -> TeamsConversationReference:
    """按真实 Teams 身份写入或更新 conversation reference。

    中文说明：
    本任务不新增 migration，因此 `(tenant_id, user_aad_id, channel)` 中的
    tenant/user 继续写到既有列，channel/source 写到 JSON reference 元数据里。
    upsert 时优先用 `tenant:oid` 外部身份键匹配，其次兼容已有 company/user 或
    teams_user_id 绑定，避免 membersAdded、deep link、card action 三个入口互相插重。
    """

    normalized = normalize_conversation_reference(conversation_reference)
    service_url = _string_value(normalized.get("service_url"))
    conversation_id = _string_value(normalized.get("conversation_id"))
    if not service_url:
        raise ValueError("conversation_reference.service_url is required")
    if not conversation_id:
        raise ValueError("conversation_reference.conversation_id is required")

    occurred_at = now or datetime.now(UTC)
    normalized_channel = _string_value(channel) or _DEFAULT_CHANNEL
    normalized_source = _string_value(source)
    payload_reference = dict(normalized)
    payload_reference["channel"] = normalized_channel
    payload_reference["source"] = normalized_source
    payload_reference["updated_at"] = occurred_at.isoformat().replace("+00:00", "Z")
    binding_source_id = build_teams_binding_source_id(
        teams_tenant_id=tenant_id,
        teams_object_id=user_aad_id,
    )
    existing = _find_existing_binding(
        connection=connection,
        company_id=company_id,
        user_id=user_id,
        teams_user_id=teams_user_id,
        binding_source_id=binding_source_id,
    )
    values: dict[str, object | None] = {
        "company_id": company_id,
        "user_id": user_id,
        "teams_user_id": teams_user_id,
        "binding_id": binding_source_id,
        "teams_tenant_id": tenant_id,
        "teams_object_id": user_aad_id,
        "teams_conversation_id": conversation_id,
        "conversation_reference": json.loads(json.dumps(payload_reference)),
        "binding_status": _ACTIVE_BINDING_STATUS,
        "matched_by": "tid_oid",
        "updated_at": occurred_at,
    }
    if existing is None:
        values["id"] = generate_teams_binding_id(
            company_id=company_id,
            teams_user_id=teams_user_id,
        )
        values["created_at"] = occurred_at
        connection.execute(teams_user_bindings.insert().values(**values))
    else:
        connection.execute(
            teams_user_bindings.update()
            .where(teams_user_bindings.c.id == existing["id"])
            .values(**values)
        )

    return TeamsConversationReference(
        company_id=company_id,
        user_id=user_id,
        teams_user_id=teams_user_id,
        tenant_id=tenant_id,
        user_aad_id=user_aad_id,
        channel=normalized_channel,
        service_url=service_url,
        conversation_id=conversation_id,
        bot_id=_string_value(normalized.get("bot_id")),
        source=normalized_source,
    )


def load_conversation_reference(
    connection: Connection,
    *,
    tenant_id: str,
    user_aad_id: str,
    channel: str = _DEFAULT_CHANNEL,
) -> TeamsConversationReference | None:
    """按 `(tenant_id, user_aad_id, channel)` 读取 active conversation reference。"""

    normalized_channel = _string_value(channel) or _DEFAULT_CHANNEL
    statement: Select[tuple[object, ...]] = (
        select(teams_user_bindings)
        .where(
            teams_user_bindings.c.teams_tenant_id == tenant_id,
            teams_user_bindings.c.teams_object_id == user_aad_id,
            teams_user_bindings.c.binding_status == _ACTIVE_BINDING_STATUS,
        )
        .order_by(teams_user_bindings.c.updated_at.desc())
    )
    for row in connection.execute(statement).mappings().all():
        loaded = _reference_from_row(row, expected_channel=normalized_channel)
        if loaded is not None:
            return loaded
    return None


def _find_existing_binding(
    *,
    connection: Connection,
    company_id: str,
    user_id: str,
    teams_user_id: str,
    binding_source_id: str | None,
) -> RowMapping | None:
    match_clauses = [
        teams_user_bindings.c.user_id == user_id,
        teams_user_bindings.c.teams_user_id == teams_user_id,
    ]
    if binding_source_id is not None:
        match_clauses.append(teams_user_bindings.c.binding_id == binding_source_id)
    statement: Select[tuple[object, ...]] = select(teams_user_bindings).where(
        teams_user_bindings.c.company_id == company_id,
        or_(*match_clauses),
    )
    return connection.execute(statement).mappings().one_or_none()


def _reference_from_row(
    row: RowMapping,
    *,
    expected_channel: str,
) -> TeamsConversationReference | None:
    raw_reference = _mapping_value(row.get("conversation_reference"))
    reference_channel = _string_value(raw_reference.get("channel")) or _DEFAULT_CHANNEL
    if reference_channel != expected_channel:
        return None
    normalized = normalize_conversation_reference(raw_reference)
    conversation_id = _string_value(
        normalized.get("conversation_id") or row.get("teams_conversation_id")
    )
    service_url = _string_value(normalized.get("service_url"))
    if not service_url or not conversation_id:
        return None
    tenant_id = _string_value(row.get("teams_tenant_id"))
    user_aad_id = _string_value(row.get("teams_object_id"))
    if not tenant_id or not user_aad_id:
        return None
    return TeamsConversationReference(
        company_id=str(row["company_id"]),
        user_id=str(row["user_id"]),
        teams_user_id=str(row["teams_user_id"]),
        tenant_id=tenant_id,
        user_aad_id=user_aad_id,
        channel=reference_channel,
        service_url=service_url,
        conversation_id=conversation_id,
        bot_id=_string_value(normalized.get("bot_id")),
        source=_string_value(raw_reference.get("source")),
    )


def _mapping_value(value: object) -> Mapping[str, object]:
    if isinstance(value, Mapping):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except ValueError:
            return {}
        if isinstance(parsed, Mapping):
            return parsed
    return {}


def _string_value(value: object) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None
