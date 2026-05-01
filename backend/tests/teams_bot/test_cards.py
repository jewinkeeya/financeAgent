import json

from keeya_teams_bot import cards


def test_build_notification_card_contains_expected_fields() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_notification_card_contains_expected_fields
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    card = cards.build_notification_card("OCR needs review", "/tasks/job-123")

    assert card == {
        "title": "OCR needs review",
        "deeplink_url": "/tasks/job-123",
        "type": "notification",
    }


def test_build_ocr_task_card_maps_confirm_fields_to_current_task() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_ocr_task_card_maps_confirm_fields_to_current_task
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    card = cards.build_ocr_task_card(
        task_code="OCR-EXP-118",
        task_state="confirm_fields",
        deeplink_url="/teams/tasks/ocr-task-exp-118-v1",
    )

    assert card == {
        "title": "OCR-EXP-118 needs your confirmation",
        "body": (
            "Review the OCR summary in Teams. You can confirm it or mark it "
            "incorrect, but only finance can edit fields."
        ),
        "button_label": "Open task",
        "deeplink_url": "/teams/tasks/ocr-task-exp-118-v1",
        "state": "confirm_fields",
        "type": "ocr_task",
    }


def test_build_ocr_task_card_maps_handoff_state_to_view_status() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_ocr_task_card_maps_handoff_state_to_view_status
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    card = cards.build_ocr_task_card(
        task_code="OCR-EXP-233",
        task_state="finance_handoff",
        deeplink_url="/teams/tasks/ocr-task-exp-233-v1",
    )

    assert card["title"] == "OCR-EXP-233 is with finance"
    assert "finance is correcting the OCR fields in desktop" in card["body"]
    assert card["button_label"] == "View status"
    assert card["deeplink_url"] == "/teams/tasks/ocr-task-exp-233-v1"


def test_build_ocr_task_card_maps_superseded_state_to_latest_version() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_ocr_task_card_maps_superseded_state_to_latest_version
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    card = cards.build_ocr_task_card(
        task_code="OCR-EXP-102",
        task_state="superseded",
        deeplink_url="/teams/tasks/ocr-task-exp-102-v1",
        latest_deeplink_url="/teams/tasks/ocr-task-exp-102-v2",
    )

    assert card == {
        "title": "OCR-EXP-102 was updated",
        "body": (
            "This action card is no longer current. Open the latest version "
            "in Personal Tab before you continue."
        ),
        "button_label": "Open latest task",
        "deeplink_url": "/teams/tasks/ocr-task-exp-102-v2",
        "state": "superseded",
        "type": "ocr_task",
    }


def test_build_teams_action_error_card_omits_raw_action_token() -> None:
    """
    测试说明：
    Teams callback 错误卡可以暴露稳定 reason_code，但不能泄漏 raw action token。
    """

    card = cards.build_teams_action_error_card(
        reason_code="invalid_action_payload",
        title="Action could not be completed",
        body="Open the latest task in desktop or Personal Tab.",
        details={"safe_action_token_id": "sha256:demo"},
    )

    assert card == {
        "type": "teams_action_error",
        "title": "Action could not be completed",
        "body": "Open the latest task in desktop or Personal Tab.",
        "reason_code": "invalid_action_payload",
        "details": {"safe_action_token_id": "sha256:demo"},
    }
    assert "raw-token" not in repr(card)


