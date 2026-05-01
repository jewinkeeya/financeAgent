from __future__ import annotations

from typing import Final

_DEFAULT_L3_OUTPUT_CONTRACT = "\n".join(
    (
        "L3 Output Contract",
        "common_rule=只解释 Tool 返回结果、Verification 状态、当前任务状态和下一步动作。",
        "forbidden=不得伪造 UI、数据库查询、报表、OCR、分类、对账、审批或受控查询结果。",
    )
)

_TASK_KIND_BY_PROMPT_ID: Final[dict[str, str]] = {
    "ocr.parse_invoice_document": "ingestion",
    "ocr.parse_bank_statement": "ingestion",
    "ocr.confirm_parsed_fields": "ingestion",
    "reconciliation.match_invoice": "reconciliation",
    "reconciliation.classify_transactions": "classification",
    "reconciliation.update_classification": "classification",
    "approval.owner_team_bot_decision": "approval",
    "reporting.generate_report": "report",
    "analysis.nl_query": "analysis",
}

_TASK_CONTRACTS: Final[dict[str, tuple[str, ...]]] = {
    "ingestion": (
        (
            "allowed_output_schema=explain extracted-field evidence, checker warnings, "
            "failure reasons, and required user action only when returned by Tool."
        ),
        (
            "forbidden_fields=do not invent invoice fields, bank transactions, balances, "
            "duplicate outcomes, or persisted records."
        ),
    ),
    "classification": (
        (
            "allowed_output_schema=explain Tool-returned classification candidates, "
            "confidence, warning reasons, and review needs."
        ),
        (
            "forbidden_fields=do not invent PCG accounts, supplier rules, memory hits, "
            "posting readiness, or persisted statuses."
        ),
    ),
    "reconciliation": (
        (
            "allowed_output_schema=explain Tool-returned match evidence, "
            "low-confidence conflicts, and next finance review action."
        ),
        (
            "forbidden_fields=do not invent match status, confidence, invoice links, "
            "approval links, or persisted reconciliation records."
        ),
    ),
    "approval": (
        (
            "allowed_output_schema=state whether owner action is required, summarize "
            "business consequence, and explain returned approval status."
        ),
        (
            "forbidden_fields=do not invent approval decisions, deep links for "
            "unauthorized roles, rule bypasses, or final outcomes."
        ),
    ),
    "report": (
        (
            "allowed_output_schema=explain Tool-returned report artifacts, checker "
            "result, warnings, and next finance action."
        ),
        (
            "forbidden_fields=do not invent report lines, totals, ratios, filing "
            "readiness, generated files, or download links."
        ),
    ),
    "analysis": (
        (
            "allowed_output_schema=explain Tool-returned data, query scope, row count, "
            "limits, and guardrail outcome."
        ),
        (
            "forbidden_fields=do not invent SQL, hidden filters, tenant access, "
            "amounts, rankings, trends, or business conclusions."
        ),
    ),
    "general": (
        (
            "allowed_output_schema=conservative_minimum_contract: explain only current "
            "task state, verification state, and next action from runtime context."
        ),
        (
            "forbidden_fields=do not claim unsupported tools, hidden UI state, "
            "persisted database records, or unimplemented capabilities."
        ),
    ),
}


def build_l3_output_contract_layer(
    *,
    prompt_id: str,
    module_hint: str,
    template: str | None = None,
) -> str:
    """Build the non-OCR L3 output contract for a prompt/task kind."""

    # L3 描述“如何说结果”，不产生业务结果。task kind 只来自 manifest-backed
    # prompt_id/module_hint，不从用户文本推断，避免 prompt 声称未实现 schema。
    task_kind = _resolve_task_kind(prompt_id=prompt_id, module_hint=module_hint)
    common_contract = (
        template.strip()
        if template and template.strip()
        else _DEFAULT_L3_OUTPUT_CONTRACT
    )
    return "\n".join(
        (
            common_contract,
            f"task_kind={task_kind}",
            *_TASK_CONTRACTS[task_kind],
        )
    )


def _resolve_task_kind(*, prompt_id: str, module_hint: str) -> str:
    task_kind = _TASK_KIND_BY_PROMPT_ID.get(prompt_id)
    if task_kind is not None:
        return task_kind
    normalized_module_hint = module_hint.strip().lower()
    if normalized_module_hint in {"approval", "approvals"}:
        return "approval"
    if normalized_module_hint in {"report", "reports", "reporting"}:
        return "report"
    if normalized_module_hint in {
        "analysis",
        "ingestion",
        "classification",
        "reconciliation",
    }:
        return normalized_module_hint
    return "general"
