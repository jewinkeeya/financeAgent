"""PRD09 单笔交易分类决策服务。

本模块承接 invoice/approval inference、规则记忆、预置关键词和 LLM fallback 的
受控决策链。AI 拆分保持原优先级不变：未确认或不在当前企业可见 PCG 集合内的结果
不得写入正式分类。
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import Any

from keeya_api.application.classification_detail_service import (
    _isoformat,
    _mapping_to_dict,
    _nullable_float,
    _nullable_str,
)
from keeya_api.constants.classification import INVOICE_INFERENCE_CONFIDENCE
from keeya_api.infra.approval_workflow_store import get_consumable_approval_invoice
from keeya_api.infra.classification_store import (
    get_pcg_category,
    list_confirmed_allocations_for_transaction,
    load_approval_by_transaction,
)
from keeya_api.memory.rule_topics import find_active_rule_topic
from keeya_api.memory.scope import MemoryScope
from keeya_api.utils.text import all_keywords_match, any_keyword_matches, regex_keyword_matches
from keeya_contracts.auth import AuthContext
from keeya_domain import ClassificationSource, ClassificationStatus, ReconciliationStatus
from keeya_skills.context import SkillContext
from keeya_skills.result import SkillResult

logger = logging.getLogger(__name__)
LOW_CONFIDENCE_THRESHOLD = 0.75
LOW_CONFIDENCE_REVIEW_REASON = "low_confidence_review_required"
CLASSIFICATION_TOOL_NAME = "classify_transactions"
_SUCCESSFUL_SKILL_STATUSES = frozenset({"ok", "succeeded"})


def _merge_reason_codes(
    base_reason_codes: list[str],
    extra_reason_codes: object,
) -> list[str]:
    """把新增解释性 reason code 合并到既有 readiness 结果里，同时避免重复项。"""

    if not isinstance(extra_reason_codes, Sequence) or isinstance(extra_reason_codes, str):
        return base_reason_codes
    merged = list(base_reason_codes)
    for reason_code in extra_reason_codes:
        normalized_reason_code = str(reason_code)
        if normalized_reason_code not in merged:
            merged.append(normalized_reason_code)
    return merged


def _classify_transaction(
    *,
    auth_context: AuthContext,
    company_id: str,
    transaction_row: Mapping[str, Any],
    industry_type: str,
    memory_scope: MemoryScope,
    candidate_categories: Sequence[Mapping[str, Any]],
    rules: Sequence[Mapping[str, Any]],
    overrides_by_rule: dict[str, dict[str, dict[str, Any]]],
) -> dict[str, Any]:
    """按既定优先级对单笔交易分类。

    顺序必须保持：
    `invoice/approval inference -> rule memory ->`
    `preset keyword / industry override -> LLM fallback`
    任一前序命中后都不允许再被后序覆盖。这样才能确保人工沉淀和确定性规则始终比
    模糊推断更优先，也符合 PRD09 对可解释性的要求。
    """

    transaction_mapping = _mapping_to_dict(transaction_row)
    allocation_inference_payload = _classify_from_confirmed_allocations(
        company_id=company_id,
        transaction_mapping=transaction_mapping,
    )
    if allocation_inference_payload is not None:
        return allocation_inference_payload

    approval_row = load_approval_by_transaction(company_id, str(transaction_mapping["id"]))
    if approval_row is not None:
        invoice_row = get_consumable_approval_invoice(company_id, approval_row)
        if invoice_row is not None and invoice_row.get("suggested_pcg_code"):
            category_row = get_pcg_category(str(invoice_row["suggested_pcg_code"]))
            if category_row is not None:
                # 已完成审批单/发票绑定时，优先信任上游结构化建议；
                # 这是“先对账后分类”落到单笔交易上的第一优先级。
                return {
                    "invoice_id": str(invoice_row["id"]),
                    "pcg_code": str(category_row["pcg_code"]),
                    "pcg_name_fr": _nullable_str(category_row.get("label_fr")),
                    "pcg_name_en": _nullable_str(category_row.get("label_en")),
                    "classification_status": ClassificationStatus.AUTO_CLASSIFIED.value,
                    "reconciliation_status": ReconciliationStatus.MATCHED.value,
                    "confidence": INVOICE_INFERENCE_CONFIDENCE,
                    "source": ClassificationSource.INVOICE_INFERENCE.value,
                    "reasoning": (
                        "matched invoice and approval ticket provide a deterministic pcg suggestion"
                    ),
                    "matched_rule_id": None,
                }

    rule_topic = find_active_rule_topic(
        memory_scope,
        counterparty_name=_nullable_str(transaction_mapping.get("counterparty_name")),
        industry_type=industry_type,
    )
    if rule_topic is not None:
        category_row = get_pcg_category(rule_topic.pcg_code)
        if category_row is not None:
            # 规则记忆只在当前 company scope 内命中，且必须能映射到仍然有效的 PCG；
            # 已失效或已隐藏的科目不能继续沿用旧记忆。
            return {
                "invoice_id": None,
                "pcg_code": rule_topic.pcg_code,
                "pcg_name_fr": _nullable_str(category_row.get("label_fr")),
                "pcg_name_en": _nullable_str(category_row.get("label_en")),
                "classification_status": ClassificationStatus.AUTO_CLASSIFIED.value,
                "reconciliation_status": _resolve_transaction_reconciliation_status(
                    transaction_mapping
                ),
                "confidence": rule_topic.confidence,
                "source": ClassificationSource.RULE_MEMORY.value,
                "reasoning": f"matched rule memory topic {rule_topic.slug}",
                "matched_rule_id": None,
            }

    haystacks = [
        _nullable_str(transaction_mapping.get("counterparty_name")),
        _nullable_str(transaction_mapping.get("description")),
        _nullable_str(transaction_mapping.get("bank_reference")),
    ]
    for rule_row in rules:
        rule_mapping = _mapping_to_dict(rule_row)
        keywords = [
            str(keyword)
            for keyword in (
                rule_mapping["keywords"] if isinstance(rule_mapping["keywords"], list) else []
            )
        ]
        if not _rule_matches(rule_mapping, haystacks, keywords):
            continue
        matched_rule_id = str(rule_mapping["rule_id"])
        override = overrides_by_rule.get(matched_rule_id, {}).get(industry_type)
        category_code = str(rule_mapping["default_pcg_code"])
        source = ClassificationSource.PRESET_KEYWORD.value
        confidence = float(rule_mapping["confidence"])
        if override is not None:
            # 行业特例覆盖只替换当前规则的目标科目与置信度，不改变规则命中事实；
            # 这样 reviewer 仍能从 matched_rule_id 追溯到底是哪条预置规则触发。
            category_code = str(override["override_pcg_code"])
            source = ClassificationSource.INDUSTRY_OVERRIDE.value
            if override.get("confidence_override") is not None:
                confidence = float(override["confidence_override"])
        category_row = get_pcg_category(category_code)
        if category_row is None:
            continue
        reconciliation_status = _resolve_transaction_reconciliation_status(transaction_mapping)
        return {
            "invoice_id": None,
            "pcg_code": category_code,
            "pcg_name_fr": _nullable_str(category_row.get("label_fr")),
            "pcg_name_en": _nullable_str(category_row.get("label_en")),
            "classification_status": ClassificationStatus.AUTO_CLASSIFIED.value,
            "reconciliation_status": reconciliation_status,
            "confidence": confidence,
            "source": source,
            "reasoning": f"matched preset keyword rule {matched_rule_id}",
            "matched_rule_id": matched_rule_id,
        }

    # 只有确定性链路全部失配后才允许触发 fallback，防止新分支倒挂旧优先级。
    llm_payload = _classify_transaction_with_llm_fallback(
        auth_context=auth_context,
        company_id=company_id,
        transaction_mapping=transaction_mapping,
        industry_type=industry_type,
        candidate_categories=candidate_categories,
    )
    if llm_payload is not None:
        return llm_payload

    # 连 fallback 都没有给出受控结果时，必须显式标记为失败并留待人工处理，
    # 不能为了“有结果”而编造默认 PCG。
    return {
        "invoice_id": None,
        "pcg_code": None,
        "pcg_name_fr": None,
        "pcg_name_en": None,
        "classification_status": ClassificationStatus.CLASSIFICATION_FAILED.value,
        "reconciliation_status": _resolve_transaction_reconciliation_status(transaction_mapping),
        "confidence": None,
        "source": None,
        "reasoning": "no deterministic rule or invoice inference matched this transaction",
        "matched_rule_id": None,
    }


def _classify_from_confirmed_allocations(
    *,
    company_id: str,
    transaction_mapping: Mapping[str, Any],
) -> dict[str, Any] | None:
    """从已确认分摊行生成交易级分类摘要。

    中文注释：
    1. 智能对账或人工对账完成后，凭证级 PCG 的正式位置是
       `reconciliation_allocations.allocated_pcg_code`；
    2. `classifications` 当前仍是一笔银行流水一行的交易级摘要，不能表达多凭证多科目；
    3. 因此这里优先读取确认分摊行，单科目时直接使用该科目，多科目时用分摊金额最大的
       科目作为摘要，真正过账仍继续消费 allocation lines，避免摘要误导总账入账。
    """

    allocation_rows = list_confirmed_allocations_for_transaction(
        company_id,
        str(transaction_mapping["id"]),
    )
    if not allocation_rows:
        return None

    allocation_summaries: dict[str, dict[str, Any]] = {}
    for allocation_row in allocation_rows:
        pcg_code = _nullable_str(allocation_row.get("allocated_pcg_code"))
        if pcg_code is None:
            continue
        category_row = get_pcg_category(pcg_code)
        if category_row is None:
            continue
        summary = allocation_summaries.setdefault(
            pcg_code,
            {
                "amount_minor": 0,
                "category_row": category_row,
                "invoice_ids": set(),
                "pcg_code": pcg_code,
            },
        )
        allocated_amount_minor = allocation_row.get("allocated_amount_minor")
        summary["amount_minor"] += abs(
            int(allocated_amount_minor) if allocated_amount_minor is not None else 0
        )
        invoice_id = _nullable_str(allocation_row.get("invoice_id"))
        if invoice_id is not None:
            summary["invoice_ids"].add(invoice_id)

    if not allocation_summaries:
        return None

    dominant_summary = sorted(
        allocation_summaries.values(),
        key=lambda summary: (-int(summary["amount_minor"]), str(summary["pcg_code"])),
    )[0]
    category_row = dominant_summary["category_row"]
    invoice_ids = sorted(str(invoice_id) for invoice_id in dominant_summary["invoice_ids"])
    has_multiple_pcg_codes = len(allocation_summaries) > 1
    pcg_code = str(dominant_summary["pcg_code"])
    reasoning = (
        "confirmed voucher allocations provide voucher-level PCG suggestions; "
        f"transaction summary uses dominant allocation PCG {pcg_code}, "
        "while posting consumes allocation lines"
        if has_multiple_pcg_codes
        else "confirmed voucher allocations provide a deterministic voucher-level PCG "
        "suggestion; posting consumes allocation lines"
    )

    return {
        "invoice_id": invoice_ids[0] if len(invoice_ids) == 1 else None,
        "pcg_code": pcg_code,
        "pcg_name_fr": _nullable_str(category_row.get("label_fr")),
        "pcg_name_en": _nullable_str(category_row.get("label_en")),
        "classification_status": ClassificationStatus.AUTO_CLASSIFIED.value,
        "reconciliation_status": ReconciliationStatus.MATCHED.value,
        "confidence": INVOICE_INFERENCE_CONFIDENCE,
        "source": ClassificationSource.INVOICE_INFERENCE.value,
        "reasoning": reasoning,
        "matched_rule_id": None,
    }


def _classify_transaction_with_llm_fallback(
    *,
    auth_context: AuthContext,
    company_id: str,
    transaction_mapping: Mapping[str, Any],
    industry_type: str,
    candidate_categories: Sequence[Mapping[str, Any]],
) -> dict[str, Any] | None:
    """只在确定性链路全部失配后触发 LLM fallback。

    这里刻意把 fallback 约束成最后一道分支，保证 invoice inference、rule memory、
    preset keyword 和 industry override 的优先级完全不变；一旦 runtime 不可用或返回
    载荷不合法，就直接回到既有 `classification_failed`，不把半成品结果写进正式表。
    """

    try:
        # 中文注释：通过 facade 读取 dispatcher，保证历史测试和调用方 patch
        # `keeya_api.application.classification.dispatch_tool_call` 时仍能拦截 LLM fallback。
        from keeya_api.application import classification as classification_facade

        skill_result = classification_facade.dispatch_tool_call(
            CLASSIFICATION_TOOL_NAME,
            SkillContext(
                company_id=company_id,
                role=auth_context.role.value,
                channel=auth_context.channel.value,
                metadata={"mode": "llm_fallback"},
            ),
            {
                "mode": "llm_fallback",
                "industry_type": industry_type,
                "transaction": {
                    "id": str(transaction_mapping["id"]),
                    "amount_minor": int(transaction_mapping["amount_minor"]),
                    "currency": str(transaction_mapping["currency"]),
                    "counterparty_name": _nullable_str(
                        transaction_mapping.get("counterparty_name")
                    ),
                    "description": _nullable_str(transaction_mapping.get("description")),
                    "bank_reference": _nullable_str(transaction_mapping.get("bank_reference")),
                    "booked_at": _isoformat(transaction_mapping.get("booked_at")),
                },
                "candidate_pcg_categories": [
                    {
                        "pcg_code": str(row["pcg_code"]),
                        "label_fr": _nullable_str(row.get("label_fr")),
                        "display_name_sme": _nullable_str(row.get("display_name_sme")),
                    }
                    for row in candidate_categories
                ],
            },
        )
    except Exception as exc:  # noqa: BLE001
        # runtime 异常也必须按“fallback 不可用”处理，不能让整批分类因为最后一道兜底分支而中断。
        logger.warning(
            "classification_llm_fallback_unavailable %s",
            {
                "company_id": company_id,
                "transaction_id": str(transaction_mapping["id"]),
                "error": str(exc),
            },
        )
        return None
    if skill_result.status not in _SUCCESSFUL_SKILL_STATUSES:
        return None
    return _llm_skill_result_to_classification_payload(
        skill_result=skill_result,
        candidate_categories=candidate_categories,
        transaction_mapping=transaction_mapping,
    )


def _llm_skill_result_to_classification_payload(
    *,
    skill_result: SkillResult,
    candidate_categories: Sequence[Mapping[str, Any]],
    transaction_mapping: Mapping[str, Any],
) -> dict[str, Any] | None:
    """把 LLM fallback 结果收敛成正式分类载荷。

    这里的关键不是“尽量接受模型结果”，而是把模型输出压回受控集合：
    只有命中当前企业可见的 PCG，且 payload 关键字段完整时，才允许进入正式表。
    """

    pcg_code = _nullable_str(skill_result.payload.get("pcg_code"))
    confidence = _nullable_float(skill_result.payload.get("confidence"))
    if pcg_code is None or confidence is None:
        return None
    allowed_pcg_codes = {str(category["pcg_code"]) for category in candidate_categories}
    # 即使 runtime 返回了“全局存在”的科目，也必须再次验证它属于当前企业可见候选集合。
    if pcg_code not in allowed_pcg_codes:
        return None
    category_row = get_pcg_category(pcg_code)
    if category_row is None:
        return None
    reasoning = _nullable_str(skill_result.payload.get("reasoning")) or _nullable_str(
        skill_result.payload.get("message")
    )
    # 低置信结果允许先落库保留证据，但状态必须保持 pending，交给现有人工分类入口收口。
    low_confidence = confidence < LOW_CONFIDENCE_THRESHOLD
    return {
        "invoice_id": None,
        "pcg_code": pcg_code,
        "pcg_name_fr": _nullable_str(category_row.get("label_fr")),
        "pcg_name_en": _nullable_str(category_row.get("label_en")),
        "classification_status": (
            ClassificationStatus.PENDING.value
            if low_confidence
            else ClassificationStatus.AUTO_CLASSIFIED.value
        ),
        "reconciliation_status": _resolve_transaction_reconciliation_status(transaction_mapping),
        "confidence": confidence,
        "source": ClassificationSource.LLM.value,
        "reasoning": reasoning,
        "matched_rule_id": None,
        # 这里把“低置信需要人工复核”显式透传给 batch item，调用方无需猜测
        # 当前 pending 是因为“尚未确认”还是“模型信心不足”。
        "additional_reason_codes": [LOW_CONFIDENCE_REVIEW_REASON] if low_confidence else [],
    }


def _rule_matches(
    rule_row: Mapping[str, Any],
    haystacks: list[str | None],
    keywords: list[str],
) -> bool:
    if not keywords:
        return False
    match_field = str(rule_row["match_field"])
    if match_field == "counterparty":
        selected_haystacks = haystacks[:1]
    elif match_field == "description":
        selected_haystacks = haystacks[1:]
    else:
        selected_haystacks = haystacks
    # 默认仍保持 contains_any；只有显式声明 match_mode 时才启用更严格或更灵活的分支。
    match_mode = str(rule_row.get("match_mode") or "contains_any")
    if match_mode == "contains_all":
        return all_keywords_match(selected_haystacks, keywords)
    if match_mode == "regex":
        return regex_keyword_matches(selected_haystacks, keywords)
    return any_keyword_matches(selected_haystacks, keywords)


def _resolve_transaction_reconciliation_status(transaction_row: Mapping[str, Any]) -> str:
    """把交易当前状态规范成分类可消费的对账状态。

    未完成对账的交易统一回落到 `missing_approval` 语义，避免分类结果把“未知”
    误当成“已无须对账”。
    """

    current_status = _nullable_str(transaction_row.get("reconciliation_status"))
    if current_status and current_status != "pending":
        return current_status
    return ReconciliationStatus.MISSING_APPROVAL.value
