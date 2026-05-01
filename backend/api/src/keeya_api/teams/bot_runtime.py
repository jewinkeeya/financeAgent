"""Teams Bot webhook 业务编排。

该模块把 Teams 活动规范化、现有绑定回写和出站回复串成一条最小可运行链路。
数据库读写仍复用 `auth.repository` 的稳定原语；Bot Connector 出站投递则下沉到
`backend/teams-bot` 适配层，避免 API router 自己拼 JSON 或管理 token。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from os import environ
from time import monotonic
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy.engine import RowMapping

from keeya_api.application import source_file_dispatch
from keeya_api.application.approval_intake_routing import detect_approval_intake_route
from keeya_api.application.chat_history import archive_teams_bot_exchange
from keeya_api.application.copilot_chat import stream_copilot_chat_reply
from keeya_api.application.source_file import (
    TEAM_BOT_UPLOAD_LIMIT_BYTES,
    SourceFileApplicationError,
    SourceFileResponse,
    accept_source_file_upload,
)
from keeya_api.application.source_file_dispatch_models import DispatchResult
from keeya_api.auth.repository import (
    find_binding_by_teams_user_id_global,
    find_binding_by_tid_oid_global,
    upsert_teams_binding,
)
from keeya_api.infra.approval_workflow_store import append_workflow_context_patch_snapshot
from keeya_api.infra.database import get_engine
from keeya_api.settings.repository import load_company_settings
from keeya_api.teams.approval_card_bridge import (
    deliver_attachment_intent_approval_card,
    record_ticket_teams_card_delivery,
    update_existing_ticket_teams_card,
)
from keeya_api.teams.approval_draft_cards import (
    build_failed_approval_draft_card,
    execute_approval_draft_card_submission,
)
from keeya_api.teams.auth_context import build_team_bot_auth_context
from keeya_contracts.auth import AuthContext
from keeya_domain import Channel
from keeya_teams_bot.approval_card_i18n import approval_card_copy, resolve_approval_card_locale
from keeya_teams_bot.approval_draft_card_payload import (
    ApprovalDraftCardSubmission,
    parse_approval_draft_card_submission,
)
from keeya_teams_bot.runtime import (
    TeamsBotAttachment,
    TeamsBotTurn,
    build_public_web_url,
    build_tasks_first_reply,
    build_turn_conversation_reference,
    parse_teams_bot_turn,
)
from keeya_teams_bot.transport import (
    TeamsBotAttachmentDownloadError,
    TeamsBotTransportError,
    continue_bot_message_stream,
    download_teams_attachment,
    finish_bot_message_stream,
    send_bot_card_message,
    send_bot_message,
    start_bot_message_stream,
    update_bot_card_message,
)

TEAMS_BINDING_VARCHAR_128_LIMIT = 128
TEAMS_BINDING_USER_NAME_LIMIT = 255
TEAMS_STREAM_INFORMATIVE_TEXT = "Keeya is thinking..."
TEAMS_STREAM_UPDATE_INTERVAL_SECONDS = 1.5
TEAMS_ACTIVITY_DEDUPE_TTL_SECONDS = 600.0
TEAMS_ACTIVITY_CONTENT_DEDUPE_TTL_SECONDS = 10.0
_TEAM_BOT_BANK_STATEMENT_SUFFIXES = (".csv", ".ofx", ".xls", ".xlsx")
_TEAM_BOT_BANK_STATEMENT_MIME_TYPES = frozenset(
    {
        "application/csv",
        "application/ofx",
        "application/x-ofx",
        "application/vnd.ms-excel",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "text/csv",
        "text/ofx",
    }
)

_activity_dedupe_lock = asyncio.Lock()
_activity_dedupe_cache: dict[str, tuple[float, float]] = {}
logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _TeamsBotReplyResult:
    text: str
    bot_message_id: str | None


@dataclass(frozen=True, slots=True)
class _AttachmentIntakeResult:
    attachment_name: str
    source_file_id: str | None
    job_id: str | None
    task_state: str | None
    status: str
    job_type: str | None = None
    reason_code: str | None = None


async def handle_teams_bot_activity(activity_payload: Mapping[str, Any]) -> bool:
    """处理一条 Teams Bot 活动。

    返回值只表示“这条活动是否属于当前 runtime 会消费的最小类型”，不表示
    业务动作已闭环；真正用户可见效果仍以 Connector 回复是否成功为准。
    """

    turn = parse_teams_bot_turn(activity_payload)
    if turn is None:
        return False

    if _is_bot_originated_turn(turn):
        logger.info("teams_bot_self_activity_skipped %s", _build_turn_log_payload(turn))
        return True

    claimed, activity_dedupe_keys, duplicate_key_kind = await _claim_activity_once(turn)
    if not claimed:
        logger.info(
            "teams_bot_duplicate_activity_skipped %s",
            {
                **_build_turn_log_payload(turn),
                "dedupe_key_kind": duplicate_key_kind,
            },
        )
        return True

    try:
        existing_binding = _find_existing_binding(turn)
        if existing_binding is not None:
            _refresh_binding_conversation(turn, existing_binding)

        if turn.activity_type != "message":
            return True

        if existing_binding is not None and turn.submitted_value is not None:
            reply_result = await _handle_bound_card_submission(turn, existing_binding)
        elif existing_binding is not None and turn.attachments:
            reply_result = await _handle_bound_attachment_uploads(turn, existing_binding)
        elif existing_binding is not None and turn.attachment_count > 0:
            reply_result = await _send_bound_attachment_unsupported_reply(turn)
        elif existing_binding is not None:
            reply_result = await _send_bound_chat_reply(turn, existing_binding)
        else:
            reply_text = build_tasks_first_reply(
                public_web_base_url=environ.get("KEEYA_PUBLIC_WEB_BASE_URL"),
                has_active_binding=False,
            )
            await send_bot_message(
                conversation_id=turn.conversation_id,
                service_url=turn.service_url,
                text=reply_text,
                bot_id=turn.bot_id,
                tenant_id=turn.teams_tenant_id,
                recipient_id=turn.teams_user_id,
                reply_to_id=turn.activity_id,
            )
            reply_result = _TeamsBotReplyResult(text=reply_text, bot_message_id=None)

        if existing_binding is not None:
            # 中文注释：Teams Bot 只有在绑定关系已确定时才归档到统一聊天历史，
            # 避免把“未识别到公司/用户归属”的临时活动写成正式用户聊天真相源。
            archive_teams_bot_exchange(
                company_id=str(existing_binding["company_id"]),
                user_id=str(existing_binding["user_id"]),
                conversation_id=turn.conversation_id,
                inbound_text=turn.text or "",
                outbound_text=reply_result.text,
                inbound_source_message_id=turn.activity_id,
                outbound_source_message_id=reply_result.bot_message_id,
            )
        return True
    except Exception:
        if activity_dedupe_keys:
            await _release_activity_claim(activity_dedupe_keys)
        raise


def _find_existing_binding(turn: TeamsBotTurn) -> RowMapping | None:
    # 中文注释：优先使用 Teams tenant/object 这组稳定身份键回查，拿不到时才退回
    # `teams_user_id`。这样能最大限度复用现有绑定真相，而不是在 webhook 收到消息时
    # 擅自创建新的 company/user 归属。
    if turn.teams_tenant_id is not None and turn.teams_object_id is not None:
        binding = find_binding_by_tid_oid_global(
            teams_tenant_id=turn.teams_tenant_id,
            teams_object_id=turn.teams_object_id,
        )
        if binding is not None:
            return binding

    return find_binding_by_teams_user_id_global(teams_user_id=turn.teams_user_id)


async def _claim_activity_once(turn: TeamsBotTurn) -> tuple[bool, tuple[str, ...], str | None]:
    dedupe_key_specs = _activity_dedupe_key_specs(turn)
    if not dedupe_key_specs:
        return True, (), None

    now = monotonic()
    async with _activity_dedupe_lock:
        _prune_activity_dedupe_cache(now)
        for dedupe_key, _ttl_seconds in dedupe_key_specs:
            if dedupe_key in _activity_dedupe_cache:
                return False, (), _dedupe_key_kind(dedupe_key)
        # 中文注释：Bot Framework 在 webhook 响应慢或网络抖动时会重投同一
        # activity。这里在进入模型/发送链路前先 claim，确保同一进程内的并发
        # retry 不会重复生成回复；额外的内容指纹只保留很短窗口，用来覆盖 Teams
        # 生成新 activity id 但实际仍是同一条用户文本的回推。
        claimed_keys: list[str] = []
        for dedupe_key, ttl_seconds in dedupe_key_specs:
            _activity_dedupe_cache[dedupe_key] = (now, ttl_seconds)
            claimed_keys.append(dedupe_key)
        return True, tuple(claimed_keys), None


async def _release_activity_claim(dedupe_keys: tuple[str, ...]) -> None:
    async with _activity_dedupe_lock:
        for dedupe_key in dedupe_keys:
            _activity_dedupe_cache.pop(dedupe_key, None)


def _prune_activity_dedupe_cache(now: float) -> None:
    expired_keys = [
        key
        for key, (claimed_at, ttl_seconds) in _activity_dedupe_cache.items()
        if now - claimed_at > ttl_seconds
    ]
    for key in expired_keys:
        _activity_dedupe_cache.pop(key, None)


def _activity_dedupe_key_specs(turn: TeamsBotTurn) -> tuple[tuple[str, float], ...]:
    specs: list[tuple[str, float]] = []
    activity_key = _activity_dedupe_key(turn)
    if activity_key is not None:
        specs.append((activity_key, TEAMS_ACTIVITY_DEDUPE_TTL_SECONDS))
    content_key = _activity_content_dedupe_key(turn)
    if content_key is not None:
        specs.append((content_key, TEAMS_ACTIVITY_CONTENT_DEDUPE_TTL_SECONDS))
    return tuple(specs)


def _activity_dedupe_key(turn: TeamsBotTurn) -> str | None:
    activity_id = _string_or_none(turn.activity_id)
    if activity_id is None:
        return None
    tenant_id = _string_or_none(turn.teams_tenant_id) or "unknown-tenant"
    return f"id:{tenant_id}:{turn.conversation_id}:{turn.activity_type}:{activity_id}"


def _activity_content_dedupe_key(turn: TeamsBotTurn) -> str | None:
    if turn.activity_type != "message":
        return None
    normalized_text = _normalize_dedupe_text(turn.text)
    attachment_digest_text = _normalize_dedupe_attachments(turn.attachments)
    if normalized_text is None and attachment_digest_text is None:
        return None
    tenant_id = _string_or_none(turn.teams_tenant_id) or "unknown-tenant"
    sender_id = _string_or_none(turn.teams_object_id) or _string_or_none(turn.teams_user_id)
    sender_key = sender_id or "unknown-sender"
    dedupe_basis = f"text={normalized_text or ''}\nattachments={attachment_digest_text or ''}"
    text_digest = hashlib.sha256(dedupe_basis.encode("utf-8")).hexdigest()
    return f"content:{tenant_id}:{turn.conversation_id}:{sender_key}:{text_digest}"


def _normalize_dedupe_text(value: object) -> str | None:
    text = _string_or_none(value)
    if text is None:
        return None
    normalized = " ".join(text.split()).casefold()
    return normalized or None


def _normalize_dedupe_attachments(
    attachments: tuple[TeamsBotAttachment, ...],
) -> str | None:
    if not attachments:
        return None
    parts = sorted(
        f"{attachment.name}:{attachment.download_url}:{attachment.declared_mime_type}"
        for attachment in attachments
    )
    return "|".join(parts)


def _dedupe_key_kind(dedupe_key: str) -> str:
    return dedupe_key.split(":", 1)[0] if ":" in dedupe_key else "unknown"


def _is_bot_originated_turn(turn: TeamsBotTurn) -> bool:
    sender_id = _normalize_bot_account_id(turn.teams_user_id)
    if sender_id is None:
        return False
    configured_bot_id = _normalize_bot_account_id(environ.get("KEEYA_TEAMS_BOT_ID"))
    recipient_bot_id = _normalize_bot_account_id(turn.bot_id)
    bot_account_ids = {
        bot_id for bot_id in (configured_bot_id, recipient_bot_id) if bot_id is not None
    }
    # 中文注释：某些 Connector/Teams 客户端会把 bot 自己发出的 activity 再推回
    # webhook。此类 activity 的 `from.id` 会等于 bot app id 或 `28:<app id>`，
    # 必须直接吞掉，避免 bot 回复自己的回复形成双发或回音。
    return sender_id in bot_account_ids


def _normalize_bot_account_id(value: object) -> str | None:
    text = _string_or_none(value)
    if text is None:
        return None
    normalized = text.casefold()
    if normalized.startswith("28:"):
        normalized = normalized[3:]
    return normalized or None


def _build_turn_log_payload(turn: TeamsBotTurn) -> dict[str, str | None]:
    return {
        "activity_id": turn.activity_id,
        "activity_type": turn.activity_type,
        "conversation_id": turn.conversation_id,
        "sender_id": turn.teams_user_id,
        "bot_id": turn.bot_id,
        "tenant_id": turn.teams_tenant_id,
    }


async def _handle_bound_attachment_uploads(
    turn: TeamsBotTurn,
    existing_binding: RowMapping,
) -> _TeamsBotReplyResult:
    auth_context = build_team_bot_auth_context(existing_binding)
    results: list[_AttachmentIntakeResult] = []
    for attachment in turn.attachments:
        results.append(
            await _save_and_dispatch_team_attachment(
                turn=turn,
                auth_context=auth_context,
                attachment=attachment,
            )
        )

    approval_reply = await _maybe_send_bound_attachment_approval_reply(
        turn=turn,
        existing_binding=existing_binding,
        auth_context=auth_context,
        results=results,
    )
    if approval_reply is not None:
        return approval_reply

    # 中文注释：Teams 文件上传受理只是在告知“已保存/已派单/需重试”，
    # 不要求用户在 Teams 内完成确认或审批动作，因此保持普通文本气泡。
    # 真正的报销确认、审批、handoff 等操作型回复才交给 Adaptive Card。
    reply_text = _build_attachment_upload_reply(results)
    bot_message_id = await send_bot_message(
        conversation_id=turn.conversation_id,
        service_url=turn.service_url,
        text=reply_text,
        bot_id=turn.bot_id,
        tenant_id=turn.teams_tenant_id,
        recipient_id=turn.teams_user_id,
        reply_to_id=turn.activity_id,
    )
    return _TeamsBotReplyResult(text=reply_text, bot_message_id=bot_message_id)


async def _send_bound_attachment_unsupported_reply(turn: TeamsBotTurn) -> _TeamsBotReplyResult:
    # 中文注释：不支持格式同样属于上传提示，不是业务操作入口；这里故意不
    # 发送卡片，避免 Teams 聊天里所有系统提示都被渲染成卡片。
    reply_text = (
        "I can only process PDF, JPG, PNG, or HEIC files from Teams. "
        "Please upload one of those formats under 10 MB."
    )
    bot_message_id = await send_bot_message(
        conversation_id=turn.conversation_id,
        service_url=turn.service_url,
        text=reply_text,
        bot_id=turn.bot_id,
        tenant_id=turn.teams_tenant_id,
        recipient_id=turn.teams_user_id,
        reply_to_id=turn.activity_id,
    )
    return _TeamsBotReplyResult(text=reply_text, bot_message_id=bot_message_id)


async def _handle_bound_card_submission(
    turn: TeamsBotTurn,
    existing_binding: RowMapping,
) -> _TeamsBotReplyResult:
    """处理 Teams Adaptive Card 的轻交互提交，并回刷同一审批卡。

    中文注释：
    这里的目标不是在 Teams 里重造一套审批业务，而是把草稿页允许申请人编辑的
    两个字段（金额、用途）通过受控 payload 回送到既有 application service。
    Runtime 只负责鉴别“这是不是我们的审批草稿卡动作”、校验当前 Teams 用户是否
    仍然是卡片拥有者，然后把结果重新渲染成最新卡片；真正的版本冲突、OCR 未就绪、
    缺失字段等判定依然由后端 canonical 审批服务负责。
    """

    submitted_value = turn.submitted_value or {}
    submission = parse_approval_draft_card_submission(submitted_value)
    if submission is None:
        return await _send_bound_chat_reply(turn, existing_binding)
    resolved_locale = _resolved_teams_locale(
        company_id=str(existing_binding["company_id"]),
        turn_locale=turn.locale,
    )
    if submission.actor_id != turn.teams_user_id:
        reply_text = approval_card_copy(resolved_locale)["error_owner_mismatch"]
        bot_message_id = await send_bot_message(
            conversation_id=turn.conversation_id,
            service_url=turn.service_url,
            text=reply_text,
            bot_id=turn.bot_id,
            tenant_id=turn.teams_tenant_id,
            recipient_id=turn.teams_user_id,
            reply_to_id=turn.activity_id,
        )
        return _TeamsBotReplyResult(text=reply_text, bot_message_id=bot_message_id)

    auth_context = build_team_bot_auth_context(existing_binding)
    applicant_display_name = (
        _string_or_none(existing_binding["teams_user_name"]) or turn.teams_user_name
    )
    _backfill_ticket_locale_from_turn(
        company_id=auth_context.company_id,
        ticket_id=submission.ticket_id,
        turn_locale=resolved_locale,
    )
    try:
        summary, adaptive_card = execute_approval_draft_card_submission(
            auth_context=auth_context,
            actor_teams_user_id=turn.teams_user_id,
            applicant_display_name=applicant_display_name,
            submission=submission,
            public_web_base_url=environ.get("KEEYA_PUBLIC_WEB_BASE_URL"),
        )
    except HTTPException as exc:
        refreshed = build_failed_approval_draft_card(
            auth_context=auth_context,
            actor_teams_user_id=turn.teams_user_id,
            applicant_display_name=applicant_display_name,
            ticket_id=submission.ticket_id,
            public_web_base_url=environ.get("KEEYA_PUBLIC_WEB_BASE_URL"),
            error=exc,
        )
        if refreshed is None:
            reply_text = _teams_card_submission_error_text(exc)
            bot_message_id = await send_bot_message(
                conversation_id=turn.conversation_id,
                service_url=turn.service_url,
                text=reply_text,
                bot_id=turn.bot_id,
                tenant_id=turn.teams_tenant_id,
                recipient_id=turn.teams_user_id,
                reply_to_id=turn.activity_id,
            )
            return _TeamsBotReplyResult(text=reply_text, bot_message_id=bot_message_id)
        summary, adaptive_card = refreshed

    bot_message_id = await update_existing_ticket_teams_card(
        company_id=auth_context.company_id,
        ticket_id=submission.ticket_id,
        summary=summary,
        card=adaptive_card,
    )
    if bot_message_id is None:
        bot_message_id = await _update_card_via_turn_reply_to_id(
            turn=turn,
            auth_context=auth_context,
            submission=submission,
            applicant_display_name=applicant_display_name,
            summary=summary,
            adaptive_card=adaptive_card,
        )
    if bot_message_id is None:
        bot_message_id = await send_bot_card_message(
            conversation_id=turn.conversation_id,
            service_url=turn.service_url,
            summary=summary,
            card=adaptive_card,
            bot_id=turn.bot_id,
            tenant_id=turn.teams_tenant_id,
            recipient_id=turn.teams_user_id,
            reply_to_id=turn.activity_id,
        )
        if bot_message_id is not None:
            # 中文注释：当旧卡定位信息缺失或 update 失败时，当前回复会退化成一张新卡。
            # 这里立即把新的 activity metadata 回写进 workflow context，保证后续 OCR
            # 回刷和再次提交时能继续命中“最新那张”卡，而不是一直 fallback 成新消息。
            record_ticket_teams_card_delivery(
                company_id=auth_context.company_id,
                ticket_id=submission.ticket_id,
                delivery_payload={
                    "conversation_id": turn.conversation_id,
                    "service_url": turn.service_url,
                    "tenant_id": turn.teams_tenant_id,
                    "recipient_id": turn.teams_user_id,
                    "bot_id": turn.bot_id,
                    "activity_id": bot_message_id,
                    "actor_teams_user_id": turn.teams_user_id,
                    "applicant_display_name": applicant_display_name,
                },
            )
    return _TeamsBotReplyResult(text=summary, bot_message_id=bot_message_id)


async def _update_card_via_turn_reply_to_id(
    *,
    turn: TeamsBotTurn,
    auth_context: AuthContext,
    submission: ApprovalDraftCardSubmission,
    applicant_display_name: str | None,
    summary: str,
    adaptive_card: Mapping[str, object],
) -> str | None:
    """当 workflow metadata 缺失时，用本次提交回调的 replyToId 直接更新原卡。

    中文注释：
    Microsoft Teams 官方建议在按钮提交后，优先使用 incoming activity 的
    `replyToId` 来定位被点击的原卡。初始发卡响应如果没拿到 activity id，
    或 workflow context 里的 delivery metadata 因历史原因缺失，submit
    仍然应该能命中“刚刚点下去的那张卡”，而不是退化成聊天里再发一张新卡。
    """

    target_activity_id = turn.reply_to_id
    if target_activity_id is None:
        return None
    try:
        bot_message_id = await update_bot_card_message(
            conversation_id=turn.conversation_id,
            service_url=turn.service_url,
            activity_id=target_activity_id,
            summary=summary,
            card=adaptive_card,
            bot_id=turn.bot_id,
            tenant_id=turn.teams_tenant_id,
            recipient_id=turn.teams_user_id,
        )
    except TeamsBotTransportError:
        logger.warning(
            "teams_approval_card_update_via_reply_to_id_failed",
            extra={
                **_build_turn_log_payload(turn),
                "ticket_id": submission.ticket_id,
                "target_activity_id": target_activity_id,
            },
            exc_info=True,
        )
        return None
    if bot_message_id is not None:
        record_ticket_teams_card_delivery(
            company_id=auth_context.company_id,
            ticket_id=submission.ticket_id,
            delivery_payload={
                "conversation_id": turn.conversation_id,
                "service_url": turn.service_url,
                "tenant_id": turn.teams_tenant_id,
                "recipient_id": turn.teams_user_id,
                "bot_id": turn.bot_id,
                "activity_id": bot_message_id,
                "actor_teams_user_id": turn.teams_user_id,
                "applicant_display_name": applicant_display_name,
            },
        )
    return bot_message_id


def _backfill_ticket_locale_from_turn(
    *,
    company_id: str,
    ticket_id: str,
    turn_locale: str | None,
) -> None:
    """把当前 Teams turn 的 locale 追加回审批 workflow context。"""

    if turn_locale is None:
        return
    normalized_locale = resolve_approval_card_locale(turn_locale)
    # 中文注释：
    # 旧审批卡在 i18n 修复上线前往往已经把默认中文写入 workflow_context。仅修复
    # “新建草稿时透传 locale” 还不足以让这些旧卡切换语言。这里在用户点击
    # refresh/submit 时把当前 turn 的 canonical locale 回写到 workflow snapshot，
    # 让这次回卡以及后续 OCR 自动回刷都能继续沿用用户当前语言，而不需要重建审批单。
    engine = get_engine()
    with engine.begin() as connection:
        append_workflow_context_patch_snapshot(
            connection,
            company_id=company_id,
            ticket_id=ticket_id,
            workflow_context_patch={"locale": normalized_locale},
        )


def _resolved_teams_locale(*, company_id: str, turn_locale: str | None) -> str | None:
    """优先使用当前 Teams turn locale，缺失时回退公司默认语言。"""

    if turn_locale is not None:
        return resolve_approval_card_locale(turn_locale)
    engine = get_engine()
    with engine.begin() as connection:
        settings_row = load_company_settings(connection=connection, company_id=company_id)
    default_locale = _string_or_none(
        settings_row["default_locale"] if settings_row is not None else None
    )
    if default_locale is None:
        return None
    return resolve_approval_card_locale(default_locale)


async def _save_and_dispatch_team_attachment(
    *,
    turn: TeamsBotTurn,
    auth_context: AuthContext,
    attachment: TeamsBotAttachment,
) -> _AttachmentIntakeResult:
    try:
        downloaded = await download_teams_attachment(
            download_url=attachment.download_url,
            tenant_id=turn.teams_tenant_id,
            max_bytes=TEAM_BOT_UPLOAD_LIMIT_BYTES,
        )
        source_file = await _accept_team_attachment_source_file(
            auth_context=auth_context,
            attachment=attachment,
            content=downloaded.content,
            downloaded_content_type=downloaded.content_type,
        )
    except TeamsBotAttachmentDownloadError as exc:
        logger.info(
            "teams_bot_attachment_download_rejected %s",
            {
                **_build_turn_log_payload(turn),
                "attachment_name": attachment.name,
                "reason": str(exc),
            },
        )
        return _AttachmentIntakeResult(
            attachment_name=attachment.name,
            source_file_id=None,
            job_id=None,
            job_type=None,
            task_state=None,
            status="failed",
            reason_code="attachment_download_failed",
        )
    except SourceFileApplicationError as exc:
        logger.info(
            "teams_bot_attachment_source_file_rejected %s",
            {
                **_build_turn_log_payload(turn),
                "attachment_name": attachment.name,
                "reason_code": exc.reason_code,
            },
        )
        return _AttachmentIntakeResult(
            attachment_name=attachment.name,
            source_file_id=None,
            job_id=None,
            job_type=None,
            task_state=None,
            status="failed",
            reason_code=exc.reason_code,
        )
    except Exception:
        logger.warning(
            "teams_bot_attachment_intake_failed",
            extra={
                **_build_turn_log_payload(turn),
                "attachment_name": attachment.name,
            },
            exc_info=True,
        )
        return _AttachmentIntakeResult(
            attachment_name=attachment.name,
            source_file_id=None,
            job_id=None,
            job_type=None,
            task_state=None,
            status="failed",
            reason_code="attachment_intake_failed",
        )

    try:
        dispatch_result = _dispatch_team_attachment_source_file(
            auth_context=auth_context,
            source_file=source_file,
        )
    except Exception:
        logger.warning(
            "teams_bot_attachment_dispatch_failed",
            extra={
                **_build_turn_log_payload(turn),
                "attachment_name": attachment.name,
                "source_file_id": source_file.source_file_id,
            },
            exc_info=True,
        )
        return _AttachmentIntakeResult(
            attachment_name=attachment.name,
            source_file_id=source_file.source_file_id,
            job_id=None,
            job_type=None,
            task_state=None,
            status="stored",
            reason_code="attachment_dispatch_failed",
        )

    if dispatch_result.skipped_reason_code is not None:
        # 中文注释：dispatch 返回 skipped 表示文件已经留存，但没有创建 OCR/银行流水 job。
        # Teams 入口不能把这种状态再包装成 accepted，否则 employee / department_head
        # 上传 CSV/OFX/Excel 时会被错误告知“已开始 OCR”，也会掩盖银行流水权限收口结果。
        return _AttachmentIntakeResult(
            attachment_name=attachment.name,
            source_file_id=source_file.source_file_id,
            job_id=None,
            job_type=None,
            task_state=None,
            status="stored",
            reason_code=dispatch_result.skipped_reason_code,
        )

    return _AttachmentIntakeResult(
        attachment_name=attachment.name,
        source_file_id=source_file.source_file_id,
        job_id=dispatch_result.job_id,
        job_type=dispatch_result.job_type,
        task_state=dispatch_result.task_state,
        status="accepted",
    )


async def _maybe_send_bound_attachment_approval_reply(
    *,
    turn: TeamsBotTurn,
    existing_binding: RowMapping,
    auth_context: AuthContext,
    results: list[_AttachmentIntakeResult],
) -> _TeamsBotReplyResult | None:
    """当附件消息明确表达审批准备意图时，复用 Web 审批草稿链路。

    中文注释：
    Teams 入口不能因为“有附件”就永远短路成 OCR 受理文本，否则用户说“根据这个
    凭证进行报销”时会丢掉 Web 早已具备的审批草稿体验。这里先沿用现有
    source_file + auto-dispatch 真相，再把同一批 source_file_id 回送到
    orchestrator，让审批意图识别与草稿组装继续走统一后端逻辑。
    """

    if detect_approval_intake_route(turn.text or "", has_source_file=True) is None:
        return None

    accepted_bindings = _accepted_attachment_bindings(turn=turn, results=results)
    if not accepted_bindings:
        return None

    resolved_locale = _resolved_teams_locale(
        company_id=auth_context.company_id,
        turn_locale=turn.locale,
    )
    request_payload = _build_attachment_intent_request_payload(
        turn=turn,
        accepted_bindings=accepted_bindings,
        locale=resolved_locale,
    )
    reply_text = approval_card_copy(resolved_locale)["reply_received"]
    bot_message_id = await send_bot_message(
        conversation_id=turn.conversation_id,
        service_url=turn.service_url,
        text=reply_text,
        bot_id=turn.bot_id,
        tenant_id=turn.teams_tenant_id,
        recipient_id=turn.teams_user_id,
        reply_to_id=turn.activity_id,
    )
    # 中文注释：
    # 这里必须先把“已收到”的即时确认文案发出去，再异步调度审批卡生成。
    # 否则后台发卡任务有机会抢在确认文案前完成，最终在 Teams 对话里表现成
    # “卡片先到、确认气泡后到”，与产品要求的时序相反。
    _schedule_attachment_approval_card_delivery(
        auth_context=auth_context,
        actor_teams_user_id=turn.teams_user_id,
        applicant_display_name=(
            _string_or_none(existing_binding["teams_user_name"]) or turn.teams_user_name
        ),
        conversation_id=turn.conversation_id,
        service_url=turn.service_url,
        tenant_id=turn.teams_tenant_id,
        recipient_id=turn.teams_user_id,
        bot_id=turn.bot_id,
        request_payload=request_payload,
        reply_to_id=turn.activity_id,
    )
    return _TeamsBotReplyResult(text=reply_text, bot_message_id=bot_message_id)


def _accepted_attachment_bindings(
    *,
    turn: TeamsBotTurn,
    results: list[_AttachmentIntakeResult],
) -> list[tuple[TeamsBotAttachment, _AttachmentIntakeResult]]:
    accepted_bindings: list[tuple[TeamsBotAttachment, _AttachmentIntakeResult]] = []
    for attachment, result in zip(turn.attachments, results, strict=False):
        if result.status != "accepted" or result.source_file_id is None:
            continue
        accepted_bindings.append((attachment, result))
    return accepted_bindings


def _build_attachment_intent_request_payload(
    *,
    turn: TeamsBotTurn,
    accepted_bindings: list[tuple[TeamsBotAttachment, _AttachmentIntakeResult]],
    locale: str | None = None,
) -> dict[str, object]:
    content: list[dict[str, object]] = []
    if turn.text:
        content.append({"type": "text", "text": turn.text})
    for attachment, result in accepted_bindings:
        metadata: dict[str, object] = {
            "filename": attachment.name,
            "mime_type": attachment.declared_mime_type,
            "source_file_id": result.source_file_id,
        }
        if (
            result.job_id is not None
            and result.job_type is not None
            and result.task_state is not None
        ):
            metadata["auto_dispatched_job"] = {
                "job_id": result.job_id,
                "job_type": result.job_type,
                "task_state": result.task_state,
            }
        content.append(
            {
                "type": "document",
                "source": {
                    "type": "url",
                    "value": f"/source-files/{result.source_file_id}/download",
                    "mimeType": attachment.declared_mime_type,
                },
                "metadata": metadata,
            }
        )
    payload = {
        "threadId": turn.conversation_id,
        "runId": f"teams_attachment_{turn.activity_id or uuid4().hex}",
        "messages": [
            {
                "id": turn.activity_id or f"teams_user_{uuid4().hex}",
                "role": "user",
                "content": content,
            }
        ],
        "tools": [],
        "context": [],
        "state": {},
        "forwardedProps": {},
    }
    if locale is not None:
        # 中文注释：
        # Teams 审批卡的语言真相必须在初次 intake 时就进入 payload；否则后面的
        # approval_intake_routing 会按“locale 缺失”回退到默认中文，并把中文写进
        # workflow_context/ticket，导致后续 OCR 自动回刷和手动刷新都继续出中文卡。
        payload["locale"] = locale
    return payload


def _schedule_attachment_approval_card_delivery(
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
    """把审批草稿生成与发卡放到后台异步任务里执行。

    中文注释：
    Teams webhook 最重要的是尽快返回 accepted，不能等 orchestrator 和 card
    transport 都完成后才结束请求。这里统一封装 create_task，方便测试替换，
    也方便把后台异常集中记录，而不是静默掉在事件循环里。
    """

    background_task = asyncio.create_task(
        deliver_attachment_intent_approval_card(
            auth_context=auth_context,
            actor_teams_user_id=actor_teams_user_id,
            applicant_display_name=applicant_display_name,
            conversation_id=conversation_id,
            service_url=service_url,
            tenant_id=tenant_id,
            recipient_id=recipient_id,
            bot_id=bot_id,
            request_payload=request_payload,
            reply_to_id=reply_to_id,
        )
    )
    background_task.add_done_callback(_log_background_task_failure)


def _log_background_task_failure(task: asyncio.Task[object]) -> None:
    try:
        task.result()
    except Exception:
        logger.warning("teams_background_task_failed", exc_info=True)


async def _accept_team_attachment_source_file(
    *,
    auth_context: AuthContext,
    attachment: TeamsBotAttachment,
    content: bytes,
    downloaded_content_type: str | None,
) -> SourceFileResponse:
    # 中文注释：Teams 附件入口复用 `accept_source_file_upload`，而不是直接写
    # `source_files` 表。这样 checksum 幂等、员工 self-scope、格式白名单、10MB
    # 限制和 storage 完整性都继续由已有上传边界统一执行。
    return await accept_source_file_upload(
        chunks=_single_chunk(content),
        source_channel=Channel.TEAM_BOT.value,
        actor_id=auth_context.actor_id,
        role=auth_context.role.value,
        channel=auth_context.channel.value,
        company_id=auth_context.company_id,
        # 中文注释：Teams file download URL 常返回 application/octet-stream 这类
        # 泛型响应头；用户上传时的 fileType/name 才更能表达 PDF/图片格式。最终
        # 是否可信仍由 accept_source_file_upload 的内容 sniffing 再确认。
        content_type=attachment.declared_mime_type or downloaded_content_type,
        filename=attachment.name,
        declared_checksum=None,
        auth_context=auth_context,
    )


def _dispatch_team_attachment_source_file(
    *,
    auth_context: AuthContext,
    source_file: SourceFileResponse,
) -> DispatchResult:
    # 中文注释：Teams 员工入口仍默认承接凭证/小票；仅当上传文件已经在
    # source_file intake 被确定为 CSV/OFX/Excel 时才进入银行流水解析。这样去掉
    # CSV/OFX/Excel 上传限制的同时，不让图片或普通 PDF 通过用户描述误入
    # bank_statement_parse。
    decision = source_file_dispatch.decide_dispatch(
        source_file,
        _team_attachment_task_kind_hint(source_file),
    )
    return source_file_dispatch.dispatch(
        decision,
        auth_context=auth_context,
        source_file_id=source_file.source_file_id,
    )


def _team_attachment_task_kind_hint(source_file: SourceFileResponse) -> str | None:
    # 中文注释：hint 只基于 intake 已归一化的 MIME 和 storage suffix，不读取聊天文本。
    # 员工一句“这是流水”不能改变文件格式事实；Excel 只在白名单后缀/MIME 命中时
    # 标记为银行流水候选，PDF 是否属于银行流水交给
    # source_file_dispatch 用原始文件名和受控样本判断，避免 Teams 入口强行回退凭证 OCR。
    normalized_mime = source_file.mime_type.split(";", maxsplit=1)[0].strip().casefold()
    storage_key = source_file.storage_key.strip().casefold()
    if normalized_mime in _TEAM_BOT_BANK_STATEMENT_MIME_TYPES or storage_key.endswith(
        _TEAM_BOT_BANK_STATEMENT_SUFFIXES
    ):
        return "bank_statement"
    return None


async def _single_chunk(content: bytes) -> AsyncIterator[bytes]:
    yield content


def _build_attachment_upload_reply(
    results: list[_AttachmentIntakeResult],
) -> str:
    # 中文注释：该文案只表达上传受理和任务追踪状态，不表达 OCR 已完成、
    # 报销已确认或财务结果可信；这些需要操作/确认的场景应由专门卡片承载。
    accepted_count = sum(1 for result in results if result.status == "accepted")
    stored_count = sum(1 for result in results if result.status == "stored")
    bank_statement_forbidden_count = sum(
        1
        for result in results
        if result.reason_code == source_file_dispatch.BANK_STATEMENT_FORBIDDEN
    )
    tasks_url = build_public_web_url(environ.get("KEEYA_PUBLIC_WEB_BASE_URL"), "/teams/tasks")
    if accepted_count == len(results) and accepted_count == 1:
        return (
            "I saved 1 file from Teams and started OCR intake. "
            f"Open Tasks to track the result: {tasks_url}"
        )
    if accepted_count:
        saved_count = accepted_count + stored_count
        if stored_count:
            forbidden_suffix = (
                " Bank statement intake is only available to finance or owner accounts."
                if bank_statement_forbidden_count
                else ""
            )
            return (
                f"I saved {saved_count} of {len(results)} files from Teams. "
                f"OCR intake started for {accepted_count}. "
                f"Open Tasks to track the results: {tasks_url}"
                f"{forbidden_suffix}"
            )
        return (
            f"I saved {accepted_count} of {len(results)} files from Teams and started OCR intake. "
            f"Open Tasks to track the results: {tasks_url}"
        )
    if stored_count and stored_count == bank_statement_forbidden_count:
        # 中文注释：银行流水权限拒绝不是可通过 Tasks 重试解决的临时派单失败；
        # 对员工/部门负责人要明确未开始流水 intake，避免诱导其重复上传或误以为 OCR 已开始。
        if stored_count == 1:
            return (
                "I saved the Teams file, but bank statement intake is only available "
                "to finance or owner accounts."
            )
        return (
            f"I saved {stored_count} Teams files, but bank statement intake is only available "
            "to finance or owner accounts."
        )
    if stored_count:
        return (
            "I saved the Teams file, but OCR intake did not start. "
            f"Please upload it again from Tasks: {tasks_url}"
        )
    return (
        "I could not save the Teams file for OCR intake. "
        "Please upload a PDF, JPG, PNG, or HEIC file under 10 MB."
    )


async def _send_bound_chat_reply(
    turn: TeamsBotTurn,
    existing_binding: RowMapping,
) -> _TeamsBotReplyResult:
    auth_context = build_team_bot_auth_context(existing_binding)
    request_payload = _build_team_bot_chat_request_payload(
        turn,
        locale=_resolved_teams_locale(
            company_id=auth_context.company_id,
            turn_locale=turn.locale,
        ),
    )
    stream_handle = await start_bot_message_stream(
        conversation_id=turn.conversation_id,
        service_url=turn.service_url,
        text=TEAMS_STREAM_INFORMATIVE_TEXT,
        bot_id=turn.bot_id,
        tenant_id=turn.teams_tenant_id,
        recipient_id=turn.teams_user_id,
        reply_to_id=turn.activity_id,
    )

    # 中文注释：Teams 官方 streaming API 要求同一个 streamId 的后续 typing
    # activity 使用递增 sequence，并且内容是累计文本。模型可能 token 级高频产出，
    # 这里按时间窗口合并，避免把 provider 的每个 token 都打到 Teams Connector。
    reply_stream = stream_copilot_chat_reply(
        auth_context=auth_context,
        request_payload=request_payload,
    )
    text_parts: list[str] = []
    sequence = stream_handle.sequence
    last_update_at = 0.0
    while True:
        try:
            text_delta = next(reply_stream)
        except StopIteration as stop:
            final_reply = stop.value
            break
        if not text_delta:
            continue
        text_parts.append(text_delta)
        now = monotonic()
        if sequence > stream_handle.sequence and (
            now - last_update_at < TEAMS_STREAM_UPDATE_INTERVAL_SECONDS
        ):
            continue
        current_text = "".join(text_parts)
        if not current_text.strip():
            continue
        sequence += 1
        await continue_bot_message_stream(
            conversation_id=turn.conversation_id,
            service_url=turn.service_url,
            text=current_text,
            bot_id=turn.bot_id,
            tenant_id=turn.teams_tenant_id,
            stream_id=stream_handle.stream_id,
            sequence=sequence,
        )
        last_update_at = now

    final_text = final_reply.text or "".join(text_parts)
    bot_message_id = await finish_bot_message_stream(
        conversation_id=turn.conversation_id,
        service_url=turn.service_url,
        text=final_text,
        bot_id=turn.bot_id,
        tenant_id=turn.teams_tenant_id,
        stream_id=stream_handle.stream_id,
    )
    return _TeamsBotReplyResult(text=final_text, bot_message_id=bot_message_id)


def _build_team_bot_chat_request_payload(
    turn: TeamsBotTurn,
    *,
    locale: str | None = None,
) -> dict[str, object]:
    message_id = turn.activity_id or f"teams_user_{uuid4().hex}"
    payload = {
        "threadId": turn.conversation_id,
        "runId": f"teams_run_{turn.activity_id or uuid4().hex}",
        "messages": [
            {
                "id": message_id,
                "role": "user",
                "content": turn.text or "",
            }
        ],
        "tools": [],
        "context": [],
        "state": {},
        "forwardedProps": {},
    }
    if locale is not None:
        # 中文注释：
        # Teams 普通聊天和“附件即时审批卡”是两条不同入口。前者如果不把 locale
        # 一起带进主聊天 request_payload，那么用户上传后再补一句“我要报销”时，
        # approval_intake_routing 仍会把语言回退成中文，导致新卡继续出中文。
        payload["locale"] = locale
    return payload


def _refresh_binding_conversation(turn: TeamsBotTurn, existing_binding: RowMapping) -> None:
    # 中文注释：Bot webhook 只补齐会话引用和最新 Teams 身份快照，不改变
    # binding_status / matched_by 的业务语义；这些字段仍由 Teams sync 或显式绑定流程决定。
    # 真实 Teams message 的 `from.id` 常是 `29:...` 形式的 Bot Framework
    # channel account id，可能超过表里 128 字段，也不是 Graph 用户身份真相。
    # 因此这里只把它用于当前回合出站回复，不能覆盖已绑定的 `teams_user_id`。
    conversation_id = _safe_column_string(
        turn.conversation_id,
        max_length=TEAMS_BINDING_VARCHAR_128_LIMIT,
    )
    existing_conversation_id = _safe_column_string(
        existing_binding["teams_conversation_id"],
        max_length=TEAMS_BINDING_VARCHAR_128_LIMIT,
    )
    upsert_teams_binding(
        {
            "id": str(existing_binding["id"]),
            "company_id": str(existing_binding["company_id"]),
            "user_id": str(existing_binding["user_id"]),
            "teams_user_id": str(existing_binding["teams_user_id"]),
            "binding_id": existing_binding["binding_id"],
            "teams_tenant_id": turn.teams_tenant_id
            or _string_or_none(existing_binding["teams_tenant_id"]),
            "teams_object_id": turn.teams_object_id
            or _string_or_none(existing_binding["teams_object_id"]),
            "teams_conversation_id": conversation_id or existing_conversation_id,
            "teams_user_name": _safe_column_string(
                turn.teams_user_name,
                max_length=TEAMS_BINDING_USER_NAME_LIMIT,
            )
            or _string_or_none(existing_binding["teams_user_name"]),
            "conversation_reference": build_turn_conversation_reference(turn),
            "binding_status": str(existing_binding["binding_status"]),
            "matched_by": str(existing_binding["matched_by"]),
        }
    )


def _safe_column_string(value: object, *, max_length: int) -> str | None:
    # 中文注释：Bot Framework 的 conversation/user/channel id 是外部 opaque 值，
    # 不能假设满足我们历史 varchar 长度；完整值已经保存在 JSON reference，
    # 标量列只保存长度安全的辅助快照，避免真实租户回调把 webhook 打成 500。
    text = _string_or_none(value)
    if text is None or len(text) > max_length:
        return None
    return text


def _string_or_none(value: object) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None


def _teams_card_submission_error_text(error: HTTPException) -> str:
    copy = approval_card_copy(None)
    detail = error.detail
    if isinstance(detail, str):
        return detail
    if isinstance(detail, Mapping):
        reason_code = _string_or_none(detail.get("reason_code"))
        if reason_code == "approval_ticket_version_conflict":
            return copy["error_submit_version_conflict"]
        if reason_code == "approval_draft_ocr_not_ready":
            return copy["error_submit_ocr_not_ready"]
        if reason_code == "approval_draft_missing_fields":
            return copy["error_submit_missing_fields"]
    return copy["error_submit_generic"]


def _mapping_or_none(value: object) -> dict[str, object] | None:
    if isinstance(value, Mapping):
        return {str(key): item for key, item in value.items()}
    return None
