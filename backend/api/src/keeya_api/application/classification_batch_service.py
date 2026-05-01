"""分类批处理编排服务。

AI 拆分后，本模块只保留 PRD09 批量分类的顶层顺序控制、对账前置调用、
dashboard 汇总和统一 telemetry。只读投影、人工修正、规则写回和单笔决策已下沉到
专门服务，避免 20260419-12 假拆分后的单体文件继续承载新职责。
"""

from __future__ import annotations

import logging
from typing import Any, cast

from fastapi import HTTPException, status

from keeya_api.application import reconciliation as reconciliation_app
from keeya_api.application.classification_decision_service import (
    _classify_transaction,
    _merge_reason_codes,
)
from keeya_api.application.classification_detail_service import (
    _category_visible_for_industry,
    _mapping_to_dict,
    _nullable_float,
    _nullable_str,
    _parse_period_end,
    _parse_period_start,
)
from keeya_api.application.classification_intake_service import (
    assert_classification_batch_actor,
    assert_company_scope,
)
from keeya_api.application.classification_rule_writeback import (
    _sort_rules_for_industry,
    build_runtime_memory_scope,
)
from keeya_api.infra.classification_store import (
    list_active_keyword_rules,
    list_active_pcg_categories,
    list_match_candidate_approvals,
    list_transaction_list_rows,
    list_transactions_in_period,
    upsert_classification,
)
from keeya_api.infra.database import get_engine
from keeya_api.infra.telemetry import log_backend_task_lifecycle_events, normalize_backend_task_role
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import (
    ClassificationRunItemContract,
    ClassificationRunResponseContract,
    DashboardSummaryContract,
    ManualReconciliationAllocationRequestContract,
    ManualReconciliationAllocationResponseContract,
    MatchInvoiceRequestContract,
    MatchInvoiceResponseContract,
    RunClassificationRequestContract,
)
from keeya_domain import (
    AccountingEventReadinessStatus,
    AppRole,
    ClassificationSource,
    ClassificationStatus,
    ReconciliationStatus,
)

logger = logging.getLogger(__name__)
CLASSIFICATION_MODULE_NAME = "classification"
CLASSIFICATION_TOOL_NAME = "classify_transactions"
RECONCILIATION_TOOL_NAME = "match_invoice"
_build_runtime_memory_scope = build_runtime_memory_scope


def run_reconciliation_matching(
    *,
    auth_context: AuthContext,
    request: MatchInvoiceRequestContract,
) -> MatchInvoiceResponseContract:
    """执行审批单与流水匹配。

    分类模块只负责调用 reconciliation 子模块并补充统一 telemetry。之所以仍在这里
    暴露入口，是为了让“先对账、后分类”的编排保持在同一业务域，不把顺序控制散落
    到 router 或前端。
    """

    if auth_context.role not in {AppRole.FINANCE, AppRole.SYSTEM}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="reconciliation matching requires finance role",
        )
    response = reconciliation_app.run_reconciliation_matching(
        auth_context=auth_context,
        request=request,
    )
    _log_classification_task_telemetry(
        auth_context=auth_context,
        job_type="reconciliation",
        tool_name=RECONCILIATION_TOOL_NAME,
        business_ref_type=_reconciliation_business_ref_type(request),
        business_ref_id=_reconciliation_business_ref_id(request),
    )
    return response


def upsert_manual_reconciliation_allocations(
    *,
    auth_context: AuthContext,
    request: ManualReconciliationAllocationRequestContract,
) -> ManualReconciliationAllocationResponseContract:
    """提交人工分摊结果。

    该入口用于财务人工纠偏复杂对账场景，例如一笔流水拆给多张审批单，或多张审批单
    对应同一笔流水后的重新分配。实际真相更新在 reconciliation 子模块完成。
    """

    return reconciliation_app.upsert_manual_reconciliation_allocations(
        auth_context=auth_context,
        request=request,
    )


