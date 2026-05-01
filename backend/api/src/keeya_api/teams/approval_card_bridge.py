"""Teams 审批草稿卡的异步投递与回刷桥接。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from os import environ
from typing import Any

from keeya_api.application.approval_submit_card_mapper import (
    build_approval_submit_card_from_detail_response,
)
from keeya_api.application.copilot_orchestrator import run_copilot_orchestrator
from keeya_api.auth.repository import find_binding_by_teams_user_id_global
from keeya_api.infra.approval_workflow_store import (
    append_workflow_context_patch_snapshot,
    get_approval_ticket_row,
    get_latest_workflow_context_snapshot,
    list_team_bot_draft_tickets_for_source_file,
)
from keeya_api.infra.database import get_engine
from keeya_api.teams.approval_draft_cards import (
    build_initial_approval_draft_card,
    load_latest_approval_detail_for_card,
)
from keeya_api.teams.auth_context import build_team_bot_auth_context
from keeya_contracts.auth import AuthContext
from keeya_teams_bot.approval_card_i18n import approval_card_copy
from keeya_teams_bot.transport import (
    TeamsBotTransportError,
    send_bot_card_message,
    send_bot_message,
    update_bot_card_message,
)

TEAM_BOT_CARD_DELIVERY_WORKFLOW_KEY = "team_bot_card_delivery"
logger = logging.getLogger(__name__)


async def deliver_attachment_intent_approval_card(
    *,
    auth_context: AuthContext,
    actor_teams_user_id: str,
    applicant_display_name: str | None,
    conversation_id: str,
    service_url: str,
    tenant_id: str | None,
    recipient_id: str | None,
    bot_id: str | None,
    request_payload: Mapping[str, object],
    reply_to_id: str | None,
) -> None:
    """异步生成并投递 Teams 报销审批草稿卡。

    中文注释：
    用户上传凭证后，webhook 需要尽快返回 200 并先给出“已收到”的轻量文案，
    不能把 orchestrator + 发卡整条链路都阻塞在当前 HTTP 请求里。这里把真正的
    草稿生成和卡片投递放到后台异步任务中执行，既符合 Teams webhook 的时延预期，
    也为后续 OCR/checker 的同卡回刷保留统一 metadata 落点。
    """

    try:
        orchestrator_reply = run_copilot_orchestrator(
            auth_context=auth_context,
            request_payload=dict(request_payload),
        )
    except Exception:
        logger.warning(
            "teams_attachment_approval_card_generation_failed",
            extra={
                "company_id": auth_context.company_id,
                "actor_id": auth_context.actor_id,
                "conversation_id": conversation_id,
            },
            exc_info=True,
        )
        await _send_generation_failure_message(
            conversation_id=conversation_id,
            service_url=service_url,
            tenant_id=tenant_id,
            recipient_id=recipient_id,
            bot_id=bot_id,
            locale=request_payload.get("locale"),
        )
        return

    reply_kind = _string_or_none(orchestrator_reply.result.get("reply_kind")) or "unknown"
    if reply_kind == "approval_preparation_card":
        approval_submit_card = _mapping(orchestrator_reply.result.get("approval_submit_card"))
        if approval_submit_card is None:
            return
        adaptive_card = build_initial_approval_draft_card(
            actor_teams_user_id=actor_teams_user_id,
            applicant_display_name=applicant_display_name,
            approval_submit_card=approval_submit_card,
            public_web_base_url=environ.get("KEEYA_PUBLIC_WEB_BASE_URL"),
        )
        activity_id = await send_bot_card_message(
            conversation_id=conversation_id,
            service_url=service_url,
            summary=orchestrator_reply.text,
            card=adaptive_card,
            bot_id=bot_id,
            tenant_id=tenant_id,
            recipient_id=recipient_id,
            reply_to_id=reply_to_id,
        )
        ticket_id = _string_or_none(
            approval_submit_card.get("ticket_id")
            or approval_submit_card.get("approval_ticket_id")
        )
        if activity_id is not None and ticket_id is not None:
            record_ticket_teams_card_delivery(
                company_id=auth_context.company_id,
                ticket_id=ticket_id,
                delivery_payload={
                    "conversation_id": conversation_id,
                    "service_url": service_url,
                    "tenant_id": tenant_id,
                    "recipient_id": recipient_id,
                    "bot_id": bot_id,
                    "activity_id": activity_id,
                    "actor_teams_user_id": actor_teams_user_id,
                    "applicant_display_name": applicant_display_name,
                },
            )
        return

    if reply_kind.startswith("approval_"):
        await send_bot_message(
            conversation_id=conversation_id,
            service_url=service_url,
            text=orchestrator_reply.text,
            bot_id=bot_id,
            tenant_id=tenant_id,
            recipient_id=recipient_id,
            reply_to_id=None,
        )


def record_ticket_teams_card_delivery(
    *,
    company_id: str,
    ticket_id: str,
    delivery_payload: Mapping[str, object],
) -> None:
    """把 Teams 卡片投递定位信息持久化到审批草稿 workflow context。

    中文注释：
    这里保存的是“如何找到那张 Teams 卡”的桥接元数据，不是新的审批业务事实。
    后续无论是 OCR worker 回刷，还是用户点提交后更新原卡，都必须先从 workflow
    context 里读到这份 payload，才能精准 update 同一条 activity。
    """

    normalized_payload = _normalized_delivery_payload(delivery_payload)
    if normalized_payload is None:
        return
    engine = get_engine()
    with engine.begin() as connection:
        append_workflow_context_patch_snapshot(
            connection,
            company_id=company_id,
            ticket_id=ticket_id,
            workflow_context_patch={
                TEAM_BOT_CARD_DELIVERY_WORKFLOW_KEY: normalized_payload,
            },
        )


def load_ticket_teams_card_delivery(
    *,
    company_id: str,
    ticket_id: str,
) -> dict[str, object] | None:
    """读取某张审批草稿最近一次 Teams 卡片投递信息。"""

    engine = get_engine()
    with engine.begin() as connection:
        workflow_context = get_latest_workflow_context_snapshot(
            connection,
            company_id=company_id,
            ticket_id=ticket_id,
        ) or {}
    return _normalized_delivery_payload(workflow_context.get(TEAM_BOT_CARD_DELIVERY_WORKFLOW_KEY))


async def update_existing_ticket_teams_card(
    *,
    company_id: str,
    ticket_id: str,
    summary: str,
    card: Mapping[str, object],
) -> str | None:
    """尝试更新已有 Teams 审批卡；没有 delivery metadata 时返回 None。

    中文注释：
    提交审批后的首选行为是更新原草稿卡，而不是再发送一张结果卡。这里把
    “读取 delivery metadata + 调 transport update” 封装起来，让 webhook
    runtime 可以先尝试 update，失败或缺失时再决定是否 fallback 为新消息。
    """

    delivery_payload = load_ticket_teams_card_delivery(company_id=company_id, ticket_id=ticket_id)
    if delivery_payload is None:
        return None
    try:
        return await update_bot_card_message(
            conversation_id=str(delivery_payload["conversation_id"]),
            service_url=str(delivery_payload["service_url"]),
            activity_id=str(delivery_payload["activity_id"]),
            summary=summary,
            card=card,
            bot_id=_string_or_none(delivery_payload.get("bot_id")),
            tenant_id=_string_or_none(delivery_payload.get("tenant_id")),
            recipient_id=_string_or_none(delivery_payload.get("recipient_id")),
        )
    except TeamsBotTransportError:
        logger.warning(
            "teams_approval_card_update_failed",
            extra={
                "company_id": company_id,
                "ticket_id": ticket_id,
                "activity_id": _string_or_none(delivery_payload.get("activity_id")),
            },
            exc_info=True,
        )
        return None


def refresh_team_bot_approval_cards_for_source_file(
    *,
    company_id: str,
    source_file_id: str,
) -> None:
    """根据 OCR 完成事件刷新同凭证关联的 Teams 审批卡。

    中文注释：
    OCR worker 结束时只有 company_id 与 source_file_id。这里先反查引用了该凭证的
    Teams 卡，再按每张卡里保存的 activity metadata 回刷原卡，从而实现
    “后台 OCR 状态变化 -> Teams 对话框里的同一张卡实时更新”。
    """

    engine = get_engine()
    with engine.begin() as connection:
        ticket_rows = list_team_bot_draft_tickets_for_source_file(
            connection,
            company_id=company_id,
            source_file_id=source_file_id,
        )
    if not ticket_rows:
        logger.info(
            "teams_approval_card_refresh_skipped_no_ticket %s",
            {
                "company_id": company_id,
                "source_file_id": source_file_id,
            },
        )
        return
    asyncio.run(
        _refresh_team_bot_approval_cards_async(
            company_id=company_id,
            ticket_rows=ticket_rows,
        )
    )


def refresh_team_bot_approval_card_for_ticket(
    *,
    company_id: str,
    ticket_id: str,
) -> None:
    """根据审批状态变化刷新单张 Teams 审批卡。

    中文注释：
    OCR 完成按 `source_file_id` 反查卡片，而审批通过/驳回/补件等正式状态变化在
    application 层只拿得到 `ticket_id`。这里补一条 ticket 级桥接，让审批流程
    和 OCR 流程都能汇聚到“重建最新卡片并更新原 activity”这条统一路径，避免
    正式审批状态只能发邮件、却不同步 Teams 原卡。
    """

    engine = get_engine()
    with engine.begin() as connection:
        ticket_row = get_approval_ticket_row(
            connection,
            company_id=company_id,
            ticket_id=ticket_id,
        )
    if ticket_row is None:
        logger.info(
            "teams_approval_card_refresh_skipped_ticket_missing %s",
            {
                "company_id": company_id,
                "ticket_id": ticket_id,
            },
        )
        return
    asyncio.run(
        _refresh_team_bot_approval_cards_async(
            company_id=company_id,
            ticket_rows=[ticket_row],
        )
    )


async def _refresh_team_bot_approval_cards_async(
    *,
    company_id: str,
    ticket_rows: list[Mapping[str, Any]],
) -> None:
    for ticket_row in ticket_rows:
        ticket_id = _string_or_none(ticket_row.get("id"))
        if ticket_id is None:
            continue
        delivery_payload = load_ticket_teams_card_delivery(
            company_id=company_id,
            ticket_id=ticket_id,
        )
        if delivery_payload is None:
            continue
        actor_teams_user_id = _string_or_none(delivery_payload.get("actor_teams_user_id"))
        if actor_teams_user_id is None:
            continue
        binding = find_binding_by_teams_user_id_global(teams_user_id=actor_teams_user_id)
        if binding is None:
            logger.info(
                "teams_approval_card_refresh_binding_missing %s",
                {
                    "company_id": company_id,
                    "ticket_id": ticket_id,
                    "actor_teams_user_id": actor_teams_user_id,
                },
            )
            continue
        auth_context = build_team_bot_auth_context(binding)
        detail = load_latest_approval_detail_for_card(
            auth_context=auth_context,
            ticket_id=ticket_id,
        )
        approval_submit_card = build_approval_submit_card_from_detail_response(detail)
        adaptive_card = build_initial_approval_draft_card(
            actor_teams_user_id=actor_teams_user_id,
            applicant_display_name=(
                _string_or_none(delivery_payload.get("applicant_display_name"))
                or _string_or_none(binding.get("teams_user_name"))
            ),
            approval_submit_card=approval_submit_card,
            public_web_base_url=environ.get("KEEYA_PUBLIC_WEB_BASE_URL"),
        )
        refreshed_activity_id = await update_existing_ticket_teams_card(
            company_id=company_id,
            ticket_id=ticket_id,
            summary=_refresh_summary(approval_submit_card),
            card=adaptive_card,
        )
        if refreshed_activity_id is not None:
            logger.info(
                "teams_approval_card_refreshed %s",
                {
                    "company_id": company_id,
                    "ticket_id": ticket_id,
                    "source_file_id": _string_or_none(ticket_row.get("source_doc_id")),
                    "activity_id": refreshed_activity_id,
                },
            )
        else:
            logger.warning(
                "teams_approval_card_refresh_not_applied %s",
                {
                    "company_id": company_id,
                    "ticket_id": ticket_id,
                    "source_file_id": _string_or_none(ticket_row.get("source_doc_id")),
                    "activity_id": _string_or_none(delivery_payload.get("activity_id")),
                },
            )
            # 中文注释：
            # 某些 Teams host / Bot Connector 组合下，update activity 可能没有生效。
            # 对 OCR 这种后台状态变化来说，“完全没有任何可见变化”比“新增一张最新卡”
            # 更差，因此这里在 update 失败时退化成重新发送一张最新卡，并把新的
            # activity id 写回 workflow context，保证后续刷新继续追最新那一张卡。
            fallback_activity_id = await send_bot_card_message(
                conversation_id=str(delivery_payload["conversation_id"]),
                service_url=str(delivery_payload["service_url"]),
                summary=_refresh_summary(approval_submit_card),
                card=adaptive_card,
                bot_id=_string_or_none(delivery_payload.get("bot_id")),
                tenant_id=_string_or_none(delivery_payload.get("tenant_id")),
                recipient_id=_string_or_none(delivery_payload.get("recipient_id")),
                reply_to_id=None,
            )
            if fallback_activity_id is not None:
                record_ticket_teams_card_delivery(
                    company_id=company_id,
                    ticket_id=ticket_id,
                    delivery_payload={
                        **delivery_payload,
                        "activity_id": fallback_activity_id,
                    },
                )


async def _send_generation_failure_message(
    *,
    conversation_id: str,
    service_url: str,
    tenant_id: str | None,
    recipient_id: str | None,
    bot_id: str | None,
    locale: object = None,
) -> None:
    copy = approval_card_copy(locale)
    await send_bot_message(
        conversation_id=conversation_id,
        service_url=service_url,
        text=copy["generation_failure"],
        bot_id=bot_id,
        tenant_id=tenant_id,
        recipient_id=recipient_id,
        reply_to_id=None,
    )


def _refresh_summary(approval_submit_card: Mapping[str, object]) -> str:
    copy = approval_card_copy(approval_submit_card.get("locale"))
    status = _string_or_none(approval_submit_card.get("status")) or "draft"
    if status == "draft":
        return copy["summary_draft_updated"]
    if status in {"pending_department_head", "pending_finance", "pending_owner"}:
        return copy["summary_submitted_in_review"]
    if status == "pending_supplemental":
        return copy["summary_submitted_supplemental"]
    if status == "approved":
        return copy["summary_submitted_approved"]
    if status == "rejected":
        return copy["summary_rejected_short"]
    if status == "closed":
        return copy["summary_closed"]
    return copy["summary_status_updated"]


def _normalized_delivery_payload(value: object) -> dict[str, object] | None:
    mapping_value = _mapping(value)
    if mapping_value is None:
        return None
    conversation_id = _string_or_none(mapping_value.get("conversation_id"))
    service_url = _string_or_none(mapping_value.get("service_url"))
    activity_id = _string_or_none(mapping_value.get("activity_id"))
    actor_teams_user_id = _string_or_none(mapping_value.get("actor_teams_user_id"))
    if (
        conversation_id is None
        or service_url is None
        or activity_id is None
        or actor_teams_user_id is None
    ):
        return None
    return {
        "conversation_id": conversation_id,
        "service_url": service_url,
        "activity_id": activity_id,
        "actor_teams_user_id": actor_teams_user_id,
        "tenant_id": _string_or_none(mapping_value.get("tenant_id")),
        "recipient_id": _string_or_none(mapping_value.get("recipient_id")),
        "bot_id": _string_or_none(mapping_value.get("bot_id")),
        "applicant_display_name": _string_or_none(mapping_value.get("applicant_display_name")),
    }


def _mapping(value: object) -> dict[str, object] | None:
    if isinstance(value, Mapping):
        return {str(key): item for key, item in value.items()}
    return None


def _string_or_none(value: object) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None
