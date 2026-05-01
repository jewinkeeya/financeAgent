from __future__ import annotations

import asyncio
from typing import Any

import pytest

from keeya_teams_bot import transport


class _FakeTokenResponse:
    status_code = 200
    text = "{}"

    def json(self) -> dict[str, object]:
        return {"access_token": "connector-token", "expires_in": 3600}


class _FakeAsyncClient:
    posted_urls: list[str] = []

    def __init__(self, **_: object) -> None:
        pass

    async def __aenter__(self) -> _FakeAsyncClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def post(self, url: str, **_: Any) -> object:
        self.posted_urls.append(url)
        return _FakeTokenResponse()


@pytest.fixture(autouse=True)
def reset_transport_state(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KEEYA_TEAMS_BOT_ID", "bot-app-1")
    monkeypatch.setenv("KEEYA_TEAMS_BOT_APP_PASSWORD", "bot-password-1")
    monkeypatch.delenv("KEEYA_TEAMS_BOT_TENANT_ID", raising=False)
    _FakeAsyncClient.posted_urls.clear()
    transport._connector_access_token = None


def test_connector_token_uses_activity_tenant_authority(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """single-tenant Teams Bot 回复时，应使用活动租户 authority 换 Connector token。"""

    monkeypatch.setattr(transport.httpx, "AsyncClient", _FakeAsyncClient)

    token = asyncio.run(transport._get_connector_access_token(tenant_id="tenant-demo"))

    assert token == "connector-token"
    assert _FakeAsyncClient.posted_urls == [
        "https://login.microsoftonline.com/tenant-demo/oauth2/v2.0/token"
    ]


def test_streaming_message_uses_teams_stream_info_payloads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Teams streaming 回复必须按 stream id 与 sequence 发送 typing/final 活动。"""

    sent_payloads: list[dict[str, object]] = []

    class FakeConnectorResponse:
        status_code = 201
        text = "{}"

        def __init__(self, payload: dict[str, object]) -> None:
            self._payload = payload

        def json(self) -> dict[str, object]:
            return {"id": "stream-activity-1"}

    class FakeConnectorClient(_FakeAsyncClient):
        async def post(self, url: str, **kwargs: Any) -> object:
            if url.endswith("/oauth2/v2.0/token"):
                return _FakeTokenResponse()
            sent_payloads.append(dict(kwargs["json"]))
            return FakeConnectorResponse(sent_payloads[-1])

    monkeypatch.setattr(transport.httpx, "AsyncClient", FakeConnectorClient)

    handle = asyncio.run(
        transport.start_bot_message_stream(
            conversation_id="conversation-1",
            service_url="https://service.example.com",
            text="Keeya is thinking...",
            bot_id="bot-app-1",
            tenant_id="tenant-demo",
            recipient_id="teams-user-1",
            reply_to_id="activity-1",
        )
    )
    asyncio.run(
        transport.continue_bot_message_stream(
            conversation_id="conversation-1",
            service_url="https://service.example.com",
            text="hello",
            bot_id="bot-app-1",
            tenant_id="tenant-demo",
            stream_id=handle.stream_id,
            sequence=handle.sequence + 1,
        )
    )
    asyncio.run(
        transport.finish_bot_message_stream(
            conversation_id="conversation-1",
            service_url="https://service.example.com",
            text="hello world",
            bot_id="bot-app-1",
            tenant_id="tenant-demo",
            stream_id=handle.stream_id,
        )
    )

    assert handle.stream_id == "stream-activity-1"
    assert handle.sequence == 1
    assert sent_payloads == [
        {
            "type": "typing",
            "text": "Keeya is thinking...",
            "from": {"id": "bot-app-1"},
            "conversation": {"id": "conversation-1"},
            "recipient": {"id": "teams-user-1"},
            "replyToId": "activity-1",
            "entities": [
                {
                    "type": "streamInfo",
                    "streamType": "informative",
                    "streamSequence": 1,
                }
            ],
        },
        {
            "type": "typing",
            "text": "hello",
            "from": {"id": "bot-app-1"},
            "conversation": {"id": "conversation-1"},
            "entities": [
                {
                    "type": "streamInfo",
                    "streamType": "streaming",
                    "streamId": "stream-activity-1",
                    "streamSequence": 2,
                }
            ],
        },
        {
            "type": "message",
            "text": "hello world",
            "from": {"id": "bot-app-1"},
            "conversation": {"id": "conversation-1"},
            "entities": [
                {
                    "type": "streamInfo",
                    "streamType": "final",
                    "streamId": "stream-activity-1",
                }
            ],
        },
    ]


def test_send_bot_card_message_uses_adaptive_card_attachment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Teams 卡片回复必须通过 Adaptive Card attachment 发送，避免渲染成普通文本。"""

    sent_payloads: list[dict[str, object]] = []
    # 中文注释：传输层测试沿用真实卡片 schema 版本，保证 connector payload
    # 示例不会和上游生成器的当前版本漂移。
    card = {"type": "AdaptiveCard", "version": "1.6", "body": []}

    class FakeConnectorResponse:
        status_code = 201
        text = "{}"

        def json(self) -> dict[str, object]:
            return {"id": "activity-card-1"}

    class FakeConnectorClient(_FakeAsyncClient):
        async def post(self, url: str, **kwargs: Any) -> object:
            if url.endswith("/oauth2/v2.0/token"):
                return _FakeTokenResponse()
            sent_payloads.append(dict(kwargs["json"]))
            return FakeConnectorResponse()

    monkeypatch.setattr(transport.httpx, "AsyncClient", FakeConnectorClient)

    activity_id = asyncio.run(
        transport.send_bot_card_message(
            conversation_id="conversation-1",
            service_url="https://service.example.com",
            summary="OCR intake started",
            card=card,
            bot_id="bot-app-1",
            tenant_id="tenant-demo",
            recipient_id="teams-user-1",
            reply_to_id="activity-1",
        )
    )

    assert activity_id == "activity-card-1"
    assert sent_payloads == [
        {
            "type": "message",
            "summary": "OCR intake started",
            "from": {"id": "bot-app-1"},
            "conversation": {"id": "conversation-1"},
            "recipient": {"id": "teams-user-1"},
            "replyToId": "activity-1",
            "attachments": [
                {
                    "contentType": "application/vnd.microsoft.card.adaptive",
                    "content": card,
                }
            ],
        }
    ]
    assert "text" not in sent_payloads[0]


def test_update_bot_card_message_uses_connector_update_activity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Teams 审批卡回刷必须更新原 activity，而不是重复发送新消息。"""

    updated_payloads: list[dict[str, object]] = []
    # 中文注释：更新 activity 的场景也应复用当前卡片 schema 版本，确保回刷和首发
    # 使用同一份版本语义。
    card = {"type": "AdaptiveCard", "version": "1.6", "body": []}

    class FakeConnectorResponse:
        status_code = 200
        text = "{}"

        def json(self) -> dict[str, object]:
            return {"id": "activity-card-1"}

    class FakeConnectorClient(_FakeAsyncClient):
        async def post(self, url: str, **kwargs: Any) -> object:
            if url.endswith("/oauth2/v2.0/token"):
                return _FakeTokenResponse()
            raise AssertionError(f"unexpected POST request: {url} {kwargs}")

        async def put(self, url: str, **kwargs: Any) -> object:
            updated_payloads.append({"url": url, "json": dict(kwargs["json"])})
            return FakeConnectorResponse()

    monkeypatch.setattr(transport.httpx, "AsyncClient", FakeConnectorClient)

    activity_id = asyncio.run(
        transport.update_bot_card_message(
            conversation_id="conversation-1",
            service_url="https://service.example.com",
            activity_id="activity-card-1",
            summary="OCR 已完成",
            card=card,
            bot_id="bot-app-1",
            tenant_id="tenant-demo",
        )
    )

    assert activity_id == "activity-card-1"
    assert updated_payloads == [
        {
            "url": "https://service.example.com/v3/conversations/conversation-1/activities/activity-card-1",
            "json": {
                "id": "activity-card-1",
                "type": "message",
                "summary": "OCR 已完成",
                "from": {"id": "bot-app-1"},
                "conversation": {"id": "conversation-1"},
                "attachments": [
                    {
                        "contentType": "application/vnd.microsoft.card.adaptive",
                        "content": card,
                    }
                ],
            },
        }
    ]


def test_download_teams_attachment_uses_connector_token_and_returns_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """下载 Teams 附件时应使用 Connector token，并把响应 MIME 交给 source_file 校验。"""

    requested: list[tuple[str, dict[str, str] | None]] = []

    class FakeAttachmentResponse:
        status_code = 200
        text = "ok"
        headers = {"content-type": "image/png", "content-length": "12"}
        content = b"\x89PNG\r\n\x1a\npng"

        def json(self) -> dict[str, object]:
            return {}

    class FakeAttachmentClient(_FakeAsyncClient):
        async def get(self, url: str, **kwargs: Any) -> object:
            requested.append((url, kwargs.get("headers")))
            return FakeAttachmentResponse()

    monkeypatch.setenv("KEEYA_TEAMS_ATTACHMENT_ALLOWED_HOSTS", "file.example.com")
    monkeypatch.setattr(transport.httpx, "AsyncClient", FakeAttachmentClient)

    downloaded = asyncio.run(
        transport.download_teams_attachment(
            download_url="https://file.example.com/receipt.png",
            tenant_id="tenant-demo",
            max_bytes=1024,
        )
    )

    assert downloaded.content == b"\x89PNG\r\n\x1a\npng"
    assert downloaded.content_type == "image/png"
    assert requested == [
        (
            "https://file.example.com/receipt.png",
            {"Authorization": "Bearer connector-token"},
        )
    ]


def test_download_teams_attachment_rejects_oversized_content_length(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Teams Bot 单文件 10MB 上限必须在写入 source_file 前 fail closed。"""

    class FakeOversizedResponse:
        status_code = 200
        text = "ok"
        headers = {"content-type": "image/png", "content-length": "2048"}
        content = b""

        def json(self) -> dict[str, object]:
            return {}

    class FakeOversizedClient(_FakeAsyncClient):
        async def get(self, url: str, **_: Any) -> object:
            assert url == "https://file.example.com/large.png"
            return FakeOversizedResponse()

    monkeypatch.setenv("KEEYA_TEAMS_ATTACHMENT_ALLOWED_HOSTS", "file.example.com")
    monkeypatch.setattr(transport.httpx, "AsyncClient", FakeOversizedClient)

    with pytest.raises(transport.TeamsBotAttachmentDownloadError):
        asyncio.run(
            transport.download_teams_attachment(
                download_url="https://file.example.com/large.png",
                tenant_id="tenant-demo",
                max_bytes=1024,
            )
        )