def test_build_approval_submit_adaptive_card_matches_processing_draft_snapshot() -> None:
    """
    测试说明：
    Teams 审批准备卡需要承接与 Web 相同的审批草稿语义，但最终输出必须是
    Adaptive Card，而不是普通文本或仅供内部传递的语义字典。
    """

    card = cards.build_approval_submit_adaptive_card(
        applicant_display_name="john wang",
        approval_submit_card={
            "ticket_id": "approval_draft_1",
            "ticket_type": "expense",
            "status": "draft",
            "amount_minor": 18500,
            "currency": "EUR",
            "purpose_description": "我要进行报销",
            "submit_action": {
                "type": "approval.submit_draft",
                "enabled": True,
                "ticket_id": "approval_draft_1",
                "ticket_version": 3,
                "blocked_reasons": [],
            },
            "evidence_rows": [
                {
                    "source_name": "Rekins_469660 Portugal.pdf",
                    "card_status": "processing",
                    "display_status": "处理中",
                    "supplier_name": "商户 待补充",
                    "invoice_date": None,
                    "voucher_type": "receipt",
                }
            ],
        },
        approval_url="https://app.keeya.test/app/approvals/approval_draft_1",
        tasks_url="https://app.keeya.test/teams/tasks",
        save_action_data={
            "schema": "approval_draft_card_v1",
            "action_type": "approval.draft_save",
            "ticket_id": "approval_draft_1",
            "ticket_version": 3,
            "actor_id": "teams-user-1",
        },
        refresh_action_data={
            "schema": "approval_draft_card_v1",
            "action_type": "approval.refresh_draft",
            "ticket_id": "approval_draft_1",
            "ticket_version": 3,
            "actor_id": "teams-user-1",
        },
        submit_action_data={
            "schema": "approval_draft_card_v1",
            "action_type": "approval.submit_draft",
            "ticket_id": "approval_draft_1",
            "ticket_version": 3,
            "actor_id": "teams-user-1",
        },
    )

    assert card["type"] == "AdaptiveCard"
    # 中文注释：这里显式锁定 Teams 审批卡 schema 版本，避免后续回退到旧版本后，
    # 调试手机端 host 渲染差异时没有自动化信号提醒。
    assert card["version"] == "1.6"
    assert card["msteams"] == {"width": "Full"}
    assert card["actions"] == [
        {
            "type": "Action.Submit",
                "title": "Submit approval",
            "data": {
                "schema": "approval_draft_card_v1",
                "action_type": "approval.submit_draft",
                "ticket_id": "approval_draft_1",
                "ticket_version": 3,
                "actor_id": "teams-user-1",
            },
        },
        {
            "type": "Action.Submit",
                "title": "Refresh approval",
            "data": {
                "schema": "approval_draft_card_v1",
                "action_type": "approval.refresh_draft",
                "ticket_id": "approval_draft_1",
                "ticket_version": 3,
                "actor_id": "teams-user-1",
            },
        },
    ]
    header_row = card["body"][0]
    intro_block = card["body"][1]
    # AI 编辑注释：顶部结构应拆成“标题/状态同一行 + 全宽说明文案下一行”，
    # 这样状态能和标题首行对齐，同时说明文案不会再被右侧状态列挤出空白。
    assert header_row["type"] == "ColumnSet"
    assert header_row["columns"][0]["items"][0]["text"] == "Expense Approval"
    assert header_row["columns"][1]["items"][0]["text"] == "To submit"
    assert header_row["columns"][1]["items"][0]["color"] == "Warning"
    assert "style" not in header_row["columns"][1]["items"][0]
    assert intro_block["type"] == "TextBlock"
    assert intro_block["text"] == (
        "Please confirm the reimbursement purpose, amount, and OCR result."
    )

    dumped = json.dumps(card, ensure_ascii=False)
    assert "Expense Approval" in dumped
    assert "To submit" in dumped
    assert "Please confirm the reimbursement purpose, amount, and OCR result." in dumped
    assert "john wang" in dumped
    assert "approval_draft_amount_display" in dumped
    assert "approval_draft_purpose_description" in dumped
    assert '"isMultiline": true' in dumped
    assert "185.00" in dumped
    assert "我要进行报销" in dumped
    assert "Rekins_469660 Portugal.pdf" in dumped
    # AI 编辑注释：最新凭证行只保留“文件名 + 金额 + 日期 + 状态”，
    # 因此这里既要锁定金额/日期继续存在，也要防止商户文本又被重新带回 Teams 卡片。
    assert "商户 待补充" not in dumped
    assert "金额 待补充" not in dumped
    assert '"text": "Pending"' in dumped
    assert "类型 receipt" not in dumped
    assert " · " not in dumped
    assert "处理中" in dumped
    assert "Submit approval" in dumped


