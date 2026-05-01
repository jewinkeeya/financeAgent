from collections.abc import Mapping

from keeya_skills.base import FunctionHandler
from keeya_skills.context import SkillContext
from keeya_skills.reconciliation.service import (
    build_classification_batch_payload,
    build_llm_fallback_payload,
    build_match_invoice_payload,
    build_update_classification_payload,
    is_llm_fallback_mode,
)
from keeya_skills.result import SkillResult


def match_invoice(
    context: SkillContext,
    arguments: Mapping[str, object],
) -> SkillResult:
    # 正常 runtime 入口只做 SkillResult 包装，正式对账逻辑在 service 层转给
    # API application service；这样可以保持 tool registry 的轻量边界，同时避免
    # 在 functions.py 中堆叠业务分支。
    return _result_from_payload("match_invoice", build_match_invoice_payload(context, arguments))


def classify_transactions(
    context: SkillContext,
    arguments: Mapping[str, object],
) -> SkillResult:
    # classify_transactions 既是用户可见 tool，也是 API 分类服务的内部 LLM fallback
    # 调用名。这里必须先识别 fallback 模式并短路，否则会重新进入批量分类服务形成递归。
    if is_llm_fallback_mode(context, arguments):
        return _result_from_payload(
            "classify_transactions",
            build_llm_fallback_payload(context, arguments),
        )
    return _result_from_payload(
        "classify_transactions",
        build_classification_batch_payload(context, arguments),
    )


def update_classification(
    context: SkillContext,
    arguments: Mapping[str, object],
) -> SkillResult:
    # 手工改类必须复用 API 侧人工修正入口，才能保留 company guard、角色权限、
    # apply_to_future 规则记忆校验和正式分类表 UPSERT 语义。
    return _result_from_payload(
        "update_classification",
        build_update_classification_payload(context, arguments),
    )


def _result_from_payload(action: str, payload: Mapping[str, object]) -> SkillResult:
    status = payload.get("result_status")
    return SkillResult(
        skill="reconciliation",
        action=action,
        status=str(status) if isinstance(status, str) else "ok",
        payload=payload,
    )


FUNCTIONS: dict[str, FunctionHandler] = {
    "match_invoice": match_invoice,
    "classify_transactions": classify_transactions,
    "update_classification": update_classification,
}
