"""
审批 Skill 的函数注册层。

`functions.py` 只负责“函数名 -> 处理函数”的路由，不做审批业务判断。
可类比 Java 的 Controller/Facade 层：接收统一参数，调用 service，返回统一结果对象。
"""

from collections.abc import Mapping

from keeya_skills.approvals.service import (
    build_approve_request_payload,
    build_close_approval_payload,
    build_reject_request_payload,
    build_return_for_supplement_payload,
    build_submit_customer_collection_payload,
    build_submit_expense_payload,
    build_submit_external_service_purchase_payload,
    build_supplement_expense_payload,
)
from keeya_skills.base import FunctionHandler
from keeya_skills.context import SkillContext
from keeya_skills.result import SkillResult


def _build_result(*, action: str, payload: Mapping[str, object]) -> SkillResult:
    """构造统一 SkillResult。
    Args:
        action: 当前函数名，对应工具动作名。
        payload: service 层返回的结构化结果。
    Returns:
        SkillResult: 统一的技能返回对象，status 从 payload.result_status 映射。
    """
    # SkillResult.status 直接映射 result_status，便于上层统一判断成功/失败分支。
    result_status = payload.get("result_status")
    status = str(result_status) if isinstance(result_status, str) else "ok"
    return SkillResult(
        skill="approvals",
        action=action,
        status=status,
        payload=payload,
    )


def submit_expense(context: SkillContext, arguments: Mapping[str, object]) -> SkillResult:
    """提交报销申请并进入审批状态机。
    Args:
        context: 技能运行上下文（公司、角色、渠道）。
        arguments: 报销提交参数（金额、票据、预审信息等）。
    Returns:
        SkillResult: 包含状态流转、规则命中、通知计划。
    """
    # 员工提交报销：进入审批状态机主入口。
    return _build_result(
        action="submit_expense",
        payload=build_submit_expense_payload(context, arguments),
    )


def submit_customer_collection(
    context: SkillContext, arguments: Mapping[str, object]
) -> SkillResult:
    """提交回款审批申请并进入审批状态机。
    Args:
        context: 技能运行上下文（公司、角色、渠道）。
        arguments: 回款提交参数（金额、到账凭证、付款方等）。
    Returns:
        SkillResult: 包含状态流转、规则命中、通知计划。
    """
    return _build_result(
        action="submit_customer_collection",
        payload=build_submit_customer_collection_payload(context, arguments),
    )


def submit_external_service_purchase(
    context: SkillContext, arguments: Mapping[str, object]
) -> SkillResult:
    """提交外部服务购买申请并进入审批状态机。
    Args:
        context: 技能运行上下文（公司、角色、渠道）。
        arguments: 外部服务购买提交参数（金额、供应商、预审信息等）。
    Returns:
        SkillResult: 包含状态流转、规则命中、通知计划。
    """
    # 外部服务购买提交：固定走 11.5 对应入口，触发更敏感的升级规则默认值。
    return _build_result(
        action="submit_external_service_purchase",
        payload=build_submit_external_service_purchase_payload(context, arguments),
    )


def supplement_expense(context: SkillContext, arguments: Mapping[str, object]) -> SkillResult:
    """提交补件并推进审批流转。
    Args:
        context: 技能运行上下文。
        arguments: 当前 ticket 与补件列表。
    Returns:
        SkillResult: 失败时返回 invalid_input/invalid_transition。
    """
    # 员工补件：只允许处理 pending_supplemental 状态。
    return _build_result(
        action="supplement_expense",
        payload=build_supplement_expense_payload(context, arguments),
    )


def approve_request(context: SkillContext, arguments: Mapping[str, object]) -> SkillResult:
    """执行“审批通过”动作。
    Args:
        context: 技能运行上下文。
        arguments: 当前 ticket 与可选升级判定参数。
    Returns:
        SkillResult: 可能进入 pending_owner 或 approved。
    """
    # 审批通过：可能推进到下一节点，也可能直接进入 approved。
    return _build_result(
        action="approve_request",
        payload=build_approve_request_payload(context, arguments),
    )


def reject_request(context: SkillContext, arguments: Mapping[str, object]) -> SkillResult:
    """执行“审批驳回”动作。
    Args:
        context: 技能运行上下文。
        arguments: 当前 ticket 与驳回原因 comment。
    Returns:
        SkillResult: 状态进入 rejected，并带通知计划。
    """
    # 审批驳回：要求 comment，状态进入 rejected。
    return _build_result(
        action="reject_request",
        payload=build_reject_request_payload(context, arguments),
    )


def return_for_supplement(context: SkillContext, arguments: Mapping[str, object]) -> SkillResult:
    """执行“退回补件”动作。
    Args:
        context: 技能运行上下文。
        arguments: 当前 ticket、退回原因、缺失项列表。
    Returns:
        SkillResult: 状态进入 pending_supplemental，并记录 resume_node。
    """
    # 退回补件：状态进入 pending_supplemental，并记录恢复节点。
    return _build_result(
        action="return_for_supplement",
        payload=build_return_for_supplement_payload(context, arguments),
    )


def close_approval(context: SkillContext, arguments: Mapping[str, object]) -> SkillResult:
    """执行审批归档（关闭）动作。
    Args:
        context: 技能运行上下文。
        arguments: 当前 ticket 与归档备注。
    Returns:
        SkillResult: approved/rejected 终态流转为 closed。
    """
    # 审批归档：approved/rejected 最终流转到 closed。
    return _build_result(
        action="close_approval",
        payload=build_close_approval_payload(context, arguments),
    )


FUNCTIONS: dict[str, FunctionHandler] = {
    # 审批技能仅暴露主函数名，避免多套命名并存导致调用口径分叉。
    "submit_expense": submit_expense,
    "submit_customer_collection": submit_customer_collection,
    "submit_external_service_purchase": submit_external_service_purchase,
    "supplement_expense": supplement_expense,
    "approve_request": approve_request,
    "reject_request": reject_request,
    "return_for_supplement": return_for_supplement,
    "close_approval": close_approval,
}
