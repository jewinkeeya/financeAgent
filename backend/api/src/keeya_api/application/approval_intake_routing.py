"""Main Chat 审批准备意图识别与本地工具编排。

本模块只负责把聊天入口的“报销 / 外部服务购买 / 回款”意图收敛成受控草稿
intake 调用。金额、供应商、日期、币种、OCR 状态等业务事实仍由
20260422-02 的 `approval_submission_intake` 从持久化 source_file 与
OCR evidence 中读取；未 confirmed 的证据只能成为卡片状态和缺失项解释，
不能从聊天文本或 preview 推断。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from fastapi import HTTPException

from keeya_api.application import (
    approval_external_service_purchase,
    approval_submission_intake,
    chat_attachment_context,
)
from keeya_api.application.prompt_dispatch import (
    extract_attachment_intake_context,
    extract_latest_user_message,
)
from keeya_api.infra.source_file_store import load_source_file_for_company
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import ApprovalDraftIntakeRequestContract
from keeya_teams_bot.approval_card_i18n import (
    approval_card_evidence_display_status,
    resolve_approval_card_locale,
)

APPROVAL_INTAKE_MODULE_HINT = "approval_intake"
APPROVAL_INTAKE_PROMPT_ID = "approval_intake.prepare_approval_submission_card"
PREPARE_APPROVAL_SUBMISSION_CARD_TOOL = "prepare_approval_submission_card"

EXPENSE_CLAIM_ROUTE = "expense_claim"
SERVICE_PURCHASE_ROUTE = "service_purchase_request"
COLLECTION_APPROVAL_ROUTE = "customer_collection_request"
REVENUE_RECOGNITION_RESERVED_ROUTE = "revenue_recognition_reserved"
REVENUE_RECOGNITION_RESERVED_REASON = "revenue_recognition_future_reserved"
AMBIGUOUS_PAYMENT_ROUTE = "ambiguous_payment"
ApprovalIntent = Literal["expense", "external_service_purchase", "customer_collection"]

_EXPENSE_KEYWORDS = (
    # 中文注释：关键词只识别审批类型，不抽取金额、日期或商户事实。
    # 法语覆盖欧洲 demo 的自然报销表达，避免 fr-FR 用户上传凭证后掉回普通 OCR。
    "报销",
    "reimburse",
    "reimbursement",
    "expense claim",
    "claim expense",
    "expense reimbursement",
    "rembourser",
    "remboursement",
    "note de frais",
    "frais professionnel",
    "frais professionnels",
    "dépense professionnelle",
    "depense professionnelle",
    "dépense avancée",
    "depense avancee",
    "avance de frais",
    "avance personnelle",
    "remboursement salarié",
    "remboursement salarie",
    "payée personnellement",
    "payee personnellement",
    "dépense de déplacement",
    "depense de deplacement",
)
_SERVICE_PURCHASE_KEYWORDS = (
    # 中文注释：外部服务购买以供应商/订阅/云服务/咨询等语义触发。
    # 不加入法语通用 `paiement`，避免把 `paiement reçu` 这类回款表达误分到付款审批。
    "外部服务",
    "服务购买",
    "购买服务",
    "供应商",
    "服务费",
    "云服务",
    "咨询服务",
    "软件订阅",
    "external service",
    "service purchase",
    "pay vendor",
    "pay supplier",
    "vendor payment",
    "supplier payment",
    "service fee",
    "subscription",
    "software subscription",
    "achat de service",
    "service externe",
    "services externes",
    "service fournisseur",
    "frais de service",
    "paiement fournisseur",
    "payer le fournisseur",
    "fournisseur",
    "prestataire",
    "abonnement logiciel",
    "abonnement",
    "renouvellement logiciel",
    "service cloud",
    "service de conseil",
    "cabinet de conseil",
    "honoraires de conseil",
    "consultant externe",
    "facture de consultant",
    "prestation externalisée",
    "prestation externalisee",
    "consulting",
)
_COLLECTION_KEYWORDS = (
    # 中文：回款相关
    "回款",
    "收款",
    "到账确认",
    "应收核销",
    "客户回款",
    # 英文
    "customer collection",
    "payment received",
    "receivable",
    "incoming payment",
    # 法文
    "encaissement",
    "recouvrement",
    "paiement reçu",
)
_PAYMENT_KEYWORDS = ("付款", "支付", "payment", "pay ")
# 中文注释：收入确认仍不进入当前审批 executor，但必须显式路由为 reserved，
# 避免用户上传文件后同轮请求静默 fallback 到 invoice OCR task 输出。
_REVENUE_RECOGNITION_KEYWORDS = ("收入", "revenue")
_DECISION_KEYWORDS = (
    "approve",
    "reject",
    "return for supplement",
    "批准",
    "驳回",
    "退回",
)
_SOURCE_FILE_ID_KEYS = ("source_file_id", "sourceFileId", "file_id", "fileId")
_SOURCE_FILE_IDS_KEYS = ("source_file_ids", "sourceFileIds")

# 中文注释：`approval_intake_text` 是后端直接发给 Main Chat 的确定性摘要，
# 不会再经过前端 `useTranslations` 二次翻译。因此这里需要维护一份最小可控的
# locale 文案表，保证 `en-US` / `fr-FR` 会立即跟随当前语言。
# 当前产品不支持中文审批卡，所以 locale 缺失或未知时必须回退英文，
# 不能继续退回历史遗留的中文默认值。
_APPROVAL_INTAKE_COPY = {
    "en-US": {
        "existing_closed": (
            "This evidence is already linked to a closed approval. "
            "Current status: {state_text}. "
            "The system did not create a new draft or resubmit it."
        ),
        "existing_submitted": (
            "This evidence is already linked to an approval that has already been submitted "
            "and is currently {state_text}. "
            "The system did not create a new draft or resubmit it."
        ),
        "existing_terminal": (
            "This evidence is already linked to an approval that is {state_text}. "
            "The system did not create a new draft or resubmit it."
        ),
        "fallback_blocked": (
            "I cannot prepare the approval right now. "
            "Reason: {reason_code}. "
            "The system did not submit an approval or execute any payment."
        ),
        "revenue_recognition_reserved": (
            "Revenue recognition approval is not available in this release. "
            "Use customer collection approval only when you need to verify received funds "
            "or receivable settlement. The system did not create an approval draft, "
            "submit an approval, or treat the uploaded file as a revenue approval result."
        ),
        "needs_input_ambiguous": (
            "I can prepare an approval draft, but I still need a registered evidence file "
            "and confirmation that this is an expense claim or an external service purchase."
        ),
        "needs_input_expense_file": (
            "I understand that you want to start an expense approval, "
            "but I still need the registered evidence file first."
        ),
        "needs_input_intent": (
            "I already have the registered evidence file, "
            "but I still need you to confirm whether this is an expense claim "
            "or an external service purchase."
        ),
        "needs_input_other": (
            "I can prepare the approval draft, "
            "but I still need the remaining information for this approval."
        ),
        "needs_input_service_file": (
            "I understand that you want to start an external service purchase approval, "
            "but I still need the registered evidence file first."
        ),
        "needs_input_collection_file": (
            "I understand that you want to submit a customer collection approval, "
            "but I still need the registered payment receipt or receivable document first."
        ),
        "state_closed": "closed",
        "state_default": "in the approval flow",
        "state_department_review": "under department review",
        "state_pending_finance": "under finance review",
        "state_pending_owner": "under owner review",
        "state_pending_supplemental": "awaiting supporting materials",
        "state_posted": "posted",
        "state_rejected": "rejected",
        "state_terminal_approved": "approved",
        "success_draft_ready": (
            "I put together an approval draft from the uploaded materials. "
            "Please review it before submitting."
        ),
        "success_draft_review_needed": (
            "I put together an approval draft from the uploaded materials. "
            "Please review it before submitting. "
            "The ticket is still a draft. Some evidence still needs confirmation, "
            "and the system has not submitted a formal approval."
        ),
    },
    "fr-FR": {
        "existing_closed": (
            "Ce justificatif est déjà lié à une approbation clôturée. "
            "Statut actuel : {state_text}. "
            "Le système n'a pas créé de nouveau brouillon ni renvoyé l'approbation."
        ),
        "existing_submitted": (
            "Ce justificatif est déjà lié à une approbation déjà soumise "
            "et actuellement {state_text}. "
            "Le système n'a pas créé de nouveau brouillon ni renvoyé l'approbation."
        ),
        "existing_terminal": (
            "Ce justificatif est déjà lié à une approbation {state_text}. "
            "Le système n'a pas créé de nouveau brouillon ni renvoyé l'approbation."
        ),
        "fallback_blocked": (
            "Je ne peux pas préparer cette approbation pour le moment. "
            "Raison : {reason_code}. "
            "Le système n'a ni soumis d'approbation ni exécuté de paiement."
        ),
        "revenue_recognition_reserved": (
            "L'approbation de reconnaissance du chiffre d'affaires n'est pas disponible "
            "dans cette version. Utilisez l'approbation d'encaissement client uniquement "
            "pour vérifier les fonds reçus ou le lettrage des créances. Le système n'a "
            "créé aucun brouillon d'approbation, n'a soumis aucune approbation et n'a pas "
            "traité le fichier envoyé comme un résultat d'approbation de revenu."
        ),
        "needs_input_ambiguous": (
            "Je peux préparer un brouillon d'approbation, "
            "mais il me faut encore un justificatif enregistré "
            "et la confirmation qu'il s'agit d'une note de frais "
            "ou d'un achat de service externe."
        ),
        "needs_input_expense_file": (
            "J'ai compris que vous vouliez lancer une approbation de note de frais, "
            "mais il me faut d'abord le justificatif enregistré."
        ),
        "needs_input_intent": (
            "J'ai déjà le justificatif enregistré, "
            "mais j'ai encore besoin de savoir s'il s'agit d'une note de frais "
            "ou d'un achat de service externe."
        ),
        "needs_input_other": (
            "Je peux préparer le brouillon d'approbation, "
            "mais il manque encore des informations pour cette demande."
        ),
        "needs_input_service_file": (
            "J'ai compris que vous vouliez lancer une approbation d'achat de service externe, "
            "mais il me faut d'abord le justificatif enregistré."
        ),
        "needs_input_collection_file": (
            "J'ai compris que vous souhaitez soumettre un encaissement client, "
            "mais il me faut d'abord le justificatif de paiement ou la pièce "
            "à recevoir enregistrée."
        ),
        "state_closed": "clôturée",
        "state_default": "dans le circuit d'approbation",
        "state_department_review": "en revue département",
        "state_pending_finance": "en revue finance",
        "state_pending_owner": "en revue dirigeant",
        "state_pending_supplemental": "en attente de pièces complémentaires",
        "state_posted": "comptabilisée",
        "state_rejected": "rejetée",
        "state_terminal_approved": "approuvée",
        "success_draft_ready": (
            "J'ai préparé un brouillon d'approbation à partir des pièces envoyées. "
            "Veuillez le relire avant de le soumettre."
        ),
        "success_draft_review_needed": (
            "J'ai préparé un brouillon d'approbation à partir des pièces envoyées. "
            "Veuillez le relire avant de le soumettre. "
            "La demande est encore au statut brouillon. "
            "Certains justificatifs doivent encore être confirmés "
            "et le système n'a pas soumis d'approbation formelle."
        ),
    },
    "zh-CN": {
        "existing_closed": (
            "这张凭证已关联到一张已结束的审批单，当前状态为{state_text}。"
            "系统没有创建新的审批草稿，也没有重复提交。"
        ),
        "existing_submitted": (
            "这张凭证已关联到一张已提交审批单，当前处于{state_text}。"
            "系统没有创建新的审批草稿，也没有重复提交。"
        ),
        "existing_terminal": (
            "这张凭证已关联到一张{state_text}的审批单。"
            "系统没有创建新的审批草稿，也没有重复提交。"
        ),
        "fallback_blocked": (
            "我暂时不能整理审批单。原因：{reason_code}。"
            "系统没有提交审批，也没有执行付款。"
        ),
        "revenue_recognition_reserved": (
            "收入确认审批当前版本暂未开放。只有需要核实客户回款到账或应收核销时，"
            "才应使用回款审批。系统没有创建审批草稿、没有提交审批，也没有把上传文件"
            "当作收入确认审批结果。"
        ),
        "needs_input_ambiguous": (
            "我可以整理审批单，但还需要先收到已登记的凭证文件，"
            "并确认这是报销还是外部服务购买。"
        ),
        "needs_input_expense_file": (
            "我已经识别到你要发起报销审批，但还需要先收到已登记的凭证文件。"
        ),
        "needs_input_intent": (
            "我已经收到已登记的凭证文件，但还需要你明确这是报销还是外部服务购买。"
        ),
        "needs_input_other": "我可以整理审批单，但还需要补齐当前审批准备所需的信息。",
        "needs_input_service_file": (
            "我已经识别到你要发起外部服务购买审批，但还需要先收到已登记的凭证文件。"
        ),
        "needs_input_collection_file": (
            "我已经识别到你要提交回款审批，但还需要先收到已登记的到账凭证或应收单据。"
        ),
        "state_closed": "已关闭",
        "state_default": "审批流程中",
        "state_department_review": "部门审批中",
        "state_pending_finance": "财务审批中",
        "state_pending_owner": "负责人审批中",
        "state_pending_supplemental": "补充材料中",
        "state_posted": "已入账",
        "state_rejected": "已驳回",
        "state_terminal_approved": "已通过",
        "success_draft_ready": "我已根据上传材料整理出一张审批单，请确认后提交。",
        "success_draft_review_needed": (
            "我已根据上传材料整理出一张审批单，请确认后提交。"
            "当前仍是草稿；部分凭证需要核实确认，系统没有提交正式审批。"
        ),
    },
}


@dataclass(frozen=True, slots=True)
class ApprovalIntakeRoute:
    """Main Chat 审批准备的受控路由结果。"""

    approval_route: str
    service_approval_intent: ApprovalIntent | None
    reason_code: str


def detect_approval_intake_route(
    user_message: str,
    *,
    has_source_file: bool,
) -> ApprovalIntakeRoute | None:
    """从自由文本中只识别受控审批准备意图。

    中文注释：这里不抽取金额、供应商、日期等事实字段；关键词只决定
    route label。真正草稿字段由 02 service 读取 confirmed OCR evidence。
    """

    normalized = user_message.strip()
    lowered = normalized.lower()
    if not normalized:
        return None
    if _contains_any(normalized, lowered, _REVENUE_RECOGNITION_KEYWORDS):
        # 中文注释：收入确认不是当前可提交审批类型，但仍要显式阻断。
        # 返回 reserved route 可以阻止 Main Chat 在有附件时把同一轮请求继续
        # 当成普通 OCR 任务回复，避免用户误以为 OCR 结果就是收入确认审批结果。
        return ApprovalIntakeRoute(
            approval_route=REVENUE_RECOGNITION_RESERVED_ROUTE,
            service_approval_intent=None,
            reason_code=REVENUE_RECOGNITION_RESERVED_REASON,
        )
    if _contains_any(normalized, lowered, _DECISION_KEYWORDS):
        return None
    if _contains_any(normalized, lowered, _EXPENSE_KEYWORDS):
        return ApprovalIntakeRoute(
            approval_route=EXPENSE_CLAIM_ROUTE,
            service_approval_intent="expense",
            reason_code="expense_claim_detected",
        )
    if _contains_any(normalized, lowered, _COLLECTION_KEYWORDS):
        # 中文注释：回款意图不依赖 has_source_file 条件（到账凭证可能稍后上传）。
        return ApprovalIntakeRoute(
            approval_route=COLLECTION_APPROVAL_ROUTE,
            service_approval_intent="customer_collection",
            reason_code="customer_collection_request_detected",
        )
    if _contains_any(normalized, lowered, _SERVICE_PURCHASE_KEYWORDS):
        return ApprovalIntakeRoute(
            approval_route=SERVICE_PURCHASE_ROUTE,
            service_approval_intent="external_service_purchase",
            reason_code="service_purchase_request_detected",
        )
    if _contains_any(normalized, lowered, _PAYMENT_KEYWORDS):
        if has_source_file:
            return ApprovalIntakeRoute(
                approval_route=SERVICE_PURCHASE_ROUTE,
                service_approval_intent="external_service_purchase",
                reason_code="payment_mapped_to_service_purchase",
            )
        return ApprovalIntakeRoute(
            approval_route=AMBIGUOUS_PAYMENT_ROUTE,
            service_approval_intent=None,
            reason_code="payment_context_required",
        )
    return None


def prepare_approval_submission_card(
    *,
    auth_context: AuthContext,
    request_payload: Mapping[str, object],
    arguments: Mapping[str, object],
    route: ApprovalIntakeRoute | None = None,
    bound_source_file_id: str | None = None,
) -> dict[str, object]:
    """调用 02 service 准备审批草稿卡片，并返回 Main Chat 安全 payload。"""

    resolved_locale = _request_locale(arguments, request_payload)
    if (
        route is not None
        and route.approval_route == REVENUE_RECOGNITION_RESERVED_ROUTE
    ):
        # 中文注释：收入确认 Future Reserved 是产品范围门禁，不应继续检查
        # expense.submit 权限、source_file 或 OCR 状态；这些都不是该请求被阻断的原因。
        return _blocked_payload(
            reason_code=REVENUE_RECOGNITION_RESERVED_REASON,
            approval_route=REVENUE_RECOGNITION_RESERVED_ROUTE,
            locale=resolved_locale,
        )
    if "expense.submit" not in set(auth_context.allowed_actions):
        return _blocked_payload(
            reason_code="approval_intake_submit_permission_required",
            approval_route=_route_label(route, arguments),
            locale=resolved_locale,
        )

    argument_source_file_id = _optional_string(arguments.get("source_file_id"))
    context_source_file_ids = _bound_source_file_ids(
        request_payload,
        auth_context=auth_context,
        allow_recent_fallback=argument_source_file_id is None,
        bound_source_file_id=bound_source_file_id,
    )
    context_source_file_id = context_source_file_ids[0] if context_source_file_ids else None
    if (
        context_source_file_id is not None
        and argument_source_file_id is not None
        and argument_source_file_id not in context_source_file_ids
    ):
        return _rejected_payload(
            reason_code="source_file_context_mismatch",
            approval_route=_route_label(route, arguments),
            locale=resolved_locale,
        )

    if context_source_file_id is None and argument_source_file_id is not None:
        return _rejected_payload(
            reason_code="source_file_context_required",
            approval_route=_route_label(route, arguments),
            locale=resolved_locale,
        )

    source_file_id = context_source_file_id
    if source_file_id is None:
        return _needs_input_payload(
            reason_code="approval_intake_source_file_required",
            approval_route=_route_label(route, arguments),
            locale=resolved_locale,
        )

    resolved_route = route or _route_from_arguments(
        arguments,
        request_payload,
        bound_source_file_id=source_file_id,
    )
    if resolved_route is None or resolved_route.service_approval_intent is None:
        return _needs_input_payload(
            reason_code="approval_intake_intent_required",
            approval_route=AMBIGUOUS_PAYMENT_ROUTE,
            locale=resolved_locale,
            source_file_id=source_file_id,
        )

    purpose_description = _purpose_description(arguments, request_payload)
    try:
        response = approval_submission_intake.create_approval_draft_from_ocr(
            auth_context=auth_context,
            request=ApprovalDraftIntakeRequestContract(
                source_file_id=source_file_id,
                source_file_ids=list(context_source_file_ids),
                approval_request_instance_id=_approval_request_instance_id(request_payload),
                approval_intent=resolved_route.service_approval_intent,
                purpose_description=purpose_description,
                # 中文注释：审批草稿需要持久化当前 locale，后续 Main Chat 历史恢复、
                # canonical detail 刷新和 Teams/Card bridge 才能在没有聊天原文的情况下
                # 继续输出一致语言，而不是重新退回默认中文。
                locale=resolved_locale,
            ),
        )
    except HTTPException as exc:
        return _http_exception_payload(
            exc,
            approval_route=resolved_route.approval_route,
            approval_intent=resolved_route.service_approval_intent,
            locale=resolved_locale,
            source_file_id=source_file_id,
        )

    response_payload = response.model_dump(mode="json")
    approval_submit_card = _approval_submit_card_payload(response_payload)
    approval_submit_card = _with_attachment_display_metadata(
        approval_submit_card,
        auth_context=auth_context,
        request_payload=request_payload,
    )
    return {
        "status": "success",
        "reply_kind": "approval_preparation_card",
        "approval_route": resolved_route.approval_route,
        "approval_intent": resolved_route.service_approval_intent,
        "source_file_id": source_file_id,
        "source_file_ids": list(context_source_file_ids),
        "locale": resolved_locale,
        "approval_draft": response_payload,
        "approval_submit_card": approval_submit_card,
        "formal_approval_submitted": False,
        "payment_executed": False,
        "prd09_side_effect": False,
        "business_result_generated": False,
    }


def approval_intake_text(payload: Mapping[str, object]) -> str:
    """生成不会承诺提交、付款或 PRD09 副作用的聊天文案。"""

    copy = _approval_intake_copy(_approval_intake_locale(payload))
    status_value = str(payload.get("status") or "")
    reason_code = str(payload.get("reason_code") or "")
    if status_value == "success":
        approval_submit_card = _mapping(payload.get("approval_submit_card")) or {}
        ticket_status = _optional_string(approval_submit_card.get("status")) or "draft"
        if ticket_status != "draft":
            return _existing_approval_intake_text(
                copy=copy,
                status=ticket_status,
                current_node=_optional_string(approval_submit_card.get("current_node")),
            )
        if _all_evidence_confirmed_recognized(payload):
            return copy["success_draft_ready"]
        return copy["success_draft_review_needed"]
    if status_value == "needs_input":
        return _needs_input_text(
            copy=copy,
            reason_code=reason_code,
            approval_route=(
                _optional_string(payload.get("approval_route"))
                or AMBIGUOUS_PAYMENT_ROUTE
            ),
        )
    if reason_code == REVENUE_RECOGNITION_RESERVED_REASON:
        return copy["revenue_recognition_reserved"]
    return copy["fallback_blocked"].format(
        reason_code=reason_code or "approval_intake_blocked"
    )


def local_tool_result(
    *,
    action: str,
    payload: Mapping[str, object],
) -> dict[str, object]:
    """把本地 approval_intake payload 包装成 provider tool_result 外壳。"""

    status_value = str(payload.get("status") or "rejected")
    return {
        "status": status_value,
        "skill": APPROVAL_INTAKE_MODULE_HINT,
        "action": action,
        "payload": dict(payload),
    }


def disallowed_tool_result(
    *,
    function_name: str,
    allowed_functions: list[str],
) -> dict[str, object]:
    """对 provider 伪造或越权 tool_use 统一 fail closed。"""

    return {
        "status": "rejected",
        "skill": APPROVAL_INTAKE_MODULE_HINT,
        "action": function_name,
        "payload": {
            "reason_code": "main_chat_tool_not_allowed",
            "allowed_functions": allowed_functions,
        },
    }


def _route_from_arguments(
    arguments: Mapping[str, object],
    request_payload: Mapping[str, object],
    *,
    bound_source_file_id: str | None = None,
) -> ApprovalIntakeRoute | None:
    raw_route = _optional_string(arguments.get("approval_route")) or _optional_string(
        arguments.get("approval_intent")
    )
    if raw_route in {EXPENSE_CLAIM_ROUTE, "expense"}:
        return ApprovalIntakeRoute(EXPENSE_CLAIM_ROUTE, "expense", "explicit_tool_route")
    if raw_route in {SERVICE_PURCHASE_ROUTE, "external_service_purchase"}:
        return ApprovalIntakeRoute(
            SERVICE_PURCHASE_ROUTE,
            "external_service_purchase",
            "explicit_tool_route",
        )
    if raw_route in {COLLECTION_APPROVAL_ROUTE, "customer_collection"}:
        return ApprovalIntakeRoute(
            COLLECTION_APPROVAL_ROUTE,
            "customer_collection",
            "explicit_tool_route",
        )
    if raw_route in {
        REVENUE_RECOGNITION_RESERVED_ROUTE,
        "revenue",
        "revenue_recognition",
    }:
        # 中文注释：即使 provider 或前端显式传入 revenue route，也只能得到
        # reserved 阻断结果，不能绕过 Literal 意图创建未知 ticket_type。
        return ApprovalIntakeRoute(
            REVENUE_RECOGNITION_RESERVED_ROUTE,
            None,
            REVENUE_RECOGNITION_RESERVED_REASON,
        )
    return detect_approval_intake_route(
        extract_latest_user_message(request_payload),
        has_source_file=_bound_source_file_id(
            request_payload,
            bound_source_file_id=bound_source_file_id,
        )
        is not None,
    )


def _bound_source_file_ids(
    request_payload: Mapping[str, object],
    *,
    auth_context: AuthContext,
    allow_recent_fallback: bool,
    bound_source_file_id: str | None = None,
) -> tuple[str, ...]:
    latest_message_source_file_ids = _latest_user_message_source_file_ids(request_payload)
    if latest_message_source_file_ids:
        # 中文注释：Main Chat 的新消息如果显式携带附件，本轮审批材料必须以这条
        # 用户消息为准。request context/state 可能包含历史卡片或上一次上传的
        # source_file_id，只能作为“没有当前附件”时的兜底；否则会把旧凭证混入新
        # 审批草稿，并导致金额和 evidence rows 被错误合并。
        return latest_message_source_file_ids

    explicit_bound_source_file_id = _optional_string(bound_source_file_id)
    extracted_source_file_ids = chat_attachment_context.extract(
        request_payload,
        auth_context.actor_id,
        allow_fallback=allow_recent_fallback,
        company_id=auth_context.company_id,
        uploader_id=auth_context.user_id,
    )
    context = extract_attachment_intake_context(request_payload)
    source_file_ids: list[str] = []
    for candidate in [
        explicit_bound_source_file_id,
        *extracted_source_file_ids,
        context.source_file_id,
    ]:
        value = _optional_string(candidate)
        if value is None or value in source_file_ids:
            continue
        source_file_ids.append(value)
    return tuple(source_file_ids)


def _latest_user_message_source_file_ids(
    request_payload: Mapping[str, object],
) -> tuple[str, ...]:
    """只从最新用户消息显式附件中读取 source_file_id 列表。"""

    messages = request_payload.get("messages")
    if not isinstance(messages, Sequence) or isinstance(messages, (str, bytes, bytearray)):
        return ()
    for message in reversed(messages):
        if not isinstance(message, Mapping) or message.get("role") != "user":
            continue
        source_file_ids: list[str] = []
        # 中文注释：这里故意只扫描最新用户 message 的 metadata/content，不读取
        # run 级 context、state 或 forwardedProps。后者可能是页面恢复、历史卡片
        # 或最近上传兜底留下的引用，不能在用户本轮显式上传新凭证时参与合并。
        for candidate in (message.get("metadata"), message.get("content")):
            _collect_source_file_ids(candidate, source_file_ids)
        return tuple(_dedupe(source_file_ids))
    return ()


def _collect_source_file_ids(value: object, source_file_ids: list[str]) -> None:
    if isinstance(value, Mapping):
        for key in _SOURCE_FILE_IDS_KEYS:
            raw_values = value.get(key)
            if isinstance(raw_values, Sequence) and not isinstance(
                raw_values, (str, bytes, bytearray)
            ):
                for raw_value in raw_values:
                    _append_source_file_id(source_file_ids, raw_value)
        for key in _SOURCE_FILE_ID_KEYS:
            _append_source_file_id(source_file_ids, value.get(key))
        for nested_value in value.values():
            _collect_source_file_ids(nested_value, source_file_ids)
        return

    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for nested_value in value:
            _collect_source_file_ids(nested_value, source_file_ids)


def _append_source_file_id(source_file_ids: list[str], raw_value: object) -> None:
    value = _optional_string(raw_value)
    if value is not None:
        source_file_ids.append(value)


def _bound_source_file_id(
    request_payload: Mapping[str, object],
    *,
    bound_source_file_id: str | None = None,
) -> str | None:
    explicit_bound_source_file_id = _optional_string(bound_source_file_id)
    if explicit_bound_source_file_id is not None:
        return explicit_bound_source_file_id
    context = extract_attachment_intake_context(request_payload)
    return context.source_file_id


def _purpose_description(
    arguments: Mapping[str, object],
    request_payload: Mapping[str, object],
) -> str | None:
    for key in ("purpose_description", "user_note"):
        value = _optional_string(arguments.get(key))
        if value is not None:
            return value
    latest_message = extract_latest_user_message(request_payload)
    return latest_message or None


def _approval_request_instance_id(request_payload: Mapping[str, object]) -> str | None:
    messages = request_payload.get("messages")
    if isinstance(messages, Sequence) and not isinstance(messages, (str, bytes, bytearray)):
        for message in reversed(messages):
            if not isinstance(message, Mapping) or message.get("role") != "user":
                continue
            message_id = _optional_string(message.get("id"))
            if message_id is not None:
                return message_id
            break
    # 中文注释：旧 Main Chat payload 可能没有 message id；runId 是同一轮执行内稳定值，
    # 可作为兼容 fallback，但不会从 provider tool arguments 读取，避免模型伪造实例键。
    return _optional_string(request_payload.get("runId"))


def _approval_submit_card_payload(response_payload: Mapping[str, object]) -> dict[str, object]:
    """从 draft intake 响应构建 Main Chat 可直接渲染的审批提交卡。"""

    ticket = _mapping(response_payload.get("ticket")) or {}
    workflow_context = _mapping(response_payload.get("workflow_context")) or {}
    # 中文注释：approval_submit_card 不只会在当前 Main Chat turn 里消费，还会被 Teams
    # 初次发卡与后续刷新复用。这里必须把 canonical locale 一起投影到 payload，
    # 否则 Teams 在没有原始聊天上下文时只能退回默认中文，出现同一审批卡前后语言漂移。
    locale = resolve_approval_card_locale(
        workflow_context.get("locale"),
        ticket.get("locale"),
        response_payload.get("locale"),
    )
    evidence_rows = [
        _approval_submit_card_evidence_row(item, locale=locale)
        for item in _mapping_list(workflow_context.get("ocr_evidence_items"))
    ]
    evidence_blocking_codes = _string_list(
        workflow_context.get("ocr_evidence_blocking_codes")
    ) or _dedupe(
        [
            code
            for item in evidence_rows
            for code in _string_list(item.get("blocking_codes"))
        ]
    )
    evidence_warning_codes = _string_list(workflow_context.get("ocr_evidence_warnings"))
    missing_fields = _string_list(workflow_context.get("draft_missing_fields"))
    ticket_id = _optional_string(ticket.get("id")) or _optional_string(ticket.get("ticket_id"))
    ticket_version = _optional_int(ticket.get("ticket_version")) or 1
    ticket_status = _optional_string(ticket.get("status")) or "draft"
    ticket_is_draft = ticket_status == "draft"
    duplicate_existing_approval = (
        not ticket_is_draft
        and _optional_string(response_payload.get("message"))
        == "approval draft already submitted"
    )
    submit_blocked_reasons = _dedupe([*missing_fields, *evidence_blocking_codes])
    action_blocked_reasons = (
        submit_blocked_reasons
        if ticket_is_draft
        else [*submit_blocked_reasons, "approval_ticket_not_draft"]
    )
    # 中文注释：approval_submit_card 是 Main Chat 的展示/动作模型，不是新的业务真相。
    # 金额、供应商和日期只来自 draft ticket / workflow_context；未 confirmed 的 OCR
    # 只以 evidence row 和 blocked reasons 进入卡片，前端必须据此禁用提交或引导核实。
    # 已提交审批单重复上传时仍返回同一张卡，但它是只读状态卡，不能暴露可用提交动作。
    return {
        "approval_ticket_id": ticket_id,
        "ticket_id": ticket_id,
        "ticket_type": _optional_string(ticket.get("ticket_type")) or "expense",
        "status": ticket_status,
        "current_node": _optional_string(ticket.get("current_node")) or "applicant_draft",
        "locale": locale,
        "applicant_id": _optional_string(ticket.get("applicant_id")),
        "source_doc_id": _optional_string(ticket.get("source_doc_id")),
        "source_file_id": _optional_string(ticket.get("source_doc_id")),
        "amount_minor": _optional_int(ticket.get("amount_minor")) or 0,
        "currency": _optional_string(ticket.get("currency")) or "EUR",
        "supplier_name": _optional_string(ticket.get("counterparty_name")),
        "counterparty_name": _optional_string(ticket.get("counterparty_name")),
        **_external_purchase_card_fields(ticket=ticket, workflow_context=workflow_context),
        "expected_payment_date": _optional_string(ticket.get("expected_date")),
        "expense_date": _optional_string(ticket.get("expected_date")),
        "purpose_description": _optional_string(workflow_context.get("purpose_description")),
        "missing_fields": missing_fields,
        "risk_reasons": _dedupe([*evidence_blocking_codes, *evidence_warning_codes]),
        "duplicate_existing_approval": duplicate_existing_approval,
        "duplicate_claim_detected": bool(workflow_context.get("duplicate_claim_detected")),
        "duplicate_claim_candidate_count": _optional_int(
            workflow_context.get("duplicate_claim_candidate_count")
        )
        or 0,
        "duplicate_claim_source_file_ids": _string_list(
            workflow_context.get("duplicate_claim_source_file_ids")
        ),
        "duplicate_claim_scan_truncated": bool(
            workflow_context.get("duplicate_claim_scan_truncated")
        ),
        "evidence_rows": evidence_rows,
        "ocr_evidence_consumer_readiness": _optional_string(
            workflow_context.get("ocr_evidence_consumer_readiness")
        )
        or ("blocked" if evidence_blocking_codes else "ready"),
        "submit_action": {
            "type": "approval.submit_draft",
            "enabled": ticket_is_draft and not submit_blocked_reasons,
            "ticket_id": ticket_id,
            "ticket_version": ticket_version,
            "blocked_reasons": _dedupe(action_blocked_reasons),
        },
        "formal_approval_submitted": not ticket_is_draft,
        "payment_executed": False,
        "prd09_side_effect": False,
    }


def _approval_submit_card_evidence_row(
    item: Mapping[str, object],
    *,
    locale: str,
) -> dict[str, object]:
    evidence_status = _optional_string(item.get("evidence_status")) or "missing_ocr_result"
    return {
        "source_file_id": _optional_string(item.get("source_file_id")),
        "source_name": _optional_string(item.get("source_name"))
        or _optional_string(item.get("file_name")),
        "file_type": _optional_string(item.get("file_type")),
        "mime_type": _optional_string(item.get("mime_type")),
        "invoice_id": _optional_string(item.get("invoice_id")),
        "verification_status": _optional_string(item.get("verification_status")),
        "confirmation_status": _optional_string(item.get("confirmation_status")),
        "evidence_status": evidence_status,
        "card_status": _card_evidence_status(evidence_status),
        "display_status": _card_evidence_display_status(
            evidence_status,
            locale=locale,
        ),
        "severity": _card_evidence_severity(evidence_status),
        "supplier_name": _optional_string(item.get("supplier_name")),
        "invoice_date": _optional_string(item.get("invoice_date")),
        "invoice_number": _optional_string(item.get("invoice_number")),
        "amount_ht": item.get("amount_ht"),
        "amount_ttc": item.get("amount_ttc"),
        "tva_amount": item.get("tva_amount"),
        "tva_rate": item.get("tva_rate"),
        "currency": _optional_string(item.get("currency")),
        "voucher_type": _optional_string(item.get("voucher_type"))
        or _optional_string(item.get("document_type")),
        "document_type": _optional_string(item.get("document_type")),
        "supplier_tva_no": _optional_string(item.get("supplier_tva_no")),
        "supplier_siren": _optional_string(item.get("supplier_siren")),
        "warning_codes": _string_list(item.get("warning_codes")),
        "blocking_codes": _string_list(item.get("blocking_codes")),
    }


def _external_purchase_card_fields(
    *,
    ticket: Mapping[str, object],
    workflow_context: Mapping[str, object],
) -> dict[str, object]:
    # Main Chat 只展示服务端已经持久化的外采字段，避免从自由文本猜供应商账户。
    return {
        key: _optional_string(workflow_context.get(key)) or _optional_string(ticket.get(key))
        for key in approval_external_service_purchase.EXTERNAL_SERVICE_PURCHASE_CONTEXT_FIELD_KEYS
    }


def _with_attachment_display_metadata(
    approval_submit_card: dict[str, object],
    *,
    auth_context: AuthContext,
    request_payload: Mapping[str, object],
) -> dict[str, object]:
    """把本轮上传附件的展示信息补到 evidence rows。

    中文注释：source_files.original_filename 是正式上传事实，优先级高于聊天
    metadata。聊天 metadata 只作为旧记录或异常降级时的展示兜底，不参与 OCR
    信任边界、审批提交、PRD09 入流或任何财务计算。
    """

    metadata_by_source_file_id = _attachment_metadata_by_source_file_id(request_payload)
    formal_metadata_by_source_file_id = _formal_metadata_by_source_file_id(
        approval_submit_card,
        auth_context=auth_context,
    )
    if not metadata_by_source_file_id and not formal_metadata_by_source_file_id:
        return approval_submit_card

    enriched_rows: list[dict[str, object]] = []
    for row in _mapping_list(approval_submit_card.get("evidence_rows")):
        source_file_id = _optional_string(row.get("source_file_id"))
        request_metadata = metadata_by_source_file_id.get(source_file_id or "")
        formal_metadata = formal_metadata_by_source_file_id.get(source_file_id or "")
        if request_metadata is None and formal_metadata is None:
            enriched_rows.append(row)
            continue
        next_row = dict(row)
        source_name = (
            _optional_string((formal_metadata or {}).get("source_name"))
            or _optional_string(next_row.get("source_name"))
            or _optional_string((request_metadata or {}).get("source_name"))
        )
        mime_type = (
            _optional_string((formal_metadata or {}).get("mime_type"))
            or _optional_string(next_row.get("mime_type"))
            or _optional_string((request_metadata or {}).get("mime_type"))
        )
        file_type = (
            _optional_string((formal_metadata or {}).get("file_type"))
            or _optional_string(next_row.get("file_type"))
            or _optional_string((request_metadata or {}).get("file_type"))
            or _file_type_from_metadata(source_name=source_name, mime_type=mime_type)
        )
        if source_name is not None:
            next_row["source_name"] = source_name
        if mime_type is not None:
            next_row["mime_type"] = mime_type
        if file_type is not None:
            next_row["file_type"] = file_type
        enriched_rows.append(next_row)

    return {**approval_submit_card, "evidence_rows": enriched_rows}


def _formal_metadata_by_source_file_id(
    approval_submit_card: Mapping[str, object],
    *,
    auth_context: AuthContext,
) -> dict[str, dict[str, object]]:
    metadata_by_source_file_id: dict[str, dict[str, object]] = {}
    for row in _mapping_list(approval_submit_card.get("evidence_rows")):
        source_file_id = _optional_string(row.get("source_file_id"))
        if source_file_id is None or source_file_id in metadata_by_source_file_id:
            continue
        try:
            record = load_source_file_for_company(
                company_id=auth_context.company_id,
                source_file_id=source_file_id,
            )
        except Exception:
            # 中文注释：这里是 Main Chat 展示兜底，不是审批证据真相读取。
            # 如果测试或本地降级环境暂时没有 source_files 表，不能因此阻断已由
            # draft intake 返回的审批卡；后续提交仍会走正式 precheck。
            continue
        if record is None:
            continue
        source_name = record.original_filename
        metadata_by_source_file_id[source_file_id] = {
            "source_name": source_name,
            "mime_type": record.mime_type,
            "file_type": _file_type_from_metadata(
                source_name=source_name,
                mime_type=record.mime_type,
            ),
        }
    return metadata_by_source_file_id


def _attachment_metadata_by_source_file_id(
    request_payload: Mapping[str, object],
) -> dict[str, dict[str, object]]:
    metadata_by_source_file_id: dict[str, dict[str, object]] = {}
    for candidate in _latest_user_message_candidates(request_payload):
        _collect_attachment_metadata(candidate, metadata_by_source_file_id)
    return metadata_by_source_file_id


def _latest_user_message_candidates(request_payload: Mapping[str, object]) -> list[object]:
    messages = request_payload.get("messages")
    if not isinstance(messages, Sequence) or isinstance(messages, (str, bytes, bytearray)):
        return [request_payload]
    for message in reversed(messages):
        if isinstance(message, Mapping) and message.get("role") == "user":
            return [message.get("metadata"), message.get("content")]
    return []


def _collect_attachment_metadata(
    value: object,
    metadata_by_source_file_id: dict[str, dict[str, object]],
) -> None:
    if isinstance(value, Mapping):
        source_file_id = _optional_string(value.get("source_file_id")) or _optional_string(
            value.get("sourceFileId")
        )
        if source_file_id is not None and source_file_id not in metadata_by_source_file_id:
            source_name = (
                _optional_string(value.get("source_name"))
                or _optional_string(value.get("sourceName"))
                or _optional_string(value.get("file_name"))
                or _optional_string(value.get("fileName"))
                or _optional_string(value.get("filename"))
                or _optional_string(value.get("name"))
            )
            mime_type = (
                _optional_string(value.get("mime_type"))
                or _optional_string(value.get("mimeType"))
                or _optional_string(value.get("content_type"))
                or _optional_string(value.get("contentType"))
            )
            file_type = _file_type_from_metadata(
                source_name=source_name,
                mime_type=mime_type,
            )
            metadata_by_source_file_id[source_file_id] = {
                "source_name": source_name,
                "mime_type": mime_type,
                "file_type": file_type,
            }
        for nested_value in value.values():
            _collect_attachment_metadata(nested_value, metadata_by_source_file_id)
        return

    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for nested_value in value:
            _collect_attachment_metadata(nested_value, metadata_by_source_file_id)


def _file_type_from_metadata(
    *,
    source_name: str | None,
    mime_type: str | None,
) -> str | None:
    normalized_mime_type = (mime_type or "").split(";", 1)[0].strip().lower()
    if normalized_mime_type == "application/pdf":
        return "pdf"
    if normalized_mime_type in {"image/jpeg", "image/jpg"}:
        return "jpg"
    if normalized_mime_type == "image/png":
        return "png"
    if normalized_mime_type == "text/csv":
        return "csv"
    if source_name and "." in source_name:
        suffix = source_name.rsplit(".", 1)[-1].strip().lower()
        return suffix or None
    return None


def _all_evidence_confirmed_recognized(payload: Mapping[str, object]) -> bool:
    approval_submit_card = _mapping(payload.get("approval_submit_card")) or {}
    evidence_rows = _mapping_list(approval_submit_card.get("evidence_rows"))
    if not evidence_rows:
        return False
    # 中文注释：这里是“是否可以用已识别草稿成功文案”的判定，
    # 只能依赖稳定的 machine status，而不能再依赖 `display_status="已识别"` 这类
    # 中文展示串；否则一旦 locale 切到英文/法文，后端会误判为“仍需核实”。
    return all(
        _optional_string(row.get("evidence_status")) == "confirmed"
        and _optional_string(row.get("card_status")) == "recognized"
        for row in evidence_rows
    )


def _existing_approval_intake_text(
    *, copy: Mapping[str, str], status: str, current_node: str | None
) -> str:
    """为重复上传命中的既有审批单生成状态优先文案。"""

    state_text = _existing_approval_state_text(
        copy=copy,
        status=status,
        current_node=current_node,
    )
    # 中文注释：这里描述的是“当前上传材料已经关联到历史审批单”，不是本次
    # Main Chat 动作新提交成功。因此文案必须同时避免“当前仍是草稿”和
    # “本次已正式提交”的暗示，只告诉用户系统没有重复创建或重复提交。
    if status in {"approved", "posted"}:
        return copy["existing_terminal"].format(state_text=state_text)
    if status in {"rejected", "closed"}:
        return copy["existing_closed"].format(state_text=state_text)
    return copy["existing_submitted"].format(state_text=state_text)


def _existing_approval_state_text(
    *,
    copy: Mapping[str, str],
    status: str,
    current_node: str | None,
) -> str:
    normalized_status = status.strip()
    if normalized_status == "pending_finance":
        return copy["state_pending_finance"]
    if normalized_status == "pending_owner":
        return copy["state_pending_owner"]
    if normalized_status == "pending_supplemental":
        return copy["state_pending_supplemental"]
    if normalized_status == "department_review":
        return copy["state_department_review"]
    if normalized_status == "approved":
        return copy["state_terminal_approved"]
    if normalized_status == "posted":
        return copy["state_posted"]
    if normalized_status == "rejected":
        return copy["state_rejected"]
    if normalized_status == "closed":
        return copy["state_closed"]
    if current_node == "finance_review":
        return copy["state_pending_finance"]
    if current_node == "owner_review":
        return copy["state_pending_owner"]
    return copy["state_default"]


def _needs_input_text(
    *, copy: Mapping[str, str], reason_code: str, approval_route: str
) -> str:
    # 中文注释：needs_input 文案必须和后端已经掌握的结构化事实保持一致。
    # 如果 route 已经识别成报销/外部服务购买，就只能提示“缺少凭证文件”之类的
    # 上下文缺口，不能把回复重新写回“意图不明确”；否则用户会误以为系统把
    # 已识别到的报销请求判成了别的类型。只有 route 仍是 ambiguous_payment
    # 或 reason_code 明确指向 intent_required 时，才允许追问“报销还是外采”。
    if reason_code == "approval_intake_source_file_required":
        if approval_route == EXPENSE_CLAIM_ROUTE:
            return copy["needs_input_expense_file"]
        if approval_route == SERVICE_PURCHASE_ROUTE:
            return copy["needs_input_service_file"]
        if approval_route == COLLECTION_APPROVAL_ROUTE:
            return copy["needs_input_collection_file"]
        return copy["needs_input_ambiguous"]
    if reason_code == "approval_intake_intent_required":
        return copy["needs_input_intent"]
    return copy["needs_input_other"]


def _card_evidence_status(evidence_status: str) -> str:
    if evidence_status in {"confirmed", "review_recommended"}:
        return "recognized"
    if evidence_status == "missing_ocr_result":
        return "processing"
    return "needs_review"


def _card_evidence_display_status(evidence_status: str, *, locale: str) -> str:
    return approval_card_evidence_display_status(
        evidence_status=evidence_status,
        locale=locale,
    )


def _card_evidence_severity(evidence_status: str) -> str:
    if evidence_status == "confirmed":
        return "success"
    if evidence_status == "missing_ocr_result":
        return "neutral"
    # AI 编辑注释：审批卡凭证行对 WARN/FAIL 统一给用户 Review 入口，
    # severity 也保持 warning 胶囊，不再把 FAIL 渲染成不可操作的错误提示。
    return "warning"


def _http_exception_payload(
    exc: HTTPException,
    *,
    approval_route: str,
    approval_intent: str,
    locale: str,
    source_file_id: str,
) -> dict[str, object]:
    detail = exc.detail if isinstance(exc.detail, Mapping) else {}
    reason_code = _optional_string(detail.get("reason_code")) or "approval_intake_blocked"
    blocking_codes = detail.get("blocking_codes")
    return {
        "status": "blocked",
        "reply_kind": "approval_preparation_blocked",
        "reason_code": reason_code,
        "blocking_codes": (
            [str(item) for item in blocking_codes]
            if isinstance(blocking_codes, list)
            else []
        ),
        "approval_route": approval_route,
        "approval_intent": approval_intent,
        "locale": locale,
        "source_file_id": source_file_id,
        "formal_approval_submitted": False,
        "payment_executed": False,
        "prd09_side_effect": False,
        "business_result_generated": False,
    }


def _needs_input_payload(
    *,
    reason_code: str,
    approval_route: str,
    locale: str,
    source_file_id: str | None = None,
) -> dict[str, object]:
    payload = {
        "status": "needs_input",
        "reply_kind": "approval_preparation_needs_input",
        "reason_code": reason_code,
        "approval_route": approval_route,
        "locale": locale,
        "formal_approval_submitted": False,
        "payment_executed": False,
        "prd09_side_effect": False,
        "business_result_generated": False,
    }
    if source_file_id is not None:
        payload["source_file_id"] = source_file_id
    return payload


def _blocked_payload(
    *, reason_code: str, approval_route: str, locale: str
) -> dict[str, object]:
    return {
        "status": "blocked",
        "reply_kind": "approval_preparation_blocked",
        "reason_code": reason_code,
        "approval_route": approval_route,
        "locale": locale,
        "formal_approval_submitted": False,
        "payment_executed": False,
        "prd09_side_effect": False,
        "business_result_generated": False,
    }


def _rejected_payload(
    *, reason_code: str, approval_route: str, locale: str
) -> dict[str, object]:
    return {
        "status": "rejected",
        "reply_kind": "approval_preparation_rejected",
        "reason_code": reason_code,
        "approval_route": approval_route,
        "locale": locale,
        "formal_approval_submitted": False,
        "payment_executed": False,
        "prd09_side_effect": False,
        "business_result_generated": False,
    }


def _route_label(
    route: ApprovalIntakeRoute | None,
    arguments: Mapping[str, object],
) -> str:
    if route is not None:
        return route.approval_route
    return _optional_string(arguments.get("approval_route")) or AMBIGUOUS_PAYMENT_ROUTE


def _contains_any(normalized: str, lowered: str, keywords: tuple[str, ...]) -> bool:
    return any(keyword in lowered for keyword in keywords) or any(
        keyword in normalized for keyword in keywords
    )


def _optional_string(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _optional_int(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        try:
            return int(float(stripped))
        except ValueError:
            return None
    return None


def _request_locale(
    arguments: Mapping[str, object],
    request_payload: Mapping[str, object],
) -> str:
    # 中文注释：CopilotKit 主聊天的 locale 有两条来源：
    # 1. provider/local tool 显式在 arguments 里带 locale；
    # 2. Web runtime 只通过请求头或 payload state/forwardedProps 透传当前语言。
    # 这里统一收敛成一个 canonical locale，避免审批草稿链路各处各自猜默认值。
    forwarded_props = _mapping(request_payload.get("forwardedProps"))
    state_payload = _mapping(request_payload.get("state"))
    for candidate in (
        arguments.get("locale"),
        request_payload.get("locale"),
        forwarded_props.get("locale") if forwarded_props is not None else None,
        state_payload.get("locale") if state_payload is not None else None,
    ):
        if (value := _optional_string(candidate)) is not None:
            return resolve_approval_card_locale(value)
    return "en-US"


def _approval_intake_locale(payload: Mapping[str, object]) -> str:
    approval_draft = _mapping(payload.get("approval_draft")) or {}
    workflow_context = _mapping(approval_draft.get("workflow_context")) or {}
    locale = _optional_string(payload.get("locale")) or _optional_string(
        workflow_context.get("locale")
    )
    return resolve_approval_card_locale(locale)


def _approval_intake_copy(locale: str) -> Mapping[str, str]:
    if locale == "fr-FR":
        return _APPROVAL_INTAKE_COPY["fr-FR"]
    return _APPROVAL_INTAKE_COPY["en-US"]


def _mapping(value: object) -> dict[str, object] | None:
    if isinstance(value, Mapping):
        return {str(key): item for key, item in value.items()}
    return None


def _mapping_list(value: object) -> list[dict[str, object]]:
    if not isinstance(value, Sequence) or isinstance(value, str):
        return []
    output: list[dict[str, object]] = []
    for item in value:
        if isinstance(item, Mapping):
            output.append({str(key): item_value for key, item_value in item.items()})
    return output


def _string_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        normalized = value.strip()
        return [normalized] if normalized else []
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        return [str(item) for item in value if item is not None and str(item).strip()]
    return []


def _dedupe(values: Sequence[str] | object) -> list[str]:
    output: list[str] = []
    seen: set[str] = set()
    if not isinstance(values, Sequence) or isinstance(values, (str, bytes, bytearray)):
        return output
    for value in values:
        normalized = str(value).strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        output.append(normalized)
    return output
