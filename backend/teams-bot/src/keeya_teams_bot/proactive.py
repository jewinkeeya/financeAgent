from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

from keeya_teams_bot.conversation_reference_store import (
    TeamsConversationReference,
    normalize_conversation_reference,
)
from keeya_teams_bot.delivery import TeamsNotificationSender, TeamsNotificationSendError

_ACTIVE_BINDING_STATUS = "active"


@dataclass(frozen=True, slots=True)
class TeamsProactiveBinding:
    company_id: str
    user_id: str
    teams_user_id: str
    teams_conversation_id: str | None
    conversation_reference: object
    binding_status: str
    teams_tenant_id: str | None = None
    teams_object_id: str | None = None
    channel: str = "team_bot"


@dataclass(frozen=True, slots=True)
class TeamsProactiveResult:
    status: Literal["sent", "failed", "degraded"]
    reason_code: str | None
    sent: bool


@dataclass(frozen=True, slots=True)
class _ConversationTarget:
    service_url: str
    conversation_id: str
    bot_id: str | None


class ConversationReferenceLoader(Protocol):
    def __call__(
        self,
        *,
        tenant_id: str,
        user_aad_id: str,
        channel: str,
    ) -> TeamsConversationReference | None: ...


def send_proactive_card(
    *,
    binding: TeamsProactiveBinding | None,
    sender: TeamsNotificationSender | None,
    card: dict[str, object],
    conversation_reference_loader: ConversationReferenceLoader | None = None,
) -> TeamsProactiveResult:
    """通过注入 sender 发送 Teams proactive 卡片。

    中文说明：
    这里故意不引入 Bot Framework / Graph SDK，也不读取或记录任何 secret。
    facade 只判断绑定和 conversation reference 是否足以发送；无 sender/config、
    无绑定、inactive binding 或缺 conversation reference 都返回 degraded，调用方
    不能把这些路径记录为 sent。sender 失败返回 failed，由上层决定重试策略。
    """

    if sender is None:
        return _result(status="degraded", reason_code="teams_sender_unconfigured", sent=False)

    if binding is None:
        return _result(status="degraded", reason_code="teams_binding_missing", sent=False)

    if binding.binding_status != _ACTIVE_BINDING_STATUS:
        return _result(status="degraded", reason_code="teams_binding_inactive", sent=False)

    conversation = _resolve_conversation(
        binding,
        conversation_reference_loader=conversation_reference_loader,
    )
    if conversation is None:
        return _result(
            status="degraded",
            reason_code="teams_conversation_reference_missing",
            sent=False,
        )

    try:
        sender.send_notification(
            service_url=conversation.service_url,
            conversation_id=conversation.conversation_id,
            bot_id=conversation.bot_id,
            card=card,
        )
    except TeamsNotificationSendError:
        return _result(status="failed", reason_code="teams_send_failed", sent=False)

    return _result(status="sent", reason_code=None, sent=True)


def _resolve_conversation(
    binding: TeamsProactiveBinding,
    *,
    conversation_reference_loader: ConversationReferenceLoader | None = None,
) -> _ConversationTarget | None:
    """从绑定中的 conversation reference 解析最小发送目标。

    中文说明：
    Teams 同步/补绑历史里可能保存 snake_case 或 Bot Framework camelCase 字段。
    真实租户 proactive 优先从绑定内联 reference 解析；如果旧记录缺 reference，
    但已经有 tenant/object 身份，就通过 conversation_reference_store 的 loader
    再查一次。两者都缺时才 degraded，避免把 no reference 伪装成发送成功。
    """

    reference = normalize_conversation_reference(binding.conversation_reference)
    service_url = _string_value(reference.get("service_url") or reference.get("serviceUrl"))
    conversation_id = _string_value(
        reference.get("conversation_id")
        or reference.get("conversationId")
        or binding.teams_conversation_id
    )
    bot_id = _string_value(reference.get("bot_id") or reference.get("botId"))
    if service_url and conversation_id:
        return _ConversationTarget(
            service_url=service_url,
            conversation_id=conversation_id,
            bot_id=bot_id,
        )
    if (
        conversation_reference_loader is None
        or not binding.teams_tenant_id
        or not binding.teams_object_id
    ):
        return None
    loaded = conversation_reference_loader(
        tenant_id=binding.teams_tenant_id,
        user_aad_id=binding.teams_object_id,
        channel=binding.channel,
    )
    if loaded is None:
        return None
    return _ConversationTarget(
        service_url=loaded.service_url,
        conversation_id=loaded.conversation_id,
        bot_id=loaded.bot_id,
    )


def _string_value(value: object) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None


def _result(
    *,
    status: Literal["sent", "failed", "degraded"],
    reason_code: str | None,
    sent: bool,
) -> TeamsProactiveResult:
    return TeamsProactiveResult(status=status, reason_code=reason_code, sent=sent)