def test_build_approval_submit_adaptive_card_keeps_refresh_action_after_submission() -> None:
    """正式进入审批流后，Teams 卡片应收起提交控件，但保留详情与刷新入口。"""

    teams_detail_url = "https://app.keeya.test/teams/approvals/approval_draft_1"
    card = cards.build_approval_submit_adaptive_card(
        applicant_display_name="john wang",
        approval_submit_card={
            "ticket_id": "approval_draft_1",
            "ticket_type": "expense",
            "status": "pending_finance",
            "amount_minor": 180000,
            "currency": "EUR",
            "purpose_description": "我要报销",
            "evidence_rows": [
                {
                    "source_name": "上传凭证",
                    "card_status": "processing",
                    "display_status": "处理中",
                    "supplier_name": "商户 待补充",
                    "invoice_date": None,
                    "voucher_type": "receipt",
                }
            ],
        },
        approval_url=teams_detail_url,
        tasks_url="https://app.keeya.test/teams/tasks",
        save_action_data=None,
        refresh_action_data={
            "schema": "approval_draft_card_v1",
            "action_type": "approval.refresh_draft",
            "ticket_id": "approval_draft_1",
            "ticket_version": 2,
            "actor_id": "teams-user-employee-upload",
        },
        submit_action_data=None,
    )

    dumped = json.dumps(card, ensure_ascii=False)
    assert "Input.Text" not in dumped
    assert card["actions"] == [
        {
            "type": "Action.OpenUrl",
                "title": "View approval details",
            "url": teams_detail_url,
        },
        {
            "type": "Action.Submit",
                "title": "Refresh approval",
            "data": {
                "schema": "approval_draft_card_v1",
                "action_type": "approval.refresh_draft",
                "ticket_id": "approval_draft_1",
                "ticket_version": 2,
                "actor_id": "teams-user-employee-upload",
            },
        }
    ]
    assert "Submitted" in dumped
    assert "View approval details" in dumped
    assert "Submit approval" not in dumped
    assert "Refresh approval" in dumped


def test_build_approval_submit_adaptive_card_uses_direct_approval_detail_url() -> None:
    """提交后的详情入口必须直接指向审批详情页，而不是 Approvals 入口 deeplink。"""

    teams_detail_url = (
        "https://teams.microsoft.com/l/entity/app-123/keeya-approvals"
        "?webUrl=https%3A%2F%2Fapp.keeya.test%2Fteams%2Fapprovals%2Fapproval_draft_1"
        "&label=Approvals&context=%7B%22subEntityId%22%3A%22approval_draft_1%22%7D"
    )
    card = cards.build_approval_submit_adaptive_card(
        applicant_display_name="john wang",
        approval_submit_card={
            "ticket_id": "approval_draft_1",
            "ticket_type": "expense",
            "status": "pending_finance",
            "amount_minor": 180000,
            "currency": "EUR",
            "purpose_description": "我要报销",
            "evidence_rows": [],
        },
        approval_url=teams_detail_url,
        tasks_url="https://app.keeya.test/teams/tasks",
        save_action_data=None,
        refresh_action_data=None,
        submit_action_data=None,
    )

    assert card["actions"][0]["url"] == teams_detail_url
    assert "teams.microsoft.com/l/entity" in card["actions"][0]["url"]
    assert "/app/approvals/" not in card["actions"][0]["url"]


def test_build_approval_submit_adaptive_card_localizes_french_copy() -> None:
    """Teams 审批卡命中法语 locale 时，不得继续回退成中文静态文案。"""

    card = cards.build_approval_submit_adaptive_card(
        applicant_display_name="jean dupont",
        approval_submit_card={
            "ticket_id": "approval_draft_fr_1",
            "ticket_type": "expense",
            "status": "pending_finance",
            "amount_minor": 143417,
            "currency": "EUR",
            "purpose_description": "Déjeuner client",
            "locale": "fr-FR",
            "evidence_rows": [],
        },
        approval_url="https://app.keeya.test/teams/approvals/approval_draft_fr_1",
        tasks_url="https://app.keeya.test/teams/tasks",
        save_action_data=None,
        refresh_action_data={
            "schema": "approval_draft_card_v1",
            "action_type": "approval.refresh_draft",
            "ticket_id": "approval_draft_fr_1",
            "ticket_version": 2,
            "actor_id": "teams-user-employee-upload",
        },
        submit_action_data=None,
    )

    dumped = json.dumps(card, ensure_ascii=False)

    assert "Approbation de note de frais" in dumped
    assert "Voir le détail de l'approbation" in dumped
    assert "Actualiser l'approbation" in dumped
    assert "查看审批详情" not in dumped
    assert "刷新审批单" not in dumped
    assert "报销审批单" not in dumped


