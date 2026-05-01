"""Teams 审批草稿卡的动作编排与卡片构造。"""

from __future__ import annotations

import json
from collections.abc import Mapping
from os import environ
from urllib.parse import quote, urlencode

from fastapi import HTTPException

from keeya_api.application.approval import get_expense_approval_detail
from keeya_api.application.approval_submission_intake import (
    refresh_approval_draft_ocr_context,
    save_approval_draft,
    submit_approval_draft,
)
from keeya_api.application.approval_submit_card_mapper import (
    build_approval_submit_card_from_detail_response,
    build_approval_submit_card_from_draft_response,
)
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import ApprovalSubmitDraftRequestContract
from keeya_teams_bot.approval_card_i18n import approval_card_copy
from keeya_teams_bot.approval_draft_card_payload import (
    ApprovalDraftCardSubmission,
    build_approval_draft_card_action_data,
)
from keeya_teams_bot.cards import build_approval_submit_adaptive_card
from keeya_teams_bot.runtime import build_public_web_url

_TEAMS_APPROVALS_TAB_ENTITY_ID = "keeya-approvals"
_TEAMS_APPROVALS_TAB_LABEL = "Approvals"


def build_initial_approval_draft_card(
    *,
    actor_teams_user_id: str,
    applicant_display_name: str | None,
    approval_submit_card: Mapping[str, object],
    public_web_base_url: str | None,
) -> dict[str, object]:
    """把 orchestrator 输出的 approval_submit_card 包装成 Teams 卡。"""

    ticket_id = _ticket_id(approval_submit_card)
    ticket_version = _ticket_version(approval_submit_card)
    return _build_teams_card(
        actor_teams_user_id=actor_teams_user_id,
        applicant_display_name=applicant_display_name,
        approval_submit_card=approval_submit_card,
        approval_url=_build_approval_detail_open_url(
            public_web_base_url=public_web_base_url,
            ticket_id=ticket_id,
        ),
        ticket_id=ticket_id,
        ticket_version=ticket_version,
    )


def execute_approval_draft_card_submission(
    *,
    auth_context: AuthContext,
    actor_teams_user_id: str,
    applicant_display_name: str | None,
    submission: ApprovalDraftCardSubmission,
    public_web_base_url: str | None,
) -> tuple[str, dict[str, object]]:
    """执行 Teams 审批草稿卡动作，并返回新的摘要与 Adaptive Card。"""

    request = ApprovalSubmitDraftRequestContract(
        ticket_version=submission.ticket_version,
        purpose_description=submission.purpose_description,
        amount_minor=submission.amount_minor,
    )
    if submission.action_type == "approval.draft_save":
        response = save_approval_draft(
            auth_context=auth_context,
            ticket_id=submission.ticket_id,
            request=request,
        )
        approval_submit_card = build_approval_submit_card_from_draft_response(response)
        copy = approval_card_copy(approval_submit_card.get("locale"))
        return (
            copy["summary_saved_draft"],
            _build_teams_card(
                actor_teams_user_id=actor_teams_user_id,
                applicant_display_name=applicant_display_name,
                approval_submit_card=approval_submit_card,
                approval_url=_build_approval_detail_open_url(
                    public_web_base_url=public_web_base_url,
                    ticket_id=submission.ticket_id,
                ),
                ticket_id=submission.ticket_id,
                ticket_version=_ticket_version(approval_submit_card),
            ),
        )
    if submission.action_type == "approval.refresh_draft":
        # 中文注释：
        # 刷新动作是“放弃卡面当前未保存输入，重新拉 canonical detail 覆盖展示”，
        # 不能调用 save/submit，否则会把用户本地临时编辑意外落库或推进状态机。
        detail = load_latest_approval_detail_for_card(
            auth_context=auth_context,
            ticket_id=submission.ticket_id,
        )
        approval_submit_card = build_approval_submit_card_from_detail_response(detail)
        copy = approval_card_copy(approval_submit_card.get("locale"))
        return (
            copy["summary_refreshed"],
            _build_teams_card(
                actor_teams_user_id=actor_teams_user_id,
                applicant_display_name=applicant_display_name,
                approval_submit_card=approval_submit_card,
                approval_url=_build_approval_detail_open_url(
                    public_web_base_url=public_web_base_url,
                    ticket_id=submission.ticket_id,
                ),
                ticket_id=submission.ticket_id,
                ticket_version=_ticket_version(approval_submit_card),
            ),
        )

    submit_approval_draft(
        auth_context=auth_context,
        ticket_id=submission.ticket_id,
        request=request,
    )
    detail = load_latest_approval_detail_for_card(
        auth_context=auth_context,
        ticket_id=submission.ticket_id,
    )
    approval_submit_card = build_approval_submit_card_from_detail_response(detail)
    return (
        _submitted_summary(approval_submit_card),
        _build_teams_card(
            actor_teams_user_id=actor_teams_user_id,
            applicant_display_name=applicant_display_name,
            approval_submit_card=approval_submit_card,
            approval_url=_build_approval_detail_open_url(
                public_web_base_url=public_web_base_url,
                ticket_id=submission.ticket_id,
            ),
            ticket_id=submission.ticket_id,
            ticket_version=_ticket_version(approval_submit_card),
        ),
    )