def run_classification_batch(
    *,
    auth_context: AuthContext,
    request: RunClassificationRequestContract,
) -> ClassificationRunResponseContract:
    """按期间批量执行分类。

    主编排顺序固定为：
    1. 校验公司域与批量执行权限。
    2. 计算当前企业可见的 PCG 候选与行业上下文。
    3. 若仍有待匹配审批单，先补跑 reconciliation，确保“先对账后分类”。
    4. 逐笔分类并写回正式分类表。
    5. 基于分类结果与对账状态评估 readiness。

    这里不能因为某个 fallback 分支可用，就跳过既有 deterministic path 或人工复核
    入口；否则会破坏 PRD09 规定的分类可信度分层。
    """

    assert_company_scope(auth_context=auth_context, company_id=request.company_id)
    assert_classification_batch_actor(auth_context=auth_context)
    category_rows, company_profile = list_active_pcg_categories(request.company_id)
    industry_type = str(company_profile["industry_type"]) if company_profile else "generic"
    memory_scope = _build_runtime_memory_scope(auth_context)
    # LLM fallback 只能在当前企业可见的 PCG 候选里做受控推断，避免越权引用隐藏科目。
    candidate_categories = [
        category
        for row in category_rows
        if _category_visible_for_industry((category := _mapping_to_dict(row)), industry_type)
    ]
    period_from = _parse_period_start(request.period_from)
    period_to = _parse_period_end(request.period_to)
    rules, override_rows = list_active_keyword_rules()
    rule_mappings = [_mapping_to_dict(row) for row in rules]
    overrides_by_rule: dict[str, dict[str, dict[str, Any]]] = {}
    for item in override_rows:
        override = _mapping_to_dict(item)
        rule_id = str(override["rule_id"])
        override_industry_type = str(override["industry_type"])
        overrides_by_rule.setdefault(rule_id, {})[override_industry_type] = override
    sorted_rule_mappings = _sort_rules_for_industry(
        rule_mappings,
        overrides_by_rule=overrides_by_rule,
        industry_type=industry_type,
    )

    # 如果仍存在未匹配审批单，分类前先补跑一次批量对账，保持链路顺序与 PRD 一致。
    pending_approvals = list_match_candidate_approvals(
        request.company_id,
        approval_ticket_id=None,
    )
    if pending_approvals:
        # 这里只在“存在未匹配审批单”时触发批量对账，避免每次分类都无条件重复跑
        # reconciliation，同时仍守住 PRD 要求的先后顺序。
        run_reconciliation_matching(
            auth_context=auth_context,
            request=MatchInvoiceRequestContract(
                company_id=request.company_id,
                batch_mode=True,
            ),
        )

    transaction_rows = list_transactions_in_period(
        request.company_id,
        period_from=period_from,
        period_to=period_to,
    )
    transaction_mappings = [_mapping_to_dict(row) for row in transaction_rows]

    items: list[ClassificationRunItemContract] = []
    failed_count = 0
    ready_count = 0

    with get_engine().begin() as connection:
        for transaction_row in transaction_mappings:
            classification_payload = _classify_transaction(
                auth_context=auth_context,
                company_id=request.company_id,
                transaction_row=transaction_row,
                industry_type=industry_type,
                memory_scope=memory_scope,
                candidate_categories=candidate_categories,
                rules=sorted_rule_mappings,
                overrides_by_rule=overrides_by_rule,
            )
            record = upsert_classification(
                connection,
                company_id=request.company_id,
                transaction_id=str(transaction_row["id"]),
                invoice_id=cast(str | None, classification_payload["invoice_id"]),
                pcg_code=cast(str | None, classification_payload["pcg_code"]),
                pcg_name_fr=cast(str | None, classification_payload["pcg_name_fr"]),
                pcg_name_en=cast(str | None, classification_payload["pcg_name_en"]),
                classification_status=cast(
                    str,
                    classification_payload["classification_status"],
                ),
                reconciliation_status=cast(
                    str | None,
                    classification_payload["reconciliation_status"],
                ),
                confidence=cast(float | None, classification_payload["confidence"]),
                source=cast(str | None, classification_payload["source"]),
                reasoning=cast(str | None, classification_payload["reasoning"]),
                matched_rule_id=cast(
                    str | None,
                    classification_payload["matched_rule_id"],
                ),
                industry_type=industry_type,
                created_by="system",
            )
            readiness_status, reason_codes = evaluate_accounting_event_readiness(
                company_id=request.company_id,
                transaction_id=str(transaction_row["id"]),
                pcg_code=_nullable_str(record.get("pcg_code")),
                classification_status=str(record["classification_status"]),
                reconciliation_status=_nullable_str(record.get("reconciliation_status")),
            )
            # readiness 仍以既有规则为准，新增 reason code 只用于补充“低置信待复核”等解释性状态。
            reason_codes = _merge_reason_codes(
                reason_codes,
                classification_payload.get("additional_reason_codes"),
            )
            if record["classification_status"] == ClassificationStatus.CLASSIFICATION_FAILED.value:
                failed_count += 1
            if readiness_status is AccountingEventReadinessStatus.READY_FOR_ACCOUNTING_EVENT:
                ready_count += 1
            items.append(
                ClassificationRunItemContract(
                    transaction_id=str(transaction_row["id"]),
                    pcg_code=_nullable_str(record.get("pcg_code")),
                    classification_status=ClassificationStatus(
                        str(record["classification_status"])
                    ),
                    source=(
                        ClassificationSource(str(record["source"]))
                        if record.get("source")
                        else None
                    ),
                    confidence=_nullable_float(record.get("confidence")),
                    accounting_event_readiness_status=readiness_status,
                    reason_codes=reason_codes,
                )
            )

    response = ClassificationRunResponseContract(
        company_id=request.company_id,
        classified_count=len(transaction_mappings) - failed_count,
        failed_count=failed_count,
        ready_for_accounting_event_count=ready_count,
        items=items,
    )
    _log_classification_task_telemetry(
        auth_context=auth_context,
        job_type="classification",
        tool_name=CLASSIFICATION_TOOL_NAME,
        business_ref_type="classification_period",
        business_ref_id=f"{request.company_id}:{request.period_from}:{request.period_to}",
    )
    return response