def test_build_approval_submit_adaptive_card_defaults_to_english_when_locale_missing() -> None:
    """审批卡缺失 locale 时，服务端必须回退英文，不能再回退中文。"""

    card = cards.build_approval_submit_adaptive_card(
        applicant_display_name="john wang",
        approval_submit_card={
            "ticket_id": "approval_draft_default_locale_1",
            "ticket_type": "expense",
            "status": "draft",
            "amount_minor": 143417,
            "currency": "EUR",
            "purpose_description": "Client lunch",
            "evidence_rows": [],
            "submit_action": {
                "type": "approval.submit_draft",
                "enabled": True,
                "ticket_id": "approval_draft_default_locale_1",
                "ticket_version": 1,
                "blocked_reasons": [],
            },
        },
        approval_url="https://app.keeya.test/teams/approvals/approval_draft_default_locale_1",
        tasks_url="https://app.keeya.test/teams/tasks",
        save_action_data=None,
        refresh_action_data={
            "schema": "approval_draft_card_v1",
            "action_type": "approval.refresh_draft",
            "ticket_id": "approval_draft_default_locale_1",
            "ticket_version": 1,
            "actor_id": "teams-user-employee-upload",
        },
        submit_action_data={
            "schema": "approval_draft_card_v1",
            "action_type": "approval.submit_draft",
            "ticket_id": "approval_draft_default_locale_1",
            "ticket_version": 1,
            "actor_id": "teams-user-employee-upload",
        },
    )

    dumped = json.dumps(card, ensure_ascii=False)

    assert "Expense Approval" in dumped
    assert "To submit" in dumped
    assert "Please confirm the reimbursement purpose, amount, and OCR result." in dumped
    assert "报销审批单" not in dumped
    assert "待提交" not in dumped


def test_build_approval_submit_adaptive_card_keeps_submitted_amount_aligned_with_applicant(
) -> None:
    """已提交金额块应与申请人块使用同一只读容器语义，避免 Teams 卡面错位。"""

    card = cards.build_approval_submit_adaptive_card(
        applicant_display_name="john wang",
        approval_submit_card={
            "ticket_id": "approval_draft_1",
            "ticket_type": "expense",
            "status": "pending_finance",
            "amount_minor": 143417,
            "currency": "USD",
            "purpose_description": "我要报销",
            "evidence_rows": [],
        },
        approval_url="https://app.keeya.test/app/approvals/approval_draft_1",
        tasks_url="https://app.keeya.test/teams/tasks",
        save_action_data=None,
        refresh_action_data=None,
        submit_action_data=None,
    )

    applicant_container = card["body"][2]["columns"][0]["items"][1]
    amount_container = card["body"][2]["columns"][1]["items"][1]

    assert applicant_container["style"] == "emphasis"
    # AI 编辑注释：用户反馈“已提交金额”应和申请人效果一致，
    # 这里直接锁定金额只读容器与申请人容器完全同构，避免 Teams host 渲染成不同高度或底色。
    assert amount_container["style"] == applicant_container["style"]
    assert amount_container["minHeight"] == applicant_container["minHeight"] == "40px"
    assert (
        amount_container["verticalContentAlignment"]
        == applicant_container["verticalContentAlignment"]
        == "Center"
    )
    assert amount_container["items"][0]["text"] == "1434.17"