def build_failed_approval_draft_card(
    *,
    auth_context: AuthContext,
    actor_teams_user_id: str,
    applicant_display_name: str | None,
    ticket_id: str,
    public_web_base_url: str | None,
    error: HTTPException,
) -> tuple[str, dict[str, object]] | None:
    """草稿动作失败时，尽量回一张当前最新状态卡而不是只回错误文本。"""

    try:
        detail = load_latest_approval_detail_for_card(
            auth_context=auth_context,
            ticket_id=ticket_id,
        )
    except HTTPException:
        return None
    approval_submit_card = build_approval_submit_card_from_detail_response(detail)
    return (
        _error_summary(error, locale=approval_submit_card.get("locale")),
        _build_teams_card(
            actor_teams_user_id=actor_teams_user_id,
            applicant_display_name=applicant_display_name,
            approval_submit_card=approval_submit_card,
            approval_url=_build_approval_detail_open_url(
                public_web_base_url=public_web_base_url,
                ticket_id=ticket_id,
            ),
            ticket_id=ticket_id,
            ticket_version=_ticket_version(approval_submit_card),
        ),
    )


def load_latest_approval_detail_for_card(
    *,
    auth_context: AuthContext,
    ticket_id: str,
):
    """读取 Teams 审批卡最新 detail 前，先把 draft OCR 快照同步到 canonical 草稿。"""

    # 中文注释：
    # `/api/approvals/{ticket_id}` 路由在返回详情前会先 refresh draft OCR context，
    # 这样处理中凭证完成后，ticket.amount_minor、draft_missing_fields 和 evidence rows
    # 会一起晋升成最新草稿事实。Teams card 直接调用 application service 时也必须复用
    # 同一前置刷新；否则手动“刷新审批单”或后台自动回刷都可能继续看到 0 金额和缺失 submit_action。
    refresh_approval_draft_ocr_context(
        auth_context=auth_context,
        ticket_id=ticket_id,
    )
    return get_expense_approval_detail(auth_context=auth_context, ticket_id=ticket_id)


def _build_teams_card(
    *,
    actor_teams_user_id: str,
    applicant_display_name: str | None,
    approval_submit_card: Mapping[str, object],
    approval_url: str,
    ticket_id: str,
    ticket_version: int,
) -> dict[str, object]:
    status = _string_or_none(approval_submit_card.get("status")) or "draft"
    submit_action_data = None
    refresh_action_data = None
    if status != "closed":
        # 中文注释：
        # “刷新审批单”不再只属于草稿态。用户要求提交后遇到 OCR、审批节点或审批结果
        # 变化时，也能主动把 canonical detail 同步回当前 Teams 卡，因此除了已关闭
        # 的终态外，所有卡片都复用同一套 refresh submit payload。
        refresh_action_data = build_approval_draft_card_action_data(
            action_type="approval.refresh_draft",
            ticket_id=ticket_id,
            ticket_version=ticket_version,
            actor_id=actor_teams_user_id,
        )
    if status == "draft":
        # 中文注释：
        # 草稿态卡片继续同时承载“最终提交”和“手动刷新”两个受控动作；只有
        # `approval.submit_draft` 会推进审批状态机，刷新始终只是重新读取服务端真相。
        submit_action_data = build_approval_draft_card_action_data(
            action_type="approval.submit_draft",
            ticket_id=ticket_id,
            ticket_version=ticket_version,
            actor_id=actor_teams_user_id,
        )
    return build_approval_submit_adaptive_card(
        applicant_display_name=applicant_display_name,
        approval_submit_card=approval_submit_card,
        approval_url=approval_url,
        tasks_url=None,
        # 中文注释：Teams 审批卡已不再暴露“保存草稿”按钮，只保留最终提交动作。
        save_action_data=None,
        refresh_action_data=refresh_action_data,
        submit_action_data=submit_action_data,
    )


