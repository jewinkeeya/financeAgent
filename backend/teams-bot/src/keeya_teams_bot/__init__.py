"""Keeya Teams bot package."""

from keeya_teams_bot.auth import (
    TeamsIdentityResolution,
    build_identity_resolution_card,
    normalize_conversation_reference,
)
from keeya_teams_bot.cards import build_notification_card
from keeya_teams_bot.runtime import (
    TeamsBotAttachment,
    TeamsBotTurn,
    build_tasks_first_reply,
    build_turn_conversation_reference,
    parse_teams_bot_turn,
)
from keeya_teams_bot.transport import (
    TeamsBotAttachmentDownloadError,
    TeamsBotStreamHandle,
    TeamsBotTransportError,
    TeamsDownloadedAttachment,
    continue_bot_message_stream,
    download_teams_attachment,
    finish_bot_message_stream,
    send_bot_card_message,
    send_bot_message,
    start_bot_message_stream,
    update_bot_card_message,
)

__all__ = [
    "TeamsIdentityResolution",
    "TeamsBotAttachment",
    "TeamsBotAttachmentDownloadError",
    "TeamsBotStreamHandle",
    "TeamsBotTransportError",
    "TeamsDownloadedAttachment",
    "TeamsBotTurn",
    "build_identity_resolution_card",
    "build_notification_card",
    "build_tasks_first_reply",
    "build_turn_conversation_reference",
    "continue_bot_message_stream",
    "download_teams_attachment",
    "finish_bot_message_stream",
    "normalize_conversation_reference",
    "parse_teams_bot_turn",
    "send_bot_card_message",
    "send_bot_message",
    "start_bot_message_stream",
    "update_bot_card_message",
]