def test_build_approval_submit_adaptive_card_renders_reference_evidence_layout() -> None:
    """凭证区在 standard 及以上宽度应保留文件类型图标列。"""

    card = cards.build_approval_submit_adaptive_card(
        applicant_display_name="john wang",
        approval_submit_card={
            "ticket_id": "approval_draft_1",
            "ticket_type": "expense",
            "status": "draft",
            "amount_minor": 18500,
            "currency": "EUR",
            "purpose_description": "我要进行报销",
            "submit_action": {
                "type": "approval.submit_draft",
                "enabled": True,
                "ticket_id": "approval_draft_1",
                "ticket_version": 3,
                "blocked_reasons": [],
            },
            "evidence_rows": [
                {
                    "source_name": "sample_invoice.pdf",
                    "card_status": "recognized",
                    "display_status": "已识别",
                    "supplier_name": "Cogent Communications, LLC",
                    "invoice_date": "2024-01-10",
                    "voucher_type": "待补充",
                    "amount_ttc": "1434.17",
                    "currency": "USD",
                }
            ],
        },
        approval_url="https://app.keeya.test/app/approvals/approval_draft_1",
        tasks_url="https://app.keeya.test/teams/tasks",
        save_action_data=None,
        refresh_action_data=None,
        submit_action_data={
            "schema": "approval_draft_card_v1",
            "action_type": "approval.submit_draft",
            "ticket_id": "approval_draft_1",
            "ticket_version": 3,
            "actor_id": "teams-user-1",
        },
    )

    evidence_container = card["body"][-1]
    evidence_layout = evidence_container["items"][0]
    evidence_columns = evidence_layout["columns"]

    # AI 编辑注释：这次产品口径调整为“Teams standard 及以上保留文件类型图标”。
    # 因此这里锁定第一列为文件类型图标列，并要求它只在标准宽度及以上出现，
    # 同时继续保持商户/类型不回到主展示布局。
    assert evidence_layout["type"] == "ColumnSet"
    assert len(evidence_columns) == 4
    assert evidence_columns[0]["width"] == "72px"
    assert evidence_columns[0]["targetWidth"] == "atLeast:standard"
    file_type_badge = evidence_columns[0]["items"][0]
    assert file_type_badge["type"] == "Container"
    assert file_type_badge["style"] == "accent"
    assert file_type_badge["minHeight"] == "52px"
    assert file_type_badge["verticalContentAlignment"] == "Center"
    assert file_type_badge["items"][0]["text"] == "PDF"
    assert file_type_badge["items"][0]["color"] == "Dark"
    assert file_type_badge["items"][0]["size"] == "Medium"
    assert evidence_columns[1]["width"] == "stretch"
    assert evidence_columns[1]["items"][0]["maxLines"] == 2
    assert evidence_columns[2]["width"] == "auto"
    assert evidence_columns[2]["items"][0]["text"] == "1434.17 USD"
    assert evidence_columns[2]["items"][1]["text"] == "2024-01-10"
    assert evidence_columns[3]["width"] == "auto"
    assert evidence_columns[3]["items"][0]["items"][0]["text"] == "已识别"
    dumped = json.dumps(evidence_container, ensure_ascii=False)
    assert "Cogent Communications, LLC" not in dumped
    assert "1434.17 USD" in dumped
    assert "2024-01-10" in dumped
    assert "类型" not in dumped
    assert "\"text\": \"PDF\"" in dumped