def _log_classification_task_telemetry(
    *,
    auth_context: AuthContext,
    job_type: str,
    tool_name: str,
    business_ref_type: str,
    business_ref_id: str,
) -> None:
    """记录分类/对账任务的统一 telemetry。"""

    log_backend_task_lifecycle_events(
        logger=logger,
        message_template="classification_telemetry %s",
        module=CLASSIFICATION_MODULE_NAME,
        company_id=auth_context.company_id,
        role=normalize_backend_task_role(auth_context.role.value),
        channel=auth_context.channel.value,
        tool_name=tool_name,
        business_ref_type=business_ref_type,
        business_ref_id=business_ref_id,
        job_type=job_type,
    )


def _reconciliation_business_ref_type(request: MatchInvoiceRequestContract) -> str:
    if request.approval_ticket_id is not None:
        return "approval_ticket"
    if request.transaction_id is not None:
        return "transaction"
    return "company_scope"


def _reconciliation_business_ref_id(request: MatchInvoiceRequestContract) -> str:
    if request.approval_ticket_id is not None:
        return request.approval_ticket_id
    if request.transaction_id is not None:
        return request.transaction_id
    return request.company_id


def build_dashboard_summary(*, auth_context: AuthContext) -> DashboardSummaryContract:
    """汇总分类与对账 dashboard 指标。

    这里复用 readiness 判定，避免 dashboard 与正式入账前检查出现两套不同口径。
    low confidence 统计也与 LLM fallback 的人工复核阈值保持一致。
    """

    # 中文注释：交易列表存储层现在同时返回 `(rows, total)`，
    # dashboard 只需要逐行聚合摘要，因此这里显式丢弃 total，避免旧调用口径继续把元组当行对象遍历。
    rows, _ = list_transaction_list_rows(auth_context.company_id)
    pending_classification_count = 0
    low_confidence_count = 0
    pending_reconciliation_count = 0
    ready_for_accounting_event_count = 0

    for row in rows:
        classification_status = (
            _nullable_str(row.get("classification_status")) or ClassificationStatus.PENDING.value
        )
        confidence = _nullable_float(row.get("confidence"))
        reconciliation_status = str(row["reconciliation_status"])
        if classification_status in {
            ClassificationStatus.PENDING.value,
            ClassificationStatus.CLASSIFICATION_FAILED.value,
        }:
            pending_classification_count += 1
        if confidence is not None and confidence < 0.75:
            low_confidence_count += 1
        if reconciliation_status != ReconciliationStatus.MATCHED.value:
            pending_reconciliation_count += 1
        readiness_status, _ = evaluate_accounting_event_readiness(
            company_id=auth_context.company_id,
            transaction_id=str(row["id"]),
            pcg_code=_nullable_str(row.get("pcg_code")),
            classification_status=classification_status,
            reconciliation_status=reconciliation_status,
        )
        if readiness_status is AccountingEventReadinessStatus.READY_FOR_ACCOUNTING_EVENT:
            ready_for_accounting_event_count += 1

    return DashboardSummaryContract(
        company_id=auth_context.company_id,
        pending_classification_count=pending_classification_count,
        low_confidence_count=low_confidence_count,
        pending_reconciliation_count=pending_reconciliation_count,
        ready_for_accounting_event_count=ready_for_accounting_event_count,
    )


def evaluate_accounting_event_readiness(
    *,
    company_id: str,
    transaction_id: str,
    pcg_code: str | None,
    classification_status: str,
    reconciliation_status: str | None,
) -> tuple[AccountingEventReadinessStatus, list[str]]:
    """评估交易是否已具备进入会计事件的前置条件。

    本模块只做代理转发，但保留统一入口，目的是让分类域调用方无需了解 readiness
    具体落在 reconciliation 模块。这样也便于把“分类完成”“已对账”“是否需人工复核”
    视作同一业务闭环的一部分。
    """

    return reconciliation_app.evaluate_accounting_event_readiness(
        company_id=company_id,
        transaction_id=transaction_id,
        pcg_code=pcg_code,
        classification_status=classification_status,
        reconciliation_status=reconciliation_status,
    )
