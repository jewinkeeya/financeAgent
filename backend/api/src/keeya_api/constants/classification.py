"""分类/对账领域常量。

本文件只承载 PRD09 里已经冻结的阈值和枚举集合，供分类、自动对账、expense policy
 与 readiness 判断共享使用。这里禁止把“为了让某条样例通过”的临时值散落到业务代码，
 否则会破坏分类可信度与 reviewer 对口径变更的追踪能力。
"""

from __future__ import annotations

# 金额容差用于审批单与流水匹配，以及 allocation 平衡校验；单位是分。
AMOUNT_TOLERANCE_MINOR = 5
# 评分阈值只影响自动匹配是否可直接落地，不等于会计层面的最终可信度。
HIGH_CONFIDENCE_SCORE = 75.0
MEDIUM_CONFIDENCE_SCORE = 50.0
EXACT_REFERENCE_SCORE = 100.0
# 发票/审批单已完成绑定时，分类优先走确定性推断，因此给固定高置信分值。
INVOICE_INFERENCE_CONFIDENCE = 0.95
# 人工修正是最终确认结果，置信度固定为满值。
MANUAL_CORRECTION_CONFIDENCE = 1.0
# 超期前的提醒窗口，只用于提示 near deadline，不改变正式截止日。
EXPENSE_POLICY_NEAR_DEADLINE_DAYS = 15
EXPENSE_POLICY_REASON_OVERDUE = "expense_submission_overdue"
EXPENSE_POLICY_REASON_NEAR_DEADLINE = "expense_submission_near_deadline"

# 报销时效门槛按金额档位区分；应用层会按从小到大顺序命中首个阈值。
EXPENSE_POLICY_THRESHOLDS_DAYS: tuple[tuple[int, int], ...] = (
    (20_000, 90),
    (200_000, 180),
)

# 目前直接费用类科目只要分类完成即可进入 readiness，不强制等待 settlement context。
DIRECT_EXPENSE_CODE_PREFIXES: tuple[str, ...] = ("6",)
# 往来/清账类科目必须先补齐 reconciliation，上层不能绕过这一 backstop。
SETTLEMENT_REQUIRED_CODES: set[str] = {"401", "411", "706", "707"}

# 出账类审批单必须对应负数流水，供方向校验使用。
OUTBOUND_TICKET_TYPES: set[str] = {
    "vendor_payment",
    "expense",
    "reimbursement",
    "external_service_purchase",
}

# 仅这些审批类型适用报销时效策略。
EXPENSE_POLICY_TICKET_TYPES: set[str] = {
    "expense",
    "reimbursement",
}

# 入账类审批单必须对应正数流水，供方向校验使用。
INBOUND_TICKET_TYPES: set[str] = {
    "customer_collection",
    "revenue",
}
