"""聊天历史归档常量。

本模块集中维护 Main Chat / Teams Bot 共用的入口端、平台端和表意常量，
避免路由、service、store 各自散落字符串字面量，降低跨模块漂移风险。
"""

from __future__ import annotations

CHAT_CLIENT_PLATFORM_HEADER = "X-Keeya-Client-Platform"

CHAT_CLIENT_PLATFORM_WEB = "web"
CHAT_CLIENT_PLATFORM_DESKTOP = "desktop"
CHAT_CLIENT_PLATFORM_TEAM_BOT = "team_bot"

CHAT_ENTRY_POINT_MAIN_CHAT = "main_chat"
CHAT_ENTRY_POINT_TEAMS_BOT = "teams_bot"
CHAT_DEFAULT_AGENT_ID = "default"

CHAT_MESSAGE_ROLE_USER = "user"
CHAT_MESSAGE_ROLE_ASSISTANT = "assistant"

CHAT_HISTORY_PAGE_SIZE_DEFAULT = 5
CHAT_HISTORY_MESSAGE_LIMIT = 200

CHAT_CLIENT_PLATFORMS: frozenset[str] = frozenset(
    {
        CHAT_CLIENT_PLATFORM_WEB,
        CHAT_CLIENT_PLATFORM_DESKTOP,
        CHAT_CLIENT_PLATFORM_TEAM_BOT,
    }
)
