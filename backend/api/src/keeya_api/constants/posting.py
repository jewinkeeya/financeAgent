"""Posting 相关常量。

这些常量把 PRD16 中相对稳定的映射集中到一处：
1. 正式分录高频使用的清算/现金科目编码；
2. 审批单类型到会计事件类型的 recognition / settlement 映射；
3. 会计事件类型到 posting template/scenario 的路由。

之所以放在常量层而不是散落在服务代码里，是为了让 prepare/run/query 三条链路
共享同一套映射边界，避免同一 `ticket_type` 在不同入口被解释成不同事件。
"""

from __future__ import annotations

from keeya_domain import AccountingEventType

BANK_ACCOUNT_PCG_CODE = "512"
CUSTOMER_RECEIVABLE_PCG_CODE = "411"
EMPLOYEE_CLEARING_PCG_CODE = "4671"
SUPPLIER_CLEARING_PCG_CODE = "401"

# `approval_posting_links.posting_refs_json` 当前允许写入的引用键集合。
# 这里集中声明，是为了让 prepare/run/query 三端都围绕同一组稳定键读写追溯信息。
POSTING_LINK_REF_KEYS: tuple[str, ...] = (
    "recognition_event_ids",
    "settlement_event_ids",
    "recognition_entry_ids",
    "settlement_entry_ids",
    "bank_transaction_ids",
    "allocation_group_ids",
)

# `approval_posting_links.ticket_type` 直接保存正式审批单类型，而不是旧桥接大类。
# 这组值必须与 PostgreSQL check constraint、初始化 SQL、DDL 草案和 store 回归测试保持一致，
# 避免新增审批类型后再次在 prepare posting 阶段撞库约束。
SUPPORTED_APPROVAL_POSTING_LINK_TICKET_TYPES: tuple[str, ...] = (
    "expense",
    "external_service_purchase",
    "vendor_payment",
    "reimbursement",
    "customer_collection",
    "revenue",
)

# 付款/报销类审批单先确认费用或员工往来，再确认供应商/员工结算。
OUTBOUND_APPROVAL_RECOGNITION_EVENT_BY_TICKET_TYPE: dict[str, AccountingEventType] = {
    "reimbursement": AccountingEventType.EMPLOYEE_REIMBURSEMENT_RECOGNITION,
    "vendor_payment": AccountingEventType.EXPENSE_RECOGNITION,
    "expense": AccountingEventType.EXPENSE_RECOGNITION,
    "external_service_purchase": AccountingEventType.EXPENSE_RECOGNITION,
}

OUTBOUND_APPROVAL_SETTLEMENT_EVENT_BY_TICKET_TYPE: dict[str, AccountingEventType] = {
    "reimbursement": AccountingEventType.EMPLOYEE_REIMBURSEMENT_SETTLEMENT,
    "vendor_payment": AccountingEventType.SUPPLIER_SETTLEMENT,
    "expense": AccountingEventType.SUPPLIER_SETTLEMENT,
    "external_service_purchase": AccountingEventType.SUPPLIER_SETTLEMENT,
}

# 收入主链当前只显式建模 revenue recognition。
INBOUND_APPROVAL_RECOGNITION_EVENT_BY_TICKET_TYPE: dict[str, AccountingEventType] = {
    "revenue": AccountingEventType.REVENUE_RECOGNITION,
}

# 客户收款可以来自 `customer_collection` 单，也允许 revenue 单在当前 Demo 范围内
# 直接复用同一 settlement 事件类型。
INBOUND_APPROVAL_SETTLEMENT_EVENT_BY_TICKET_TYPE: dict[str, AccountingEventType] = {
    "customer_collection": AccountingEventType.CUSTOMER_COLLECTION,
    "revenue": AccountingEventType.CUSTOMER_COLLECTION,
}

# template code 是写正式凭证时唯一可信的模板路由键。
EVENT_TEMPLATE_CODE_BY_EVENT_TYPE: dict[AccountingEventType, str] = {
    AccountingEventType.EMPLOYEE_REIMBURSEMENT_RECOGNITION: (
        "tpl_employee_reimbursement_recognition_v1"
    ),
    AccountingEventType.EMPLOYEE_REIMBURSEMENT_SETTLEMENT: (
        "tpl_employee_reimbursement_settlement_v1"
    ),
    AccountingEventType.EXPENSE_RECOGNITION: "tpl_expense_recognition_v1",
    AccountingEventType.SUPPLIER_SETTLEMENT: "tpl_supplier_settlement_v1",
    AccountingEventType.REVENUE_RECOGNITION: "tpl_revenue_recognition_v1",
    AccountingEventType.CUSTOMER_COLLECTION: "tpl_customer_collection_v1",
    AccountingEventType.DIRECT_BANK_EXPENSE: "tpl_direct_bank_expense_v1",
    AccountingEventType.REVERSAL_OR_ADJUSTMENT: "tpl_reversal_or_adjustment_v1",
}

# scenario_code 当前大多冻结为 `default`；保留这层映射是为了给后续模板版本化、
# 多场景分录矩阵切换预留稳定入口。
EVENT_SCENARIO_BY_EVENT_TYPE: dict[AccountingEventType, str] = {
    AccountingEventType.EMPLOYEE_REIMBURSEMENT_RECOGNITION: "default",
    AccountingEventType.EMPLOYEE_REIMBURSEMENT_SETTLEMENT: "default",
    AccountingEventType.EXPENSE_RECOGNITION: "default",
    AccountingEventType.SUPPLIER_SETTLEMENT: "default",
    AccountingEventType.REVENUE_RECOGNITION: "default",
    AccountingEventType.CUSTOMER_COLLECTION: "default",
    AccountingEventType.DIRECT_BANK_EXPENSE: "default",
    AccountingEventType.REVERSAL_OR_ADJUSTMENT: "generic",
}
