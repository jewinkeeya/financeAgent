"""聊天历史应用服务。

本模块统一承接 Main Chat 与 Teams Bot 的聊天归档和回放查询：
1. 路由层只负责协议和鉴权恢复；
2. 本模块负责入口端平台隔离、消息规范化和会话查询语义；
3. 底层实际读写仍下沉到 `infra.chat_history_store`。
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.engine import RowMapping

from keeya_api.chat_history.constants import (
    CHAT_CLIENT_PLATFORM_DESKTOP,
    CHAT_CLIENT_PLATFORM_HEADER,
    CHAT_CLIENT_PLATFORM_TEAM_BOT,
    CHAT_CLIENT_PLATFORMS,
    CHAT_DEFAULT_AGENT_ID,
    CHAT_ENTRY_POINT_MAIN_CHAT,
    CHAT_ENTRY_POINT_TEAMS_BOT,
    CHAT_HISTORY_MESSAGE_LIMIT,
    CHAT_HISTORY_PAGE_SIZE_DEFAULT,
    CHAT_MESSAGE_ROLE_ASSISTANT,
    CHAT_MESSAGE_ROLE_USER,
)
from keeya_api.chat_history.utils import (
    build_chat_message_id,
    build_message_payload,
    coerce_enum_like,
    ensure_json_mapping,
    extract_latest_user_message_payload,
    is_supported_desktop_client_platform,
    sanitize_restorable_message_content,
)
from keeya_api.infra.chat_history_store import (
    append_chat_message,
    ensure_chat_session,
    load_chat_session_messages,
    load_recent_chat_session,
)
from keeya_api.infra.database import get_engine
from keeya_contracts.auth import AuthContext

TEAMS_BOT_MAIN_THREAD_ID = "bot-main-chat"
APPROVAL_CARD_REF_TYPE = "approval_ticket"
APPROVAL_CARD_REF_CARD_TYPE = "approval_submit_card"
APPROVAL_CARD_HYDRATION_SOURCE = "approval_detail"
APPROVAL_SUBMIT_REPLY_KINDS = {
    "approval_submit_card",
    "approval_preparation_card",
    "approval_submission_draft",
    "approval_draft",
}

logger = logging.getLogger(__name__)


class ChatHistoryError(RuntimeError):
    """表示聊天历史请求不满足当前入口约束。"""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def resolve_chat_client_platform(
    *,
    auth_context: AuthContext,
    raw_client_platform: str | None,
) -> str:
    """按当前鉴权 channel 解析并校验聊天入口端平台标记。"""

    normalized_channel = coerce_enum_like(auth_context.channel)
    if normalized_channel == CHAT_CLIENT_PLATFORM_TEAM_BOT:
        return CHAT_CLIENT_PLATFORM_TEAM_BOT

    normalized_client_platform = (raw_client_platform or "").strip().lower()
    if not normalized_client_platform:
        return CHAT_CLIENT_PLATFORM_DESKTOP
    if normalized_client_platform not in CHAT_CLIENT_PLATFORMS:
        raise ChatHistoryError(
            status_code=400,
            detail=f"invalid {CHAT_CLIENT_PLATFORM_HEADER.lower()} header",
        )
    if not is_supported_desktop_client_platform(normalized_client_platform):
        raise ChatHistoryError(
            status_code=400,
            detail="desktop auth scope only supports web/desktop chat platforms",
        )
    return normalized_client_platform


def archive_main_chat_run(
    *,
    auth_context: AuthContext,
    request_payload: Mapping[str, object],
    agent_id: str,
    thread_id: str,
    client_platform: str,
    assistant_message_id: str,
    final_reply_text: str,
    final_reply_result: Mapping[str, object],
) -> None:
    """把 Main Chat 当前一次问答写入统一聊天归档表。"""

    user_id = _require_user_id(auth_context)
    latest_user_message = extract_latest_user_message_payload(request_payload)
    now = datetime.now(UTC)
    with get_engine().begin() as connection:
        chat_session = ensure_chat_session(
            connection=connection,
            company_id=auth_context.company_id,
            user_id=user_id,
            agent_id=agent_id,
            thread_id=thread_id,
            channel=coerce_enum_like(auth_context.channel),
            client_platform=client_platform,
            entry_point=CHAT_ENTRY_POINT_MAIN_CHAT,
            session_ref=_coerce_session_ref(auth_context.session_id),
            occurred_at=now,
        )

        if latest_user_message is not None:
            user_archived_message_id = build_chat_message_id()
            user_message_content = sanitize_restorable_message_content(
                latest_user_message.get("content")
            )
            append_chat_message(
                connection=connection,
                chat_session_id=str(chat_session["id"]),
                company_id=auth_context.company_id,
                user_id=user_id,
                agent_id=agent_id,
                thread_id=thread_id,
                channel=coerce_enum_like(auth_context.channel),
                client_platform=client_platform,
                entry_point=CHAT_ENTRY_POINT_MAIN_CHAT,
                message_role=CHAT_MESSAGE_ROLE_USER,
                content=user_message_content,
                metadata=ensure_json_mapping(latest_user_message.get("metadata")),
                payload=build_message_payload(
                    archived_message_id=user_archived_message_id,
                    role=CHAT_MESSAGE_ROLE_USER,
                    content=user_message_content,
                    metadata=ensure_json_mapping(latest_user_message.get("metadata")),
                ),
                source_message_id=_read_source_message_id(latest_user_message.get("id")),
                occurred_at=now,
            )

        assistant_archived_message_id = build_chat_message_id()
        assistant_metadata = _build_assistant_metadata(final_reply_result)
        append_chat_message(
            connection=connection,
            chat_session_id=str(chat_session["id"]),
            company_id=auth_context.company_id,
            user_id=user_id,
            agent_id=agent_id,
            thread_id=thread_id,
            channel=coerce_enum_like(auth_context.channel),
            client_platform=client_platform,
            entry_point=CHAT_ENTRY_POINT_MAIN_CHAT,
            message_role=CHAT_MESSAGE_ROLE_ASSISTANT,
            content=final_reply_text,
            metadata=assistant_metadata,
            payload=build_message_payload(
                archived_message_id=assistant_archived_message_id,
                role=CHAT_MESSAGE_ROLE_ASSISTANT,
                content=final_reply_text,
                metadata=assistant_metadata,
            ),
            source_message_id=assistant_message_id,
            occurred_at=now,
        )


def load_recent_main_chat_history(
    *,
    auth_context: AuthContext,
    agent_id: str,
    client_platform: str,
    limit: int = CHAT_HISTORY_PAGE_SIZE_DEFAULT,
    before_sequence_no: int | None = None,
) -> dict[str, object]:
    """读取当前用户在 Main Chat 指定入口端下最近一条会话的一页消息。"""

    user_id = _require_user_id(auth_context)
    normalized_limit = max(1, min(limit, CHAT_HISTORY_MESSAGE_LIMIT))
    with get_engine().begin() as connection:
        recent_session = load_recent_chat_session(
            connection=connection,
            company_id=auth_context.company_id,
            user_id=user_id,
            agent_id=agent_id,
            client_platform=client_platform,
            entry_point=CHAT_ENTRY_POINT_MAIN_CHAT,
        )
        if recent_session is None:
            return {
                "agent_id": agent_id,
                "thread_id": "keeya-main-chat",
                "client_platform": client_platform,
                "entry_point": CHAT_ENTRY_POINT_MAIN_CHAT,
                "messages": [],
                "has_more": False,
                "next_before_sequence_no": None,
            }

        message_rows, has_more = load_chat_session_messages(
            connection=connection,
            chat_session_id=str(recent_session["id"]),
            limit=normalized_limit,
            before_sequence_no=before_sequence_no,
        )
    # 中文注释：分页游标不额外暴露数据库主键，而是复用当前页最早消息的 `sequence_no`。
    # 前端下一次回拉时只需携带 `before_sequence_no`，即可稳定地拿到“更早一页”，
    # 同时避免把 chat_messages.id 这类存储细节泄漏到接口契约层。
    next_before_sequence_no = _next_before_sequence_no(
        message_rows=message_rows,
        has_more=has_more,
    )
    restored_messages = [
        _restore_archived_message(row.get("payload_json"))
        for row in message_rows
    ]
    hydration_cache = _build_approval_card_hydration_cache(
        auth_context=auth_context,
        messages=restored_messages,
    )
    messages = [
        _hydrate_archived_message_business_refs(
            auth_context=auth_context,
            message=message,
            hydration_cache=hydration_cache,
        )
        for message in restored_messages
    ]
    return {
        "agent_id": agent_id,
        "thread_id": str(recent_session["thread_id"]),
        "client_platform": str(recent_session["client_platform"]),
        "entry_point": str(recent_session["entry_point"]),
        # 中文注释：`payload_json` 仍然保留可直接回放的聊天快照，但审批卡进入历史页时
        # 必须先把快照里的业务引用 hydrate 成当前审批详情，避免用户看到过期 submit_action。
        "messages": messages,
        "has_more": has_more,
        "next_before_sequence_no": next_before_sequence_no,
    }


def archive_teams_bot_exchange(
    *,
    company_id: str,
    user_id: str,
    conversation_id: str,
    inbound_text: str,
    outbound_text: str,
    inbound_source_message_id: str | None,
    outbound_source_message_id: str | None,
) -> None:
    """把 Teams Bot 的入站/出站文本写入统一聊天归档。"""

    now = datetime.now(UTC)
    teams_metadata = {"teams_conversation_id": conversation_id}
    with get_engine().begin() as connection:
        chat_session = ensure_chat_session(
            connection=connection,
            company_id=company_id,
            user_id=user_id,
            agent_id=CHAT_DEFAULT_AGENT_ID,
            thread_id=TEAMS_BOT_MAIN_THREAD_ID,
            channel=CHAT_CLIENT_PLATFORM_TEAM_BOT,
            client_platform=CHAT_CLIENT_PLATFORM_TEAM_BOT,
            entry_point=CHAT_ENTRY_POINT_TEAMS_BOT,
            session_ref=conversation_id,
            occurred_at=now,
        )
        inbound_archived_message_id = build_chat_message_id()
        append_chat_message(
            connection=connection,
            chat_session_id=str(chat_session["id"]),
            company_id=company_id,
            user_id=user_id,
            agent_id=CHAT_DEFAULT_AGENT_ID,
            thread_id=TEAMS_BOT_MAIN_THREAD_ID,
            channel=CHAT_CLIENT_PLATFORM_TEAM_BOT,
            client_platform=CHAT_CLIENT_PLATFORM_TEAM_BOT,
            entry_point=CHAT_ENTRY_POINT_TEAMS_BOT,
            message_role=CHAT_MESSAGE_ROLE_USER,
            content=inbound_text,
            metadata=teams_metadata,
            payload=build_message_payload(
                archived_message_id=inbound_archived_message_id,
                role=CHAT_MESSAGE_ROLE_USER,
                content=inbound_text,
                metadata=teams_metadata,
            ),
            source_message_id=inbound_source_message_id,
            occurred_at=now,
        )
        outbound_archived_message_id = build_chat_message_id()
        append_chat_message(
            connection=connection,
            chat_session_id=str(chat_session["id"]),
            company_id=company_id,
            user_id=user_id,
            agent_id=CHAT_DEFAULT_AGENT_ID,
            thread_id=TEAMS_BOT_MAIN_THREAD_ID,
            channel=CHAT_CLIENT_PLATFORM_TEAM_BOT,
            client_platform=CHAT_CLIENT_PLATFORM_TEAM_BOT,
            entry_point=CHAT_ENTRY_POINT_TEAMS_BOT,
            message_role=CHAT_MESSAGE_ROLE_ASSISTANT,
            content=outbound_text,
            metadata=teams_metadata,
            payload=build_message_payload(
                archived_message_id=outbound_archived_message_id,
                role=CHAT_MESSAGE_ROLE_ASSISTANT,
                content=outbound_text,
                metadata=teams_metadata,
            ),
            source_message_id=outbound_source_message_id,
            occurred_at=now,
        )


def _require_user_id(auth_context: AuthContext) -> str:
    user_id = auth_context.user_id
    if user_id is None:
        raise ChatHistoryError(status_code=403, detail="chat history requires user scope")
    return user_id


def _read_source_message_id(raw_message_id: object) -> str | None:
    if isinstance(raw_message_id, str) and raw_message_id.strip():
        return raw_message_id.strip()
    return None


def _coerce_session_ref(raw_session_ref: object) -> str | None:
    if isinstance(raw_session_ref, str) and raw_session_ref.strip():
        return raw_session_ref.strip()
    raw_value = getattr(raw_session_ref, "raw", None)
    if isinstance(raw_value, str) and raw_value.strip():
        return raw_value.strip()
    return None


def _build_assistant_metadata(final_reply_result: Mapping[str, object]) -> dict[str, object]:
    """构造 assistant 消息 metadata，并为审批卡补充可回源的业务引用。"""

    normalized_run_result = _with_approval_card_reference(dict(final_reply_result))
    metadata: dict[str, object] = {"keeya_run_result": normalized_run_result}
    approval_ref = _resolve_approval_card_reference(normalized_run_result)
    if approval_ref is not None:
        # 中文注释：引用同时放在 metadata 顶层和 keeya_run_result 内部：
        # 1. 顶层便于后续排查/索引 chat_messages.metadata_json；
        # 2. run_result 内部便于前端沿用现有 Main Chat 卡片恢复链路读取。
        metadata["approval_card_ref"] = approval_ref
    return metadata


def _hydrate_archived_message_business_refs(
    *,
    auth_context: AuthContext,
    message: dict[str, object],
    hydration_cache: dict[str, dict[str, object]] | None = None,
) -> dict[str, object]:
    """对历史消息里的可回源业务引用做读取时 hydration。"""

    metadata = ensure_json_mapping(message.get("metadata"))
    if metadata is None:
        return message

    run_result = ensure_json_mapping(metadata.get("keeya_run_result"))
    if run_result is None:
        return message

    normalized_run_result = _with_approval_card_reference(run_result)
    approval_ref = _resolve_approval_card_reference(normalized_run_result)
    if approval_ref is None:
        return message

    ticket_id = _read_text_from_mapping(approval_ref, "business_ref_id", "ticket_id")
    if hydration_cache is not None and ticket_id is not None and ticket_id in hydration_cache:
        hydration = hydration_cache[ticket_id]
    else:
        # AI 编辑注释：同一页历史可能包含同一审批单的多张旧快照。
        # 详情 hydrate 需要读取审批主表、workflow_context 和 evidence，不能按消息重复打。
        # 因此分页读取阶段按 ticket_id 做 page-local cache，不跨请求缓存权限结果。
        hydration = _load_approval_card_hydration(
            auth_context=auth_context,
            approval_ref=approval_ref,
        )
        if hydration_cache is not None and ticket_id is not None:
            hydration_cache[ticket_id] = hydration
    # 中文注释：hydration 只增强返回给前端的回放 payload，不反写历史快照。
    # 这样旧消息仍保留当时 assistant 的审计证据，而 UI 每次进入都能读到当前审批单状态。
    hydrated_metadata = dict(metadata)
    normalized_run_result["approval_card_ref"] = approval_ref
    normalized_run_result["approval_card_hydration"] = hydration
    hydrated_metadata["approval_card_ref"] = approval_ref
    hydrated_metadata["approval_card_hydration"] = hydration
    hydrated_metadata["keeya_run_result"] = normalized_run_result
    return {**message, "metadata": hydrated_metadata}


def _load_approval_card_hydration(
    *,
    auth_context: AuthContext,
    approval_ref: dict[str, object],
) -> dict[str, object]:
    """根据单个审批业务引用读取当前 canonical ticket 快照。"""

    ticket_id = _read_text_from_mapping(
        approval_ref,
        "business_ref_id",
        "ref_id",
        "ticket_id",
        "ticketId",
    )
    if ticket_id is None:
        return {
            **_approval_hydration_base_payload(ticket_id),
            "status": "unavailable",
            "reason_code": "missing_approval_ticket_ref",
        }

    return _load_approval_card_hydration_batch(
        auth_context=auth_context,
        approval_refs={ticket_id: approval_ref},
    ).get(
        ticket_id,
        {
            **_approval_hydration_base_payload(ticket_id),
            "status": "unavailable",
            "reason_code": "approval_hydration_failed",
        },
    )


def _build_approval_card_hydration_cache(
    *,
    auth_context: AuthContext,
    messages: Sequence[dict[str, object]],
) -> dict[str, dict[str, object]]:
    """预读取一页历史消息里的审批卡引用，避免逐消息触发数据库查询。"""

    approval_refs = _collect_approval_card_refs(messages)
    if not approval_refs:
        return {}
    return _load_approval_card_hydration_batch(
        auth_context=auth_context,
        approval_refs=approval_refs,
    )


def _collect_approval_card_refs(
    messages: Sequence[dict[str, object]],
) -> dict[str, dict[str, object]]:
    """按消息顺序收集一页历史里唯一的审批卡业务引用。"""

    approval_refs: dict[str, dict[str, object]] = {}
    for message in messages:
        metadata = ensure_json_mapping(message.get("metadata"))
        if metadata is None:
            continue
        run_result = ensure_json_mapping(metadata.get("keeya_run_result"))
        if run_result is None:
            continue
        approval_ref = _resolve_approval_card_reference(
            _with_approval_card_reference(dict(run_result))
        )
        ticket_id = _read_text_from_mapping(approval_ref, "business_ref_id", "ticket_id")
        if ticket_id is None or ticket_id in approval_refs:
            continue
        approval_refs[ticket_id] = approval_ref
    return approval_refs


def _load_approval_card_hydration_batch(
    *,
    auth_context: AuthContext,
    approval_refs: dict[str, dict[str, object]],
) -> dict[str, dict[str, object]]:
    """批量读取一页历史里的 approval_tickets 轻量快照。"""

    if not approval_refs:
        return {}

    rows_by_ticket_id: dict[str, RowMapping] = {}
    try:
        # AI 编辑注释：历史分页接口只负责让前端知道审批单是否仍存在、是否已离开草稿、
        # 以及当前 ticket_version；OCR evidence、timeline、规则命中等完整详情由卡片挂载后
        # 通过前端去重缓存异步刷新。这样 Main Chat 首屏和上滑分页不会被 N 张旧审批卡的
        # get_expense_approval_detail 聚合查询串行拖慢。
        from keeya_api.auth.actor_identity import matches_auth_actor
        from keeya_api.infra.approval_list_store import SOFT_DELETED_DRAFT_APPROVAL_STATUS
        from keeya_api.infra.approval_workflow_store import (
            approval_ticket_row_to_payload,
        )
        from migrations.schema import approval_tickets

        with get_engine().begin() as connection:
            rows = connection.execute(
                select(approval_tickets).where(
                    approval_tickets.c.company_id == auth_context.company_id,
                    approval_tickets.c.id.in_(tuple(approval_refs.keys())),
                )
            ).mappings().all()
        rows_by_ticket_id = {str(row["id"]): row for row in rows}
    except HTTPException as exc:
        return _approval_hydration_batch_unavailable(
            approval_refs,
            reason_code=_approval_hydration_http_reason_code(exc.status_code),
            http_status=exc.status_code,
        )
    except Exception:
        logger.warning(
            "approval card hydration failed",
            extra={
                "company_id": auth_context.company_id,
                "ticket_ids": list(approval_refs.keys()),
            },
            exc_info=True,
        )
        return _approval_hydration_batch_unavailable(
            approval_refs,
            reason_code="approval_hydration_failed",
        )

    hydration_by_ticket_id: dict[str, dict[str, object]] = {}
    for ticket_id in approval_refs:
        row = rows_by_ticket_id.get(ticket_id)
        base_payload = _approval_hydration_base_payload(ticket_id)
        if row is None:
            hydration_by_ticket_id[ticket_id] = {
                **base_payload,
                "status": "unavailable",
                "reason_code": "approval_ticket_not_found",
                "http_status": 404,
            }
            continue

        ticket = approval_ticket_row_to_payload(row)
        ticket_status = _read_text(ticket.get("status"))
        if ticket_status == SOFT_DELETED_DRAFT_APPROVAL_STATUS:
            hydration_by_ticket_id[ticket_id] = {
                **base_payload,
                "status": "unavailable",
                "reason_code": "approval_ticket_not_found",
                "http_status": 404,
            }
            continue
        if ticket_status == "draft" and not matches_auth_actor(
            auth_context,
            ticket.get("applicant_id"),
        ):
            hydration_by_ticket_id[ticket_id] = {
                **base_payload,
                "status": "unavailable",
                "reason_code": "approval_hydration_forbidden",
                "http_status": 403,
            }
            continue

        live_ticket_id = _read_text(ticket.get("ticket_id")) or ticket_id
        hydration_by_ticket_id[ticket_id] = {
            **base_payload,
            "status": "ticket_snapshot",
            "live_ticket": {
                "current_node": _read_text(ticket.get("current_node")),
                "id": live_ticket_id,
                "status": ticket_status,
                "ticket_id": live_ticket_id,
                "ticket_version": _read_int(ticket.get("ticket_version")),
            },
        }
    return hydration_by_ticket_id


def _approval_hydration_base_payload(ticket_id: str | None) -> dict[str, object]:
    hydrated_at = datetime.now(UTC).isoformat()
    return {
        "source": APPROVAL_CARD_HYDRATION_SOURCE,
        "business_ref_type": APPROVAL_CARD_REF_TYPE,
        "business_ref_id": ticket_id,
        "ticket_id": ticket_id,
        "hydrated_at": hydrated_at,
    }


def _approval_hydration_batch_unavailable(
    approval_refs: dict[str, dict[str, object]],
    *,
    reason_code: str,
    http_status: int | None = None,
) -> dict[str, dict[str, object]]:
    payload_by_ticket_id: dict[str, dict[str, object]] = {}
    for ticket_id in approval_refs:
        payload: dict[str, object] = {
            **_approval_hydration_base_payload(ticket_id),
            "status": "unavailable",
            "reason_code": reason_code,
        }
        if http_status is not None:
            payload["http_status"] = http_status
        payload_by_ticket_id[ticket_id] = payload
    return payload_by_ticket_id


def _approval_hydration_http_reason_code(status_code: int) -> str:
    if status_code == 404:
        return "approval_ticket_not_found"
    if status_code == 403:
        return "approval_hydration_forbidden"
    return "approval_hydration_http_error"


def _with_approval_card_reference(run_result: dict[str, object]) -> dict[str, object]:
    """给包含审批提交卡的 run_result 补充稳定业务引用字段。"""

    approval_ref = _resolve_approval_card_reference(run_result)
    if approval_ref is None:
        return run_result

    business_ref_id = _read_text_from_mapping(approval_ref, "business_ref_id")
    if business_ref_id is None:
        return run_result

    # 中文注释：保留旧的 approval_submit_card 快照作为聊天审计/fallback，
    # 但新增 ref 字段告诉读取链路“当前展示态应以 approval_tickets 为准”。
    run_result["business_ref_type"] = APPROVAL_CARD_REF_TYPE
    run_result["business_ref_id"] = business_ref_id
    run_result["approval_card_ref"] = approval_ref
    return run_result


def _resolve_approval_card_reference(
    run_result: Mapping[str, object],
) -> dict[str, object] | None:
    """从新旧 approval card payload 中提取审批单业务引用。"""

    stored_ref = ensure_json_mapping(run_result.get("approval_card_ref")) or ensure_json_mapping(
        run_result.get("approvalCardRef")
    )
    card = _find_archived_approval_submit_card(run_result)
    business_ref_type = _read_text_from_mapping(
        run_result,
        "business_ref_type",
        "businessRefType",
    )
    # AI 编辑注释：历史消息里也会保存 source_file、report 等业务引用。
    # 只有明确标记为 approval_ticket，或结构化审批卡本身带 ticket_id 时，才允许进入审批 hydrate；
    # 否则 source_file UUID 会被误读成审批单 ID，导致历史页出现无意义 404 和阻塞。
    ticket_id_from_business_ref = (
        _read_text_from_mapping(run_result, "business_ref_id")
        if business_ref_type == APPROVAL_CARD_REF_TYPE
        else None
    )
    ticket_id_from_card = _read_text_from_mapping(
        card,
        "approval_ticket_id",
        "approvalTicketId",
        "ticket_id",
        "ticketId",
    )
    ticket_id = (
        _read_text_from_mapping(stored_ref, "business_ref_id", "ref_id", "ticket_id", "ticketId")
        or ticket_id_from_card
        or ticket_id_from_business_ref
    )
    if ticket_id is None:
        return None
    if card is None and not ticket_id.startswith("approval_"):
        return None

    approval_ref: dict[str, object] = dict(stored_ref or {})
    approval_ref["card_type"] = _read_text_from_mapping(
        approval_ref,
        "card_type",
        "cardType",
    ) or APPROVAL_CARD_REF_CARD_TYPE
    approval_ref["business_ref_type"] = APPROVAL_CARD_REF_TYPE
    approval_ref["business_ref_id"] = ticket_id
    approval_ref["ticket_id"] = ticket_id

    ticket_type = _read_text_from_mapping(
        card,
        "ticket_type",
        "ticketType",
    ) or _read_text_from_mapping(approval_ref, "ticket_type", "ticketType")
    if ticket_type is not None:
        approval_ref["ticket_type"] = ticket_type

    ticket_version = _read_int_from_mapping(card, "ticket_version", "ticketVersion")
    if ticket_version is not None:
        approval_ref["ticket_version"] = ticket_version

    snapshot_status = _read_text_from_mapping(card, "status")
    if snapshot_status is not None:
        approval_ref["snapshot_status"] = snapshot_status

    return approval_ref


def _find_archived_approval_submit_card(
    run_result: Mapping[str, object],
) -> dict[str, object] | None:
    direct_card = (
        ensure_json_mapping(run_result.get("approval_submit_card"))
        or ensure_json_mapping(run_result.get("approvalSubmitCard"))
    )
    if direct_card is not None:
        return direct_card

    preview = ensure_json_mapping(run_result.get("preview"))
    preview_card = ensure_json_mapping(preview.get("approval_submit_card")) if preview else None
    if preview_card is not None:
        return preview_card

    reply_kind = _read_text(run_result.get("reply_kind"))
    if reply_kind in APPROVAL_SUBMIT_REPLY_KINDS:
        return dict(run_result)
    return None


def _read_text_from_mapping(
    mapping: Mapping[str, object] | None,
    *keys: str,
) -> str | None:
    if mapping is None:
        return None
    for key in keys:
        value = _read_text(mapping.get(key))
        if value is not None:
            return value
    return None


def _read_text(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _read_int_from_mapping(
    mapping: Mapping[str, object] | None,
    *keys: str,
) -> int | None:
    if mapping is None:
        return None
    for key in keys:
        value = _read_int(mapping.get(key))
        if value is not None:
            return value
    return None


def _read_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


def _restore_archived_message(payload_json: object) -> dict[str, object]:
    payload = ensure_json_mapping(payload_json)
    if payload is not None:
        if "content" in payload:
            # AI 编辑注释：早期性能修复曾把历史附件 source.type 写成 `archived`。
            # 这个值不是 AG-UI 合法枚举；如果直接恢复到 CopilotKit agent，下一次发送消息时
            # RUN_STARTED.input.messages 会携带非法历史消息，客户端会拒绝整条 SSE 流。
            # 因此回放层再次经过 sanitizer，把旧快照在线修正成合法但无二进制载荷的 data source。
            payload["content"] = sanitize_restorable_message_content(payload.get("content"))
        return payload
    return {}


def _next_before_sequence_no(
    *,
    message_rows: Sequence[RowMapping],
    has_more: bool,
) -> int | None:
    """为前端增量回拉生成下一页 cursor。"""

    if not has_more or not message_rows:
        return None

    oldest_sequence_no = message_rows[0].get("sequence_no")
    if isinstance(oldest_sequence_no, int):
        return oldest_sequence_no
    if isinstance(oldest_sequence_no, str):
        return int(oldest_sequence_no)
    return None
