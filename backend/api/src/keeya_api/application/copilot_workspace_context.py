"""Copilot workspace context helpers.

本模块只处理前端通过 CopilotKit context 传来的低敏页面摘要。它不访问数据库、
不执行工具，也不把页面上下文提升为正式业务事实；正式财务状态仍以后端业务表和
tool/service 结果为准。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

WorkspaceContextValue = bool | int | float | str | None


@dataclass(frozen=True, slots=True)
class WorkspaceArtifactContext:
    artifact_id: str
    artifact_type: str
    display_name: str
    module_hint: str
    source_file_id: str | None
    status: Mapping[str, WorkspaceContextValue]
    summary: Mapping[str, WorkspaceContextValue]

    @property
    def category_state(self) -> str:
        return _read_string(self.status, "category_state", "categoryState") or "unknown"

    @property
    def category_display(self) -> str:
        return _read_string(self.summary, "category_display", "categoryDisplay") or "—"

    @property
    def verification_status(self) -> str:
        return (
            _read_string(self.status, "verification_status", "verificationStatus")
            or "pending"
        )

    @property
    def match_state(self) -> str:
        return _read_string(self.status, "match_state", "matchState") or "unknown"


InvoiceArtifactContext = WorkspaceArtifactContext


def extract_current_workspace_artifact_context(
    request_payload: Mapping[str, object],
) -> WorkspaceArtifactContext | None:
    """从 CopilotKit run payload 中读取当前详情页的结构化业务对象上下文。"""

    # 中文注释：前端会通过 useAgentContext 注入 currentArtifact。这里只做递归只读查找，
    # 不从 URL、聊天文本或临时页面缓存反推业务对象，避免把展示状态提升成正式财务真相。
    for candidate in (
        request_payload.get("context"),
        request_payload.get("state"),
        request_payload.get("forwardedProps"),
    ):
        artifact = _find_workspace_artifact_mapping(candidate)
        if artifact is not None:
            return _normalize_workspace_artifact_context(artifact)
    return None


def extract_current_invoice_artifact_context(
    request_payload: Mapping[str, object],
) -> InvoiceArtifactContext | None:
    """从 CopilotKit run payload 中读取当前发票详情页的结构化上下文。"""

    artifact = extract_current_workspace_artifact_context(request_payload)
    if artifact is None or artifact.artifact_type != "invoice":
        return None
    return artifact


def is_invoice_category_context_question(user_message: str) -> bool:
    """判断用户是否在追问当前凭证分类缺失原因，而不是要求批量分类执行。"""

    normalized = user_message.strip()
    lowered = normalized.lower()
    if not normalized:
        return False
    has_category_word = (
        "分类" in normalized
        or "科目" in normalized
        or "category" in lowered
        or "pcg" in lowered
    )
    has_explanation_word = (
        "为什么" in normalized
        or "为啥" in normalized
        or "没有" in normalized
        or "why" in lowered
        or "missing" in lowered
        or "empty" in lowered
        or "blank" in lowered
    )
    return has_category_word and has_explanation_word


def is_workspace_artifact_context_question(user_message: str) -> bool:
    """判断用户是否在追问当前详情对象，而不是发起新的工具执行。"""

    normalized = user_message.strip()
    lowered = normalized.lower()
    if not normalized:
        return False
    has_context_pointer = (
        "当前" in normalized
        or "这个" in normalized
        or "这条" in normalized
        or "这份" in normalized
        or "this" in lowered
        or "current" in lowered
    )
    has_explanation_word = (
        "为什么" in normalized
        or "为何" in normalized
        or "为啥" in normalized
        or "原因" in normalized
        or "状态" in normalized
        or "解释" in normalized
        or "没有" in normalized
        or "缺" in normalized
        or "why" in lowered
        or "status" in lowered
        or "explain" in lowered
        or "missing" in lowered
        or "warning" in lowered
        or "warn" in lowered
    )
    return has_context_pointer and has_explanation_word


def build_invoice_category_context_explanation(
    artifact: InvoiceArtifactContext,
) -> str:
    """基于当前凭证上下文解释分类缺失边界，不伪造分类结果。"""

    # 中文注释：这里的回答只解释“当前页为什么看起来没有分类”这一展示状态。
    # 它不能补猜 PCG，也不能说分类工具已经执行；PRD08/09 明确要求单张 OCR 凭证
    # 只有在绑定 approved 审批单或明确 transaction/period 范围后才进入下游分类/对账。
    category_display = artifact.category_display or "—"
    return (
        f"当前页的凭证是 {artifact.display_name}，Category 仍显示为 {category_display}。"
        f"我现在拿到的是这张凭证的 OCR 复核上下文："
        f"verification_status={artifact.verification_status}，match_state={artifact.match_state}。"
        "按当前 PRD 边界，单张已确认 OCR 凭证不会单独触发 09 分类/对账；"
        "只有绑定到 approved 审批单，或给出明确的 bank transaction / period 范围后，"
        "才会进入正式分类工具。"
    )


def build_workspace_artifact_context_explanation(
    artifact: WorkspaceArtifactContext,
    *,
    intent: str,
) -> str:
    """用当前详情对象摘要回答上下文追问，不启动任何写入或计算工具。"""

    # 中文注释：这段解释只证明“右侧助手已经拿到当前页对象摘要”。
    # 它可以复述状态、金额、期间和引用，但不能补造分类、审批结论、报表数字或对账结果。
    if artifact.artifact_type == "transaction" and intent == "classification":
        classification_status = _read_context_value(
            artifact.status,
            "classification_status",
        )
        reconciliation_status = _read_context_value(
            artifact.status,
            "reconciliation_status",
        )
        return (
            f"I can see the current bank transaction context: {artifact.display_name} "
            f"(artifact_id={artifact.artifact_id}). "
            f"classification_status={classification_status}, "
            f"pcg_code={_read_context_value(artifact.summary, 'pcg_code')}, "
            f"reconciliation_status={reconciliation_status}. "
            "I do not need a period to explain this row, but any classification write still "
            "has to go through the controlled classification flow with an explicit PCG selection."
        )

    if artifact.artifact_type == "report":
        return (
            f"I can see the current report artifact: {artifact.display_name} "
            f"(artifact_id={artifact.artifact_id}). "
            f"verification_status={_read_context_value(artifact.status, 'verification_status')}, "
            f"warning_count={_read_context_value(artifact.status, 'warning_count')}, "
            f"period={_read_context_value(artifact.summary, 'period_from')}.."
            f"{_read_context_value(artifact.summary, 'period_to')}. "
            "This is the generated report snapshot context only; I will not recalculate or "
            "finalize a report from chat text."
        )

    if artifact.artifact_type == "approval_ticket":
        return (
            f"I can see the current approval ticket: {artifact.display_name} "
            f"(artifact_id={artifact.artifact_id}). "
            f"status={_read_context_value(artifact.status, 'status')}, "
            f"current_node={_read_context_value(artifact.status, 'current_node')}, "
            f"amount={_read_context_value(artifact.summary, 'amount')}. "
            "Approval actions still require the controlled approval state machine and an "
            "explicit user action."
        )

    if artifact.artifact_type == "task":
        return (
            f"I can see the current task: {artifact.display_name} "
            f"(artifact_id={artifact.artifact_id}). "
            f"job_type={_read_context_value(artifact.summary, 'job_type')}, "
            f"job_state={_read_context_value(artifact.status, 'job_state')}, "
            f"action_state={_read_context_value(artifact.status, 'action_state')}. "
            "Any confirmation or retry still has to use the backend task action endpoint."
        )

    if artifact.artifact_type == "forecast":
        # 中文注释：公开版不承接 forecast workspace context。即便旧前端状态或
        # 测试 payload 误传 forecast artifact，也只能说明能力未发布，不能复述
        # forecast 摘要或把页面缓存提升成财务事实。
        return (
            "Forecasting is not included in this public distribution. "
            "I will not use workspace forecast context or generate forecast values "
            "from chat text."
        )

    return (
        f"I can see the current workspace artifact: {artifact.display_name} "
        f"(artifact_type={artifact.artifact_type}, artifact_id={artifact.artifact_id}). "
        "I can use this as page context for explanation, but formal finance results still "
        "must come from controlled backend tools."
    )


def build_workspace_artifact_context_result(
    artifact: WorkspaceArtifactContext,
    *,
    intent: str,
) -> dict[str, object]:
    """构造 context explanation 的稳定 result 片段。"""

    return {
        "reply_kind": f"{intent}_context_explanation"
        if intent != "plain_text"
        else "workspace_context_explanation",
        "reason_code": "current_artifact_context_available",
        "artifact_id": artifact.artifact_id,
        "artifact_type": artifact.artifact_type,
        "module_hint": artifact.module_hint,
        "source_file_id": artifact.source_file_id,
    }


def _find_workspace_artifact_mapping(value: object) -> Mapping[str, object] | None:
    if isinstance(value, Mapping):
        explicit = value.get("currentArtifact") or value.get("current_artifact")
        if isinstance(explicit, Mapping) and _is_workspace_artifact(explicit):
            return explicit
        if _is_workspace_artifact(value):
            return value
        for nested_value in value.values():
            nested_artifact = _find_workspace_artifact_mapping(nested_value)
            if nested_artifact is not None:
                return nested_artifact
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for nested_value in value:
            nested_artifact = _find_workspace_artifact_mapping(nested_value)
            if nested_artifact is not None:
                return nested_artifact
    return None


def _is_workspace_artifact(value: Mapping[str, object]) -> bool:
    artifact_type = _read_string(value, "artifact_type", "artifactType", "type")
    artifact_id = _read_string(value, "artifact_id", "artifactId", "id")
    return artifact_type is not None and artifact_id is not None


def _normalize_workspace_artifact_context(
    value: Mapping[str, object],
) -> WorkspaceArtifactContext | None:
    artifact_id = _read_string(value, "artifact_id", "artifactId", "id")
    artifact_type = _read_string(value, "artifact_type", "artifactType", "type")
    if artifact_id is None or artifact_type is None:
        return None
    status = _read_mapping(value.get("status"))
    summary = _read_mapping(value.get("summary"))
    display_name = (
        _read_string(value, "display_name", "displayName", "label")
        or _read_string(summary, "supplier_name", "supplierName")
        or _read_string(summary, "counterparty_name", "counterpartyName")
        or artifact_id
    )
    return WorkspaceArtifactContext(
        artifact_id=artifact_id,
        artifact_type=artifact_type,
        display_name=display_name,
        module_hint=_read_string(value, "module_hint", "moduleHint") or "general",
        source_file_id=_read_string(value, "source_file_id", "sourceFileId"),
        status=_read_context_record(status),
        summary=_read_context_record(summary),
    )


def _read_mapping(value: object) -> Mapping[str, object]:
    if isinstance(value, Mapping):
        return value
    return {}


def _read_context_record(value: Mapping[str, object]) -> Mapping[str, WorkspaceContextValue]:
    context: dict[str, WorkspaceContextValue] = {}
    for key, raw_value in value.items():
        if raw_value is None or isinstance(raw_value, (bool, int, float, str)):
            context[key] = raw_value
    return context


def _read_context_value(value: Mapping[str, WorkspaceContextValue], key: str) -> str:
    raw_value = value.get(key)
    if raw_value is None:
        return "null"
    return str(raw_value)


def _read_string(
    value: Mapping[str, object] | Mapping[str, WorkspaceContextValue],
    *keys: str,
) -> str | None:
    for key in keys:
        raw_value = value.get(key)
        if isinstance(raw_value, str) and raw_value.strip():
            return raw_value.strip()
    return None
