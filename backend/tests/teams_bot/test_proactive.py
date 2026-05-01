from __future__ import annotations

from keeya_teams_bot.conversation_reference_store import TeamsConversationReference
from keeya_teams_bot.delivery import TeamsNotificationSendError
from keeya_teams_bot.proactive import TeamsProactiveBinding, send_proactive_card


class FakeProactiveSender:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.sent: list[dict[str, object]] = []

    def send_notification(
        self,
        *,
        service_url: str,
        conversation_id: str,
        bot_id: str | None,
        card: dict[str, object],
    ) -> None:
        if self.fail:
            raise TeamsNotificationSendError("fake sender failed")
        self.sent.append(
            {
                "service_url": service_url,
                "conversation_id": conversation_id,
                "bot_id": bot_id,
                "card": card,
            }
        )


def _binding(**overrides: object) -> TeamsProactiveBinding:
    values: dict[str, object] = {
        "company_id": "company_demo",
        "user_id": "user_employee_1",
        "teams_user_id": "teams-user-1",
        "teams_conversation_id": "conversation-1",
        "conversation_reference": {
            "service_url": "https://service.example.com",
            "conversation_id": "conversation-1",
            "bot_id": "bot-1",
        },
        "binding_status": "active",
        "teams_tenant_id": "tenant-1",
        "teams_object_id": "aad-user-1",
        "channel": "team_bot",
    }
    values.update(overrides)
    return TeamsProactiveBinding(**values)


def test_proactive_degrades_without_sender_and_does_not_record_sent() -> None:
    """
    测试说明：
    无 sender/config 时 proactive facade 必须 noop degraded，不能把消息标成 sent。
    """

    result = send_proactive_card(
        binding=_binding(),
        sender=None,
        card={"type": "notification", "title": "Task update"},
    )

    assert result.status == "degraded"
    assert result.reason_code == "teams_sender_unconfigured"
    assert result.sent is False


def test_proactive_degrades_for_missing_binding() -> None:
    """
    测试说明：
    找不到 Teams 绑定时不能调用 sender，也不能记录 sent。
    """

    sender = FakeProactiveSender()

    result = send_proactive_card(
        binding=None,
        sender=sender,
        card={"type": "notification", "title": "Task update"},
    )

    assert result.status == "degraded"
    assert result.reason_code == "teams_binding_missing"
    assert result.sent is False
    assert sender.sent == []


def test_proactive_degrades_for_inactive_binding() -> None:
    """
    测试说明：
    inactive/manual review 绑定不能被 proactive 发送器当作有效收件人。
    """

    sender = FakeProactiveSender()

    result = send_proactive_card(
        binding=_binding(binding_status="manual_review_required"),
        sender=sender,
        card={"type": "notification", "title": "Task update"},
    )

    assert result.status == "degraded"
    assert result.reason_code == "teams_binding_inactive"
    assert result.sent is False
    assert sender.sent == []


def test_proactive_degrades_when_conversation_reference_is_missing() -> None:
    """
    测试说明：
    缺 service_url / conversation_id 时无法安全主动发送，结果必须是 degraded。
    """

    sender = FakeProactiveSender()

    result = send_proactive_card(
        binding=_binding(conversation_reference=None, teams_conversation_id=None),
        sender=sender,
        card={"type": "notification", "title": "Task update"},
    )

    assert result.status == "degraded"
    assert result.reason_code == "teams_conversation_reference_missing"
    assert result.sent is False
    assert sender.sent == []


def test_proactive_reads_conversation_reference_store_before_degrading() -> None:
    """
    测试说明：
    真实租户 proactive 不能只依赖旧 binding 内联字段。binding 已知 tenant/AAD user
    时，应先查询 conversation reference store；store 未命中才 degraded。
    """

    sender = FakeProactiveSender()
    lookups: list[dict[str, str]] = []

    def load_reference(
        *,
        tenant_id: str,
        user_aad_id: str,
        channel: str,
    ) -> TeamsConversationReference:
        lookups.append(
            {"tenant_id": tenant_id, "user_aad_id": user_aad_id, "channel": channel}
        )
        return TeamsConversationReference(
            company_id="company_demo",
            user_id="user_owner_1",
            teams_user_id="29:user",
            tenant_id=tenant_id,
            user_aad_id=user_aad_id,
            channel=channel,
            service_url="https://store.example.com",
            conversation_id="conversation-from-store",
            bot_id="bot-from-store",
            source="cardAction",
        )

    result = send_proactive_card(
        binding=_binding(conversation_reference=None, teams_conversation_id=None),
        sender=sender,
        card={"type": "notification", "title": "Task update"},
        conversation_reference_loader=load_reference,
    )

    assert result.status == "sent"
    assert result.reason_code is None
    assert result.sent is True
    assert lookups == [
        {"tenant_id": "tenant-1", "user_aad_id": "aad-user-1", "channel": "team_bot"}
    ]
    assert sender.sent == [
        {
            "service_url": "https://store.example.com",
            "conversation_id": "conversation-from-store",
            "bot_id": "bot-from-store",
            "card": {"type": "notification", "title": "Task update"},
        }
    ]


def test_proactive_sends_card_through_injected_sender() -> None:
    """
    测试说明：
    成功路径只依赖注入 sender 和绑定中的 conversation reference，不引入 SDK。
    """

    sender = FakeProactiveSender()
    card = {"type": "notification", "title": "Task update"}

    result = send_proactive_card(
        binding=_binding(),
        sender=sender,
        card=card,
    )

    assert result.status == "sent"
    assert result.reason_code is None
    assert result.sent is True
    assert sender.sent == [
        {
            "service_url": "https://service.example.com",
            "conversation_id": "conversation-1",
            "bot_id": "bot-1",
            "card": card,
        }
    ]


def test_proactive_returns_failed_when_injected_sender_fails() -> None:
    """
    测试说明：
    sender 抛错只返回 failed 结果，由调用方决定是否记录重试；facade 本身不写 sent。
    """

    sender = FakeProactiveSender(fail=True)

    result = send_proactive_card(
        binding=_binding(),
        sender=sender,
        card={"type": "notification", "title": "Task update"},
    )

    assert result.status == "failed"
    assert result.reason_code == "teams_send_failed"
    assert result.sent is False