def _build_approval_detail_open_url(
    *,
    public_web_base_url: str | None,
    ticket_id: str,
) -> str:
    """生成 Teams 审批详情入口。

    中文说明：
    用户要求点击卡片后直接在 Teams 内打开审批详情，因此这里优先把按钮地址
    组装成 Teams Personal App deeplink；若当前环境没有配置 Teams app id，
    则退回到原来的 Web 详情地址，避免本地或测试环境下按钮彻底失效。
    """

    detail_url = build_public_web_url(
        public_web_base_url,
        f"/teams/approvals/{ticket_id}",
    )
    teams_app_id = (environ.get("KEEYA_TEAMS_APP_ID") or "").strip()
    if not teams_app_id or not detail_url.startswith(("http://", "https://")):
        return detail_url

    # 中文注释：
    # Teams deeplink 固定进入 approvals hosted tab，具体审批单 id 则通过
    # `context.subEntityId` 传递给宿主。这样不会把审批单 id 混进 tab 的 entity id，
    # 也不需要为每张审批单注册单独的 Teams tab。
    query = urlencode(
        {
            "webUrl": detail_url,
            "label": _TEAMS_APPROVALS_TAB_LABEL,
            "context": json.dumps({"subEntityId": ticket_id}, separators=(",", ":")),
        }
    )
    return (
        "https://teams.microsoft.com/l/entity/"
        f"{quote(teams_app_id, safe='')}/{quote(_TEAMS_APPROVALS_TAB_ENTITY_ID, safe='')}?{query}"
    )


def _submitted_summary(approval_submit_card: Mapping[str, object]) -> str:
    copy = approval_card_copy(approval_submit_card.get("locale"))
    status = _string_or_none(approval_submit_card.get("status")) or ""
    if status == "pending_supplemental":
        return copy["summary_submitted_supplemental"]
    if status in {"pending_department_head", "pending_finance", "pending_owner"}:
        return copy["summary_submitted_in_review"]
    if status == "approved":
        return copy["summary_submitted_approved"]
    if status == "rejected":
        return copy["summary_submitted_rejected"]
    if status == "closed":
        return copy["summary_closed"]
    return copy["summary_status_updated"]


def _error_summary(error: HTTPException, *, locale: object) -> str:
    copy = approval_card_copy(locale)
    detail = error.detail
    if isinstance(detail, str):
        return detail
    if isinstance(detail, Mapping):
        reason_code = _string_or_none(detail.get("reason_code"))
        if reason_code == "approval_ticket_version_conflict":
            return copy["error_version_conflict"]
        if reason_code == "approval_draft_ocr_not_ready":
            return copy["error_ocr_not_ready"]
        if reason_code == "approval_draft_missing_fields":
            return copy["error_missing_fields"]
    return copy["error_generic"]


def _ticket_id(approval_submit_card: Mapping[str, object]) -> str:
    return _string_or_none(
        approval_submit_card.get("ticket_id") or approval_submit_card.get("approval_ticket_id")
    ) or "approval_draft"


def _ticket_version(approval_submit_card: Mapping[str, object]) -> int:
    value = approval_submit_card.get("ticket_version")
    if isinstance(value, bool):
        return 1
    if isinstance(value, int):
        return value if value >= 1 else 1
    if isinstance(value, float):
        parsed = int(value)
        return parsed if parsed >= 1 else 1
    if isinstance(value, str) and value.strip():
        try:
            parsed = int(value.strip())
        except ValueError:
            return 1
        return parsed if parsed >= 1 else 1
    submit_action = approval_submit_card.get("submit_action")
    if isinstance(submit_action, Mapping):
        submit_version = submit_action.get("ticket_version")
        if isinstance(submit_version, int) and submit_version >= 1:
            return submit_version
    return 1


def _string_or_none(value: object) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None
