"""Teams 审批草稿卡相关行为测试。"""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlparse

from keeya_api.auth.policy import parse_session_identifier
from keeya_api.teams import approval_draft_cards
from keeya_api.teams.approval_draft_cards import (
    _build_approval_detail_open_url,
    execute_approval_draft_card_submission,
)
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import (
    ApprovalTicketContract,
    ApprovalTicketDetailResponseContract,
)
from keeya_domain import (
    ActorType,
    AppRole,
    Channel,
    DataScope,
    LlmViewScope,
    MaskingPolicy,
    RequestSource,
)


def test_build_approval_detail_open_url_points_directly_to_approval_detail(
    monkeypatch,
) -> None:
    """Teams 对话卡片里的查看详情必须直接打开审批详情页，而不是 Approvals 入口。"""

    monkeypatch.setenv("KEEYA_TEAMS_APP_ID", "app-123")

    deeplink = _build_approval_detail_open_url(
        public_web_base_url="https://app.keeya.test",
        ticket_id="approval_draft_1",
    )
    parsed = urlparse(deeplink)
    query = parse_qs(parsed.query)

    assert parsed.scheme == "https"
    assert parsed.netloc == "teams.microsoft.com"
    assert parsed.path == "/l/entity/app-123/keeya-approvals"
    assert query["label"] == ["Approvals"]
    assert query["webUrl"] == ["https://app.keeya.test/teams/approvals/approval_draft_1"]
    assert json.loads(query["context"][0]) == {"subEntityId": "approval_draft_1"}


def test_execute_approval_draft_card_refresh_reloads_draft_ocr_context_first(
    monkeypatch,
) -> None:
    """Teams 草稿卡刷新前必须先同步 draft OCR 快照，否则会继续回旧金额和旧按钮状态。"""

    refresh_calls: list[dict[str, object]] = []

    def fake_refresh_approval_draft_ocr_context(
        *,
        auth_context: AuthContext,
        ticket_id: str,
    ) -> None:
        refresh_calls.append(
            {
                "actor_id": auth_context.actor_id,
                "company_id": auth_context.company_id,
                "ticket_id": ticket_id,
            }
        )

    def fake_get_expense_approval_detail(
        *,
        auth_context: AuthContext,
        ticket_id: str,
    ) -> ApprovalTicketDetailResponseContract:
        assert refresh_calls == [
            {
                "actor_id": "user_employee_upload",
                "company_id": "company_demo",
                "ticket_id": "approval_draft_1",
            }
        ]
        assert auth_context.actor_id == "user_employee_upload"
        assert ticket_id == "approval_draft_1"
        return ApprovalTicketDetailResponseContract(
            ticket=ApprovalTicketContract(
                id=ticket_id,
                company_id="company_demo",
                ticket_type="expense",
                source_doc_id="source_file_1",
                status="draft",
                current_node="applicant_draft",
                applicant_id="user_employee_upload",
                amount_minor=2260,
                currency="EUR",
                source_channel="team_bot",
                ticket_version=5,
            ),
            action_logs=[],
            rule_hits=[],
            workflow_context={
                "purpose_description": "服务端最新用途",
                "ocr_evidence_items": [
                    {
                        "source_file_id": "source_file_1",
                        "source_name": "Rekins_469660 Portugal.pdf",
                        "file_type": "pdf",
                        "mime_type": "application/pdf",
                        "evidence_status": "confirmed",
                        "supplier_name": "商户 待补充",
                        "invoice_date": "2019-08-14",
                        "amount_ttc": "22.60",
                        "currency": "EUR",
                        "voucher_type": "receipt",
                    }
                ],
                "available_actions": [],
                "action_token_valid": False,
            },
        )

    monkeypatch.setattr(
        approval_draft_cards,
        "refresh_approval_draft_ocr_context",
        fake_refresh_approval_draft_ocr_context,
        raising=False,
    )
    monkeypatch.setattr(
        approval_draft_cards,
        "get_expense_approval_detail",
        fake_get_expense_approval_detail,
    )

    summary, card = execute_approval_draft_card_submission(
        auth_context=_teams_employee_auth_context(),
        actor_teams_user_id="teams-user-employee-upload",
        applicant_display_name="Employee Upload",
        submission=approval_draft_cards.ApprovalDraftCardSubmission(
            action_type="approval.refresh_draft",
            ticket_id="approval_draft_1",
            ticket_version=1,
            actor_id="teams-user-employee-upload",
            amount_minor=999999,
            purpose_description="本地未保存",
        ),
        public_web_base_url="https://app.keeya.test",
    )

    dumped_card = json.dumps(card, ensure_ascii=False)

    assert summary == "已刷新到最新审批单状态。"
    assert "服务端最新用途" in dumped_card
    assert "本地未保存" not in dumped_card
    assert "22.60" in dumped_card
    assert "提交审批" in dumped_card
    assert "刷新审批单" in dumped_card


