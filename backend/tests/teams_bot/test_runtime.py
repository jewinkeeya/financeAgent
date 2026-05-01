from __future__ import annotations

import pytest

from keeya_teams_bot.runtime import parse_teams_bot_turn


def test_parse_teams_bot_turn_normalizes_html_text_to_plain_text() -> None:
    """Teams message text 是 HTML 包裹时，业务链路应消费纯文本。"""

    turn = parse_teams_bot_turn(
        {
            "type": "message",
            "id": "activity-1",
            "serviceUrl": "https://smba.trafficmanager.net/emea/",
            "channelId": "msteams",
            "text": "<div>666&nbsp;&amp;&nbsp;777</div>",
            "from": {"id": "teams-user-1"},
            "recipient": {"id": "bot-app-1"},
            "conversation": {"id": "conversation-1"},
            "channelData": {"tenant": {"id": "tenant-1"}},
        }
    )

    assert turn is not None
    assert turn.text == "666 & 777"


def test_parse_teams_bot_turn_extracts_file_download_info_attachment() -> None:
    """用户把文件发给 personal bot 时，应提取可下载文件事实而不是只消费文本。"""

    turn = parse_teams_bot_turn(
        {
            "type": "message",
            "id": "activity-file-1",
            "serviceUrl": "https://smba.trafficmanager.net/emea/",
            "channelId": "msteams",
            "text": "<div>Please process this receipt</div>",
            "from": {"id": "teams-user-1"},
            "recipient": {"id": "bot-app-1"},
            "conversation": {"id": "conversation-1"},
            "channelData": {"tenant": {"id": "tenant-1"}},
            "attachments": [
                {
                    "name": "receipt.pdf",
                    "contentType": "application/vnd.microsoft.teams.file.download.info",
                    "content": {
                        "downloadUrl": "https://tenant.sharepoint.com/receipt.pdf",
                        "fileType": "pdf",
                    },
                }
            ],
        }
    )

    assert turn is not None
    assert len(turn.attachments) == 1
    assert turn.attachment_count == 1
    attachment = turn.attachments[0]
    assert attachment.name == "receipt.pdf"
    assert attachment.download_url == "https://tenant.sharepoint.com/receipt.pdf"
    assert attachment.declared_mime_type == "application/pdf"
    assert attachment.source_content_type == "application/vnd.microsoft.teams.file.download.info"


@pytest.mark.parametrize(
    ("name", "file_type", "expected_mime"),
    [
        ("statement.csv", "csv", "text/csv"),
        ("statement.ofx", "ofx", "application/x-ofx"),
    ],
)
def test_parse_teams_bot_turn_extracts_bank_statement_download_info_attachment(
    name: str,
    file_type: str,
    expected_mime: str,
) -> None:
    """Teams 员工上传 CSV/OFX 流水时，activity 解析层必须保留附件事实。"""

    turn = parse_teams_bot_turn(
        {
            "type": "message",
            "id": f"activity-{file_type}-statement-1",
            "serviceUrl": "https://smba.trafficmanager.net/emea/",
            "channelId": "msteams",
            "text": "<div>Please import this statement</div>",
            "from": {"id": "teams-user-1"},
            "recipient": {"id": "bot-app-1"},
            "conversation": {"id": "conversation-1"},
            "channelData": {"tenant": {"id": "tenant-1"}},
            "attachments": [
                {
                    "name": name,
                    "contentType": "application/vnd.microsoft.teams.file.download.info",
                    "content": {
                        "downloadUrl": f"https://tenant.sharepoint.com/{name}",
                        "fileType": file_type,
                    },
                }
            ],
        }
    )

    assert turn is not None
    assert len(turn.attachments) == 1
    attachment = turn.attachments[0]
    assert attachment.name == name
    assert attachment.download_url == f"https://tenant.sharepoint.com/{name}"
    assert attachment.declared_mime_type == expected_mime


def test_parse_teams_bot_turn_extracts_inline_image_attachment() -> None:
    """Teams inline 图片也应作为 team_bot source_file 候选进入统一上传链路。"""

    turn = parse_teams_bot_turn(
        {
            "type": "message",
            "id": "activity-image-1",
            "serviceUrl": "https://smba.trafficmanager.net/emea/",
            "channelId": "msteams",
            "from": {"id": "teams-user-1"},
            "recipient": {"id": "bot-app-1"},
            "conversation": {"id": "conversation-1"},
            "channelData": {"tenant": {"id": "tenant-1"}},
            "attachments": [
                {
                    "name": "receipt.png",
                    "contentType": "image/png",
                    "contentUrl": "https://smba.trafficmanager.net/emea/image/receipt.png",
                }
            ],
        }
    )

    assert turn is not None
    assert len(turn.attachments) == 1
    attachment = turn.attachments[0]
    assert attachment.name == "receipt.png"
    assert attachment.download_url == "https://smba.trafficmanager.net/emea/image/receipt.png"
    assert attachment.declared_mime_type == "image/png"


def test_parse_teams_bot_turn_preserves_adaptive_card_submit_value() -> None:
    """Teams 卡片 Action.Submit 回传的 value 必须原样保留给后端动作编排。"""

    turn = parse_teams_bot_turn(
        {
            "type": "message",
            "id": "activity-card-submit-1",
            "serviceUrl": "https://smba.trafficmanager.net/emea/",
            "channelId": "msteams",
            "from": {"id": "teams-user-1"},
            "recipient": {"id": "bot-app-1"},
            "conversation": {"id": "conversation-1"},
            "channelData": {"tenant": {"id": "tenant-1"}},
            "value": {
                "schema": "approval_draft_card_v1",
                "action_type": "approval.submit_draft",
                "ticket_id": "approval_draft_1",
                "ticket_version": 2,
                "actor_id": "teams-user-1",
                "approval_draft_amount_display": "1800.00",
                "approval_draft_purpose_description": "我要报销",
            },
        }
    )

    assert turn is not None
    assert turn.submitted_value == {
        "schema": "approval_draft_card_v1",
        "action_type": "approval.submit_draft",
        "ticket_id": "approval_draft_1",
        "ticket_version": 2,
        "actor_id": "teams-user-1",
        "approval_draft_amount_display": "1800.00",
        "approval_draft_purpose_description": "我要报销",
    }


def test_parse_teams_bot_turn_preserves_reply_to_id_for_card_submit() -> None:
    """Teams 草稿卡提交回调里的 replyToId 必须保留，供后端更新原卡。"""

    turn = parse_teams_bot_turn(
        {
            "type": "message",
            "id": "activity-card-submit-2",
            "replyToId": "activity-card-original-1",
            "serviceUrl": "https://smba.trafficmanager.net/emea/",
            "channelId": "msteams",
            "from": {"id": "teams-user-1"},
            "recipient": {"id": "bot-app-1"},
            "conversation": {"id": "conversation-1"},
            "channelData": {"tenant": {"id": "tenant-1"}},
            "value": {
                "schema": "approval_draft_card_v1",
                "action_type": "approval.submit_draft",
                "ticket_id": "approval_draft_1",
                "ticket_version": 2,
                "actor_id": "teams-user-1",
                "approval_draft_amount_display": "1800.00",
                "approval_draft_purpose_description": "我要报销",
            },
        }
    )

    assert turn is not None
    assert turn.reply_to_id == "activity-card-original-1"
