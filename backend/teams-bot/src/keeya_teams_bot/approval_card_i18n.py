"""Teams 审批卡 locale 文案 helper。"""

from __future__ import annotations

from collections.abc import Mapping

_DEFAULT_LOCALE = "en-US"
"""AI 编辑注释：
Teams 审批卡此前长期直接写死中文文案，导致一旦上游已经识别出 `en-US / fr-FR`
并把 locale 持久化下来，卡片回刷时仍会退回中文。这里把 Teams 审批卡自己的文案
集中到 locale-keyed helper，既符合 i18n 约束里“非 React helper 可以保留
locale 文案表，但必须跟随 canonical locale”的要求，也避免 API、bridge 和
Adaptive Card renderer 各自维护一套翻译片段再次分叉。
"""

_APPROVAL_CARD_COPY: dict[str, dict[str, str]] = {
    "zh-CN": {
        "ticket_title_expense": "报销审批单",
        "ticket_title_service_purchase": "外部服务购买审批单",
        # AI 编辑注释：Teams 审批卡展示层必须识别后端正式 `customer_collection`，
        # 这里仅新增文案，不改变提交动作、审批状态机或到账/核销业务语义。
        "ticket_title_collection": "回款审批单",
        "ticket_title_generic": "审批单",
        "status_draft": "待提交",
        "status_submitted": "已提交",
        "status_pending_supplemental": "待补件",
        "status_approved": "已通过",
        "status_rejected": "已驳回",
        "status_closed": "已关闭",
        "intro_submitted": "后端已受理本次审批提交。",
        "intro_pending_supplemental": "该审批单已进入补件阶段，请先补齐缺失材料。",
        "intro_approved": "该审批单已经审批通过。",
        "intro_rejected": "该审批单已被驳回。",
        "intro_closed": "该审批单已关闭。",
        "intro_expense_draft": "请确认报销事由、金额和凭证识别结果。",
        "intro_service_draft": "请确认供应商、用途、金额和材料识别结果。",
        "intro_collection_draft": "请确认客户、用途、金额和材料识别结果。",
        "intro_generic_draft": "我已根据上传材料整理出一张审批单，请确认后提交。",
        "label_applicant": "申请人",
        "label_amount": "金额 ({currency})",
        "label_purpose": "报销事由 / 用途说明",
        "label_evidence": "凭证处理结果",
        "action_submit": "提交审批",
        "action_refresh": "刷新审批单",
        "action_view_detail": "查看审批详情",
        "action_open_tasks": "打开 Tasks",
        "fallback_source_name": "未命名文件",
        "fallback_processing": "处理中",
        "fallback_missing_value": "待补充",
        "evidence_status_recognized": "已识别",
        "evidence_status_processing": "处理中",
        "evidence_status_review": "Review",
        "summary_saved_draft": "已保存草稿，可继续编辑后提交。",
        "summary_refreshed": "已刷新到最新审批单状态。",
        "summary_draft_updated": "审批草稿已更新。",
        "summary_submitted_in_review": "审批单已提交，后端已受理本次审批流。",
        "summary_submitted_supplemental": "审批单已提交，但当前还缺少补充材料。",
        "summary_submitted_approved": "审批单已提交并审批通过。",
        "summary_submitted_rejected": "审批单已提交，但当前状态为已驳回。",
        "summary_closed": "审批单已关闭。",
        "summary_status_updated": "审批单状态已更新。",
        "summary_rejected_short": "审批单当前状态为已驳回。",
        "error_version_conflict": "这张审批单已经被更新，我已为你刷新到最新版本。",
        "error_ocr_not_ready": "凭证仍未就绪，暂时不能提交审批。",
        "error_missing_fields": "这张审批单还有必填项未补全，暂时不能提交。",
        "error_generic": "审批草稿动作未成功，我已返回当前最新状态。",
        "generation_failure": "审批单暂时生成失败了，请稍后重试或打开 Keeya 查看。",
        "reply_received": "已收到你的报销申请，正在为你生成审批单。",
        "error_owner_mismatch": "这张审批卡不属于当前 Teams 账号，请刷新后重试。",
        "error_submit_version_conflict": "这张审批单已经被更新，请刷新后再试。",
        "error_submit_ocr_not_ready": "凭证还在处理中，暂时不能提交审批。",
        "error_submit_missing_fields": "这张审批单还有必填项未补全，暂时不能提交。",
        "error_submit_generic": "审批卡动作没有成功执行，请稍后重试。",
    },
    "en-US": {
        "ticket_title_expense": "Expense Approval",
        "ticket_title_service_purchase": "External Service Purchase Approval",
        "ticket_title_collection": "Customer Collection Approval",
        "ticket_title_generic": "Approval",
        "status_draft": "To submit",
        "status_submitted": "Submitted",
        "status_pending_supplemental": "Needs supplement",
        "status_approved": "Approved",
        "status_rejected": "Rejected",
        "status_closed": "Closed",
        "intro_submitted": "This approval request has been received and is now in workflow.",
        "intro_pending_supplemental": "This approval is waiting for supplemental documents.",
        "intro_approved": "This approval has been approved.",
        "intro_rejected": "This approval has been rejected.",
        "intro_closed": "This approval has been closed.",
        "intro_expense_draft": "Please confirm the reimbursement purpose, amount, and OCR result.",
        "intro_service_draft": "Please confirm the supplier, purpose, amount, and OCR result.",
        "intro_collection_draft": "Please confirm the customer, purpose, amount, and OCR result.",
        "intro_generic_draft": (
            "I prepared an approval card from the uploaded files. "
            "Please review it before submitting."
        ),
        "label_applicant": "Applicant",
        "label_amount": "Amount ({currency})",
        "label_purpose": "Purpose / explanation",
        "label_evidence": "Document processing result",
        "action_submit": "Submit approval",
        "action_refresh": "Refresh approval",
        "action_view_detail": "View approval details",
        "action_open_tasks": "Open Tasks",
        "fallback_source_name": "Untitled file",
        "fallback_processing": "Processing",
        "fallback_missing_value": "Pending",
        "evidence_status_recognized": "Recognized",
        "evidence_status_processing": "Processing",
        "evidence_status_review": "Review",
        "summary_saved_draft": "Draft saved. You can continue editing before submitting.",
        "summary_refreshed": "The approval card has been refreshed.",
        "summary_draft_updated": "The approval draft has been updated.",
        "summary_submitted_in_review": "The approval was submitted and is now in workflow.",
        "summary_submitted_supplemental": (
            "The approval was submitted, but supplemental documents "
            "are still required."
        ),
        "summary_submitted_approved": "The approval was submitted and approved.",
        "summary_submitted_rejected": "The approval was submitted, but it is currently rejected.",
        "summary_closed": "The approval has been closed.",
        "summary_status_updated": "The approval status has been updated.",
        "summary_rejected_short": "The approval is currently rejected.",
        "error_version_conflict": (
            "This approval was already updated, so I refreshed "
            "the latest version for you."
        ),
        "error_ocr_not_ready": (
            "The document is still processing, so the approval "
            "cannot be submitted yet."
        ),
        "error_missing_fields": (
            "Required fields are still missing, so the approval "
            "cannot be submitted yet."
        ),
        "error_generic": (
            "The approval action did not succeed. "
            "I returned the latest state instead."
        ),
        "generation_failure": (
            "The approval card could not be generated right now. "
            "Please try again later or open Keeya."
        ),
        "reply_received": (
            "Your expense request was received. "
            "I'm generating the approval card."
        ),
        "error_owner_mismatch": (
            "This approval card does not belong to the current Teams account. "
            "Please refresh and try again."
        ),
        "error_submit_version_conflict": (
            "This approval was already updated. "
            "Please refresh and try again."
        ),
        "error_submit_ocr_not_ready": (
            "The document is still processing, "
            "so the approval cannot be submitted yet."
        ),
        "error_submit_missing_fields": (
            "Required fields are still missing, "
            "so the approval cannot be submitted yet."
        ),
        "error_submit_generic": (
            "The approval card action did not succeed. "
            "Please try again later."
        ),
    },
    "fr-FR": {
        "ticket_title_expense": "Approbation de note de frais",
        "ticket_title_service_purchase": "Approbation d'achat de service externe",
        "ticket_title_collection": "Approbation d'encaissement client",
        "ticket_title_generic": "Approbation",
        "status_draft": "À soumettre",
        "status_submitted": "Soumis",
        "status_pending_supplemental": "Pièces requises",
        "status_approved": "Approuvé",
        "status_rejected": "Rejeté",
        "status_closed": "Clôturé",
        "intro_submitted": (
            "Cette demande d'approbation a été reçue "
            "et suit maintenant le workflow."
        ),
        "intro_pending_supplemental": "Cette approbation attend encore des pièces complémentaires.",
        "intro_approved": "Cette approbation a été validée.",
        "intro_rejected": "Cette approbation a été rejetée.",
        "intro_closed": "Cette approbation a été clôturée.",
        "intro_expense_draft": (
            "Veuillez confirmer le motif du remboursement, "
            "le montant et le résultat OCR."
        ),
        "intro_service_draft": (
            "Veuillez confirmer le fournisseur, l'usage, "
            "le montant et le résultat OCR."
        ),
        "intro_collection_draft": (
            "Veuillez confirmer le client, l'usage, "
            "le montant et le résultat OCR."
        ),
        "intro_generic_draft": (
            "J'ai préparé une carte d'approbation à partir des fichiers envoyés. "
            "Veuillez la vérifier avant de soumettre."
        ),
        "label_applicant": "Demandeur",
        "label_amount": "Montant ({currency})",
        "label_purpose": "Motif / description",
        "label_evidence": "Résultat du traitement du justificatif",
        "action_submit": "Soumettre l'approbation",
        "action_refresh": "Actualiser l'approbation",
        "action_view_detail": "Voir le détail de l'approbation",
        "action_open_tasks": "Ouvrir Tasks",
        "fallback_source_name": "Fichier sans nom",
        "fallback_processing": "En cours",
        "fallback_missing_value": "En attente",
        "evidence_status_recognized": "Reconnu",
        "evidence_status_processing": "En cours",
        "evidence_status_review": "À vérifier",
        "summary_saved_draft": (
            "Le brouillon est enregistré. "
            "Vous pouvez continuer avant de soumettre."
        ),
        "summary_refreshed": "La carte d'approbation a été actualisée.",
        "summary_draft_updated": "Le brouillon d'approbation a été mis à jour.",
        "summary_submitted_in_review": (
            "L'approbation a été soumise "
            "et suit maintenant le workflow."
        ),
        "summary_submitted_supplemental": (
            "L'approbation a été soumise, mais des pièces complémentaires "
            "sont encore requises."
        ),
        "summary_submitted_approved": "L'approbation a été soumise puis validée.",
        "summary_submitted_rejected": (
            "L'approbation a été soumise, "
            "mais elle est actuellement rejetée."
        ),
        "summary_closed": "L'approbation a été clôturée.",
        "summary_status_updated": "Le statut de l'approbation a été mis à jour.",
        "summary_rejected_short": "L'approbation est actuellement rejetée.",
        "error_version_conflict": (
            "Cette approbation a déjà été mise à jour. "
            "J'ai rechargé la dernière version pour vous."
        ),
        "error_ocr_not_ready": (
            "Le justificatif est encore en cours de traitement, "
            "l'approbation ne peut donc pas être soumise pour l'instant."
        ),
        "error_missing_fields": (
            "Des champs obligatoires manquent encore, "
            "l'approbation ne peut donc pas être soumise pour l'instant."
        ),
        "error_generic": (
            "L'action sur l'approbation n'a pas abouti. "
            "J'ai renvoyé l'état le plus récent."
        ),
        "generation_failure": (
            "La carte d'approbation n'a pas pu être générée pour le moment. "
            "Réessayez plus tard ou ouvrez Keeya."
        ),
        "reply_received": (
            "Votre demande de remboursement a été reçue. "
            "Je génère la carte d'approbation."
        ),
        "error_owner_mismatch": (
            "Cette carte d'approbation n'appartient pas "
            "au compte Teams actuel. Veuillez actualiser puis réessayer."
        ),
        "error_submit_version_conflict": (
            "Cette approbation a déjà été mise à jour. "
            "Veuillez actualiser puis réessayer."
        ),
        "error_submit_ocr_not_ready": (
            "Le justificatif est encore en cours de traitement, "
            "l'approbation ne peut donc pas être soumise pour l'instant."
        ),
        "error_submit_missing_fields": (
            "Des champs obligatoires manquent encore, "
            "l'approbation ne peut donc pas être soumise pour l'instant."
        ),
        "error_submit_generic": (
            "L'action de la carte d'approbation n'a pas abouti. "
            "Veuillez réessayer plus tard."
        ),
    },
}


