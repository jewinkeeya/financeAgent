from __future__ import annotations

from dataclasses import dataclass
from typing import Final


@dataclass(frozen=True, slots=True)
class _ToolPolicySpec:
    canonical_module_hint: str
    aliases: tuple[str, ...]
    must_call_tools: tuple[str, ...]
    direct_answers: tuple[str, ...]
    clarify_before_tool: tuple[str, ...]
    hard_constraints: tuple[str, ...] = ()


_SHARED_DIRECT_ANSWERS: Final[tuple[str, ...]] = (
    "产品功能说明可直接回答。",
    "非高风险概念解释可直接回答。",
    "已落库且 Verification 已通过的结果解读可直接回答。",
    "当前 task_state 的状态说明可直接回答。",
)

_TOOL_POLICY_SPECS: Final[tuple[_ToolPolicySpec, ...]] = (
    _ToolPolicySpec(
        canonical_module_hint="ocr",
        aliases=(),
        must_call_tools=(
            "凭证/票据 OCR -> parse_invoice_document。",
            "银行流水解析 -> parse_bank_statement。",
            "OCR 字段确认或显式覆盖 -> confirm_parsed_fields。",
        ),
        direct_answers=_SHARED_DIRECT_ANSWERS,
        clarify_before_tool=(
            "文件类型或业务意图不明确时，先追问再调用。",
            "缺少待处理文件或 source_file 线索时，先追问再调用。",
        ),
    ),
    _ToolPolicySpec(
        canonical_module_hint="reconciliation",
        aliases=(),
        must_call_tools=(
            "银行流水与审批单匹配 -> match_invoice。",
            "交易 PCG 科目分类 -> classify_transactions。",
            "对话中修正分类 -> update_classification。",
        ),
        direct_answers=_SHARED_DIRECT_ANSWERS,
        clarify_before_tool=(
            "匹配对象或交易范围不明确时，先追问再调用。",
            "分类修正缺少交易标识或目标科目时，先追问再调用。",
        ),
    ),
    _ToolPolicySpec(
        canonical_module_hint="approval",
        aliases=("approvals",),
        must_call_tools=(
            "审批通过、拒绝或转交等正式动作必须走授权审批 Tool 或后端动作。",
        ),
        direct_answers=_SHARED_DIRECT_ANSWERS,
        clarify_before_tool=(
            "审批对象、决策人或动作意图不明确时，先追问再调用。",
        ),
    ),
    _ToolPolicySpec(
        canonical_module_hint="approval_intake",
        aliases=(),
        must_call_tools=(
            "报销或外部服务购买审批准备 -> prepare_approval_submission_card。",
        ),
        direct_answers=_SHARED_DIRECT_ANSWERS,
        clarify_before_tool=(
            "缺少 source_file_id、报销/服务购买意图不清晰时，先追问再调用。",
        ),
        hard_constraints=(
            "不得调用正式审批决策工具。",
            "不得声称已提交审批或已执行付款。",
        ),
    ),
    _ToolPolicySpec(
        canonical_module_hint="reporting",
        aliases=("reports",),
        must_call_tools=(
            "财务报表生成或导出 Bilan/CdR -> generate_report。",
        ),
        direct_answers=_SHARED_DIRECT_ANSWERS,
        clarify_before_tool=(
            "报表生成但当前期间有未分类交易时，说明状态并询问是否继续。",
            "报表期间或报表类型不明确时，先追问再调用。",
        ),
    ),
    _ToolPolicySpec(
        canonical_module_hint="analysis",
        aliases=(),
        must_call_tools=(
            "看趋势、占比、Top N 或某类支出明细 -> nl_query。",
            "受控数据查询、同比、排行或指标拆解 -> nl_query。",
        ),
        direct_answers=_SHARED_DIRECT_ANSWERS,
        clarify_before_tool=(
            "数据查询请求时间范围或指标口径不明确时，先确认范围再调 nl_query。",
        ),
        hard_constraints=(
            "生成报表或导出 Bilan/CdR 不走 nl_query，必须路由到 generate_report。",
        ),
    ),
    _ToolPolicySpec(
        canonical_module_hint="forecast",
        aliases=(),
        must_call_tools=(
            "预测、测算、盈亏平衡请求不进入 nl_query。",
            "统一说明公开版不包含财务预测/测算能力。",
        ),
        direct_answers=(
            "Forecast 能力未随公开版发布；只能说明该限制，不能提供入口。",
        ),
        clarify_before_tool=(
            "用户只表达泛化预测意图时，直接说明公开版不包含该能力。",
        ),
        hard_constraints=(
            "不得自行生成测算结果。",
            "不得把预测/测算请求包装成受控数据查询。",
        ),
    ),
)


def build_l7_tool_policy(module_hint: str) -> str:
    # L7 只声明 Tool 路由策略，不执行工具、不判断权限、不写业务结果。
    # 追问上限写在此层，供模型在信息不足时 fail closed，而不是臆造参数调用 Tool。
    normalized_module_hint = module_hint.strip().lower()
    spec = _resolve_tool_policy_spec(normalized_module_hint, original=module_hint)

    return "\n".join(
        (
            "L7 Tool Policy",
            f"module_hint={spec.canonical_module_hint}",
            f"requested_module_hint={normalized_module_hint}",
            "policy_scope=必须调用 Tool / 可直接回答 / 先追问再调用",
            "must_call_tools=" + "；".join(spec.must_call_tools),
            "direct_answers=" + "；".join(spec.direct_answers),
            "clarify_before_tool=" + "；".join(spec.clarify_before_tool),
            "clarification_limit=每次请求最多 1 个澄清问题。",
            "hard_constraints=" + "；".join(spec.hard_constraints),
        )
    )


def _resolve_tool_policy_spec(
    normalized_module_hint: str,
    *,
    original: str,
) -> _ToolPolicySpec:
    for spec in _TOOL_POLICY_SPECS:
        accepted_module_hints = (spec.canonical_module_hint, *spec.aliases)
        if normalized_module_hint in accepted_module_hints:
            return spec
    raise ValueError(f"unsupported prompt module_hint: {original}")