def test_build_approval_submit_adaptive_card_ignores_supplier_text_in_evidence_layout() -> None:
    """无论后端是否返回 supplier_name，Teams 凭证行都不应再展示商户列。"""

    card = cards.build_approval_submit_adaptive_card(
        applicant_display_name="john wang",
        approval_submit_card={
            "ticket_id": "approval_draft_1",
            "ticket_type": "expense",
            "status": "draft",
            "amount_minor": 18500,
            "currency": "EUR",
            "purpose_description": "我要进行报销",
            "submit_action": {
                "type": "approval.submit_draft",
                "enabled": True,
                "ticket_id": "approval_draft_1",
                "ticket_version": 3,
                "blocked_reasons": [],
            },
            "evidence_rows": [
                {
                    "source_name": "sample_invoice.pdf",
                    "card_status": "recognized",
                    "display_status": "已识别",
                    "supplier_name": None,
                    "invoice_date": "2024-01-10",
                    "voucher_type": "invoice",
                    "amount_ttc": "1434.17",
                    "currency": "USD",
                }
            ],
        },
        approval_url="https://app.keeya.test/app/approvals/approval_draft_1",
        tasks_url="https://app.keeya.test/teams/tasks",
        save_action_data=None,
        refresh_action_data=None,
        submit_action_data={
            "schema": "approval_draft_card_v1",
            "action_type": "approval.submit_draft",
            "ticket_id": "approval_draft_1",
            "ticket_version": 3,
            "actor_id": "teams-user-1",
        },
    )

    evidence_container = card["body"][-1]
    evidence_layout = evidence_container["items"][0]
    evidence_columns = evidence_layout["columns"]

    # AI 编辑注释：即使保留文件类型图标列，商户列仍不应回到主展示布局。
    assert evidence_layout["type"] == "ColumnSet"
    assert len(evidence_columns) == 4
    file_type_badge = evidence_columns[0]["items"][0]
    assert file_type_badge["type"] == "Container"
    assert file_type_badge["style"] == "accent"
    assert file_type_badge["minHeight"] == "52px"
    assert file_type_badge["items"][0]["text"] == "PDF"
    assert file_type_badge["items"][0]["color"] == "Dark"
    assert file_type_badge["items"][0]["size"] == "Medium"
    assert evidence_columns[2]["items"][0]["text"] == "1434.17 USD"
    assert evidence_columns[2]["items"][1]["text"] == "2024-01-10"
    dumped = json.dumps(evidence_container, ensure_ascii=False)
    assert "商户 待补充" not in dumped
    assert "类型 invoice" not in dumped


def test_build_approval_submit_adaptive_card_renders_collection_copy_and_action_context() -> None:
    """回款审批卡必须命中正式 customer_collection 文案，并保留任务动作上下文。"""

    card = cards.build_approval_submit_adaptive_card(
        applicant_display_name="jane sales",
        approval_submit_card={
            "ticket_id": "approval_collection_1",
            "ticket_type": "customer_collection",
            "status": "draft",
            "amount_minor": 280000,
            "currency": "EUR",
            "purpose_description": "Customer remittance for April invoice",
            "locale": "en-US",
            "submit_action": {
                "type": "approval.submit_draft",
                "enabled": True,
                "ticket_id": "approval_collection_1",
                "ticket_version": 4,
                "blocked_reasons": [],
            },
            "evidence_rows": [
                {
                    "source_name": "acme-bank-receipt.pdf",
                    "card_status": "recognized",
                    "display_status": "Recognized",
                    "customer_name": "Acme Retail",
                    "invoice_date": "2026-04-22",
                    "voucher_type": "Bank receipt",
                    "amount_ttc": "2800.00",
                    "currency": "EUR",
                }
            ],
        },
        approval_url="https://app.keeya.test/teams/approvals/approval_collection_1",
        tasks_url="https://app.keeya.test/teams/tasks",
        save_action_data=None,
        refresh_action_data=None,
        submit_action_data={
            "schema": "approval_draft_card_v1",
            "action_type": "approval.submit_draft",
            "task_id": "task_collection_1",
            "object_id": "approval_collection_1",
            "action_token": "token-safe-fixture",
            "expires_at": "2026-04-28T18:00:00Z",
            "ticket_id": "approval_collection_1",
            "ticket_version": 4,
            "actor_id": "teams-user-sales",
        },
    )

    dumped = json.dumps(card, ensure_ascii=False)
    assert "Customer Collection Approval" in dumped
    assert "Please confirm the customer, purpose, amount, and OCR result." in dumped
    assert "Expense Approval" not in dumped
    assert card["actions"] == [
        {
            "type": "Action.Submit",
            "title": "Submit approval",
            "data": {
                "schema": "approval_draft_card_v1",
                "action_type": "approval.submit_draft",
                "task_id": "task_collection_1",
                "object_id": "approval_collection_1",
                "action_token": "token-safe-fixture",
                "expires_at": "2026-04-28T18:00:00Z",
                "ticket_id": "approval_collection_1",
                "ticket_version": 4,
                "actor_id": "teams-user-sales",
            },
        }
    ]