def resolve_approval_card_locale(*candidates: object) -> str:
    """把任意候选 locale 归一成 Teams 审批卡支持的 canonical locale。"""

    for candidate in candidates:
        if not isinstance(candidate, str):
            continue
        normalized = candidate.strip()
        if not normalized:
            continue
        lowered = normalized.lower()
        if lowered.startswith("fr"):
            return "fr-FR"
        if lowered.startswith("en"):
            return "en-US"
        # 中文注释：
        # 当前产品只支持英文和法文；任何未知 locale 都必须回退到英文，
        # 不能再回退到历史遗留的中文默认值。
        return _DEFAULT_LOCALE
    return _DEFAULT_LOCALE


def approval_card_copy(locale: object) -> Mapping[str, str]:
    """返回指定 locale 的 Teams 审批卡文案表。"""

    return _APPROVAL_CARD_COPY[resolve_approval_card_locale(locale)]


def approval_card_evidence_display_status(*, evidence_status: str, locale: object) -> str:
    """把 canonical evidence_status 映射成 locale-aware 的展示状态。"""

    copy = approval_card_copy(locale)
    if evidence_status in {"confirmed", "review_recommended"}:
        return copy["evidence_status_recognized"]
    if evidence_status in {"missing_ocr_result", "processing"}:
        return copy["evidence_status_processing"]
    return copy["evidence_status_review"]