def test_execute_approval_draft_card_refresh_keeps_french_locale_for_updated_card(
    monkeypatch,
) -> None:
    """Teams 手动刷新若命中法语 locale，摘要与卡片文案都必须保持法语。"""

    def fake_refresh_approval_draft_ocr_context(
        *,
        auth_context: AuthContext,
        ticket_id: str,
    ) -> None:
        assert auth_context.actor_id == "user_employee_upload"
        assert ticket_id == "approval_draft_fr_1"

    def fake_get_expense_approval_detail(
        *,
        auth_context: AuthContext,
        ticket_id: str,
    ) -> ApprovalTicketDetailResponseContract:
        assert auth_context.actor_id == "user_employee_upload"
        assert ticket_id == "approval_draft_fr_1"
        return ApprovalTicketDetailResponseContract(
            ticket=ApprovalTicketContract(
                id=ticket_id,
                company_id="company_demo",
                ticket_type="expense",
                source_doc_id="source_file_1",
                status="draft",
                current_node="applicant_draft",
                applicant_id="user_employee_upload",
                amount_minor=2260,
                currency="EUR",
                source_channel="team_bot",
                ticket_version=5,
            ),
            action_logs=[],
            rule_hits=[],
            workflow_context={
                "locale": "fr-FR",
                "purpose_description": "Déjeuner client",
                "ocr_evidence_items": [
                    {
                        "source_file_id": "source_file_1",
                        "source_name": "Rekins_469660 Portugal.pdf",
                        "file_type": "pdf",
                        "mime_type": "application/pdf",
                        "evidence_status": "missing_ocr_result",
                    }
                ],
                "available_actions": [],
                "action_token_valid": False,
            },
        )

    monkeypatch.setattr(
        approval_draft_cards,
        "refresh_approval_draft_ocr_context",
        fake_refresh_approval_draft_ocr_context,
        raising=False,
    )
    monkeypatch.setattr(
        approval_draft_cards,
        "get_expense_approval_detail",
        fake_get_expense_approval_detail,
    )

    summary, card = execute_approval_draft_card_submission(
        auth_context=_teams_employee_auth_context(),
        actor_teams_user_id="teams-user-employee-upload",
        applicant_display_name="Jean Dupont",
        submission=approval_draft_cards.ApprovalDraftCardSubmission(
            action_type="approval.refresh_draft",
            ticket_id="approval_draft_fr_1",
            ticket_version=1,
            actor_id="teams-user-employee-upload",
            amount_minor=None,
            purpose_description=None,
        ),
        public_web_base_url="https://app.keeya.test",
    )

    dumped_card = json.dumps(card, ensure_ascii=False)

    assert summary == "La carte d'approbation a été actualisée."
    assert "Approbation de note de frais" in dumped_card
    assert "Demandeur" in dumped_card
    assert "Actualiser l'approbation" in dumped_card
    assert "En cours" in dumped_card
    assert "刷新审批单" not in dumped_card


def _teams_employee_auth_context() -> AuthContext:
    return AuthContext(
        user_id="user_employee_upload",
        actor_id="user_employee_upload",
        actor_type=ActorType.USER,
        company_id="company_demo",
        role=AppRole.EMPLOYEE,
        data_scope=DataScope.SELF_ONLY,
        allowed_actions=["expense.submit"],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.PARTIAL_MASK,
        channel=Channel.TEAM_BOT,
        session_id=parse_session_identifier("teams:chat:employee-upload", Channel.TEAM_BOT),
        request_source=RequestSource.BOT_CARD,
        share_scope=None,
    )
