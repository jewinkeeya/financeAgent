from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path

from keeya_api.infra.ocr_prompt_reference import (
    InvalidOcrPromptContextError,
    ManifestBackedPromptRuntimeBuilder,
    PromptReference,
    PromptRuntimeLayer,
)
from keeya_api.infra.prompt_layers.l2_financial_guardrail import (
    build_l2_financial_guardrail_layer,
)
from keeya_api.infra.prompt_layers.l3_output_contract import (
    build_l3_output_contract_layer,
)
from keeya_api.infra.prompt_layers.l7_tool_policy import (
    ToolPolicyMismatch,
    build_l7_tool_policy_layer,
)
from keeya_api.infra.prompt_layers.l10_memory_summary import (
    build_l10_correction_memory_summary,
)
from keeya_api.infra.prompt_runtime_registry import (
    DEFAULT_MEMORY_SUMMARY_MAX_CHARS,
    PromptRuntimeToolPolicy,
)
from keeya_contracts.prompts import PromptRuntimeReferenceContract
from keeya_contracts.shared import OcrRuntimeContextContract
from keeya_domain import Channel

_TEMPLATE_PLACEHOLDER_PATTERN = re.compile(r"\{\{([a-zA-Z0-9_]+)\}\}")


def build_prompt_runtime_builder(
    manifest_path: Path,
    *,
    layer_texts: Mapping[str, str] | None = None,
    tool_policy: PromptRuntimeToolPolicy | None = None,
    memory_payload: Mapping[str, object] | None = None,
    memory_summary_max_chars: int = DEFAULT_MEMORY_SUMMARY_MAX_CHARS,
    layer_order: tuple[str, ...] | None = None,
) -> ManifestBackedPromptRuntimeBuilder[OcrRuntimeContextContract]:
    # 中文注释：resolver 只负责编排选择，这个 helper 集中维护 L1-L10
    # section composition，避免在大型 resolver 文件中继续堆 prompt 细节。
    resolved_layer_texts = layer_texts or {}
    memory_summary = build_l10_correction_memory_summary(
        memory_payload,
        max_chars=memory_summary_max_chars,
    )

    def _financial_guardrail_items(
        prompt_reference: PromptReference,
        runtime_context: OcrRuntimeContextContract,
    ) -> Mapping[str, object]:
        return _build_financial_guardrail_items(
            prompt_reference,
            runtime_context,
            layer_texts=resolved_layer_texts,
        )

    def _output_contract_items(
        prompt_reference: PromptReference,
        runtime_context: OcrRuntimeContextContract,
    ) -> Mapping[str, object]:
        return _build_output_contract_items(
            prompt_reference,
            runtime_context,
            layer_texts=resolved_layer_texts,
        )

    def _tool_policy_items(
        prompt_reference: PromptReference,
        runtime_context: OcrRuntimeContextContract,
    ) -> Mapping[str, object]:
        return _build_tool_policy_items(
            prompt_reference,
            runtime_context,
            layer_texts=resolved_layer_texts,
            tool_policy=tool_policy,
        )

    def _base_policy_items(
        prompt_reference: PromptReference,
        runtime_context: OcrRuntimeContextContract,
    ) -> Mapping[str, object]:
        return _build_base_policy_items(
            prompt_reference,
            runtime_context,
            layer_texts=resolved_layer_texts,
        )

    def _role_policy_items(
        prompt_reference: PromptReference,
        runtime_context: OcrRuntimeContextContract,
    ) -> Mapping[str, object]:
        return _build_role_policy_items(
            prompt_reference,
            runtime_context,
            layer_texts=resolved_layer_texts,
        )

    def _channel_policy_items(
        prompt_reference: PromptReference,
        runtime_context: OcrRuntimeContextContract,
    ) -> Mapping[str, object]:
        return _build_channel_policy_items(
            prompt_reference,
            runtime_context,
            layer_texts=resolved_layer_texts,
        )

    def _module_policy_items(
        prompt_reference: PromptReference,
        runtime_context: OcrRuntimeContextContract,
    ) -> Mapping[str, object]:
        return _build_module_policy_items(
            prompt_reference,
            runtime_context,
            layer_texts=resolved_layer_texts,
        )

    def _runtime_context_items(
        prompt_reference: PromptReference,
        runtime_context: OcrRuntimeContextContract,
    ) -> Mapping[str, object]:
        return _build_runtime_context_items(
            prompt_reference,
            runtime_context,
            layer_texts=resolved_layer_texts,
        )

    def _task_verification_items(
        prompt_reference: PromptReference,
        runtime_context: OcrRuntimeContextContract,
    ) -> Mapping[str, object]:
        return _build_task_verification_items(
            prompt_reference,
            runtime_context,
            layer_texts=resolved_layer_texts,
        )

    section_by_ref_name = {
        "l1_base_policy": PromptRuntimeLayer(
            key="base_policy",
            layer_name="l1_base_policy",
            outer_tag="l1_base_policy",
            inner_tag="base_policy",
            resolve_items=_base_policy_items,
        ),
        "l2_financial_guardrail": PromptRuntimeLayer(
            key="financial_guardrail",
            layer_name="l2_financial_guardrail",
            outer_tag="l2_financial_guardrail",
            inner_tag="financial_guardrail",
            resolve_items=_financial_guardrail_items,
        ),
        "l3_output_contract": PromptRuntimeLayer(
            key="output_contract",
            layer_name="l3_output_contract",
            outer_tag="l3_output_contract",
            inner_tag="output_contract",
            resolve_items=_output_contract_items,
        ),
        "l4_role_policy": PromptRuntimeLayer(
            key="role_policy",
            layer_name="l4_role_policy",
            outer_tag="l4_role_policy",
            inner_tag="role_policy",
            resolve_items=_role_policy_items,
        ),
        "l5_channel_policy": PromptRuntimeLayer(
            key="channel_policy",
            layer_name="l5_channel_policy",
            outer_tag="l5_channel_policy",
            inner_tag="channel_policy",
            resolve_items=_channel_policy_items,
        ),
        "l6_module_policy": PromptRuntimeLayer(
            key="module_policy",
            layer_name="l6_module_policy",
            outer_tag="l6_module_policy",
            inner_tag="module_policy",
            resolve_items=_module_policy_items,
        ),
        "l7_tool_policy": PromptRuntimeLayer(
            key="tool_policy",
            layer_name="l7_tool_policy",
            outer_tag="l7_tool_policy",
            inner_tag="tool_policy",
            resolve_items=_tool_policy_items,
        ),
        "l8_runtime_context": PromptRuntimeLayer(
            key="runtime_context",
            layer_name="l8_runtime_context",
            outer_tag="l8_runtime_context",
            inner_tag="runtime_context",
            resolve_items=_runtime_context_items,
        ),
        "l9_task_verifier": PromptRuntimeLayer(
            key="task_verification",
            layer_name="l9_task_verification",
            outer_tag="l9_task_verifier",
            inner_tag="task_verification",
            resolve_items=_task_verification_items,
        ),
    }
    if memory_summary is not None:
        def _memory_summary_items(
            prompt_reference: PromptReference,
            runtime_context: OcrRuntimeContextContract,
        ) -> Mapping[str, object]:
            return _build_memory_summary_items(
                prompt_reference,
                runtime_context,
                memory_summary=memory_summary,
            )

        section_by_ref_name["l10_memory_summary"] = PromptRuntimeLayer(
            key="memory_summary",
            layer_name="l10_memory_summary",
            outer_tag="l10_memory_summary",
            inner_tag="memory_summary",
            resolve_items=_memory_summary_items,
        )
    resolved_layer_order = layer_order or tuple(section_by_ref_name)
    sections = tuple(
        section_by_ref_name[layer_name]
        for layer_name in resolved_layer_order
        if layer_name in section_by_ref_name
    )
    return ManifestBackedPromptRuntimeBuilder[OcrRuntimeContextContract](
        manifest_path=manifest_path,
        metadata_factory=_build_prompt_metadata,
        context_role_resolver=_context_role,
        context_channel_resolver=_context_channel,
        sections=tuple(sections),
    )


def _build_prompt_metadata(
    prompt_reference: PromptReference,
    runtime_context: OcrRuntimeContextContract,
) -> PromptRuntimeReferenceContract:
    return PromptRuntimeReferenceContract(
        prompt_id=prompt_reference.prompt_id,
        prompt_version=prompt_reference.prompt_version,
        prompt_path=prompt_reference.path,
        module_hint=prompt_reference.module_hint,
        role=runtime_context.role,
        channel=runtime_context.channel,
    )


def _context_role(runtime_context: OcrRuntimeContextContract) -> str:
    return runtime_context.role


def _context_channel(runtime_context: OcrRuntimeContextContract) -> str:
    return runtime_context.channel.value


def _build_base_policy_items(
    _prompt_reference: PromptReference,
    runtime_context: OcrRuntimeContextContract,
    *,
    layer_texts: Mapping[str, str],
) -> Mapping[str, object]:
    return {
        "policy": _render_layer_template(
            layer_texts.get("l1_base_policy"),
            {
                "locale": runtime_context.locale,
                "company_id": runtime_context.company_id,
                "allowed_actions": ",".join(runtime_context.allowed_actions),
            },
        ),
        "reply_locale": runtime_context.locale,
        "company_scope": runtime_context.company_id,
        "company_id": runtime_context.company_id,
        "allowed_actions": ",".join(runtime_context.allowed_actions),
        "tool_execution": "required_for_manifest_declared_routes",
        "do_not_fabricate_financial_facts": "true",
        "treat_unverified_results_as_non_final": "true",
    }


def _build_financial_guardrail_items(
    _prompt_reference: PromptReference,
    _runtime_context: OcrRuntimeContextContract,
    *,
    layer_texts: Mapping[str, str],
) -> Mapping[str, object]:
    return {
        "policy": build_l2_financial_guardrail_layer(
            layer_texts.get("l2_financial_guardrail")
        )
    }


def _build_output_contract_items(
    prompt_reference: PromptReference,
    _runtime_context: OcrRuntimeContextContract,
    *,
    layer_texts: Mapping[str, str],
) -> Mapping[str, object]:
    return {
        "contract": build_l3_output_contract_layer(
            prompt_id=prompt_reference.prompt_id,
            module_hint=prompt_reference.module_hint,
            template=layer_texts.get("l3_output_contract"),
        )
    }


def _build_role_policy_items(
    prompt_reference: PromptReference,
    runtime_context: OcrRuntimeContextContract,
    *,
    layer_texts: Mapping[str, str],
) -> Mapping[str, object]:
    supported_contexts = ",".join(
        f"{role}:{channel}" for role, channel in prompt_reference.supported_contexts
    )
    return {
        "policy": _render_layer_template(
            layer_texts.get("l4_role_policy"),
            {"role": runtime_context.role},
        ),
        "prompt_id": prompt_reference.prompt_id,
        "prompt_purpose": prompt_reference.purpose,
        "role": runtime_context.role,
        "allowed_actions": ",".join(runtime_context.allowed_actions),
        "supported_contexts": supported_contexts,
        "route_policy": _route_policy(runtime_context),
    }


def _build_channel_policy_items(
    _prompt_reference: PromptReference,
    runtime_context: OcrRuntimeContextContract,
    *,
    layer_texts: Mapping[str, str],
) -> Mapping[str, object]:
    return {
        "policy": _render_layer_template(
            layer_texts.get("l5_channel_policy"),
            {"channel": runtime_context.channel.value},
        ),
        "channel": runtime_context.channel.value,
        "surface": _string_or_null(runtime_context.surface),
        "mode": _string_or_null(runtime_context.mode),
    }


def _build_module_policy_items(
    prompt_reference: PromptReference,
    runtime_context: OcrRuntimeContextContract,
    *,
    layer_texts: Mapping[str, str],
) -> Mapping[str, object]:
    return {
        "policy": _render_layer_template(
            layer_texts.get("l6_module_policy"),
            {"module_hint": prompt_reference.module_hint},
        ),
        "module_hint": prompt_reference.module_hint,
        "runtime_module_hint": runtime_context.module_hint,
        "manifest_purpose": prompt_reference.purpose,
    }


def _build_tool_policy_items(
    _prompt_reference: PromptReference,
    _runtime_context: OcrRuntimeContextContract,
    *,
    layer_texts: Mapping[str, str],
    tool_policy: PromptRuntimeToolPolicy | None,
) -> Mapping[str, object]:
    if tool_policy is None:
        raise ToolPolicyMismatch("missing prompt runtime tool policy")
    return {
        "policy": build_l7_tool_policy_layer(
            tool_policy,
            template=layer_texts.get("l7_tool_policy"),
        )
    }


def _build_runtime_context_items(
    _prompt_reference: PromptReference,
    runtime_context: OcrRuntimeContextContract,
    *,
    layer_texts: Mapping[str, str],
) -> Mapping[str, object]:
    _validate_runtime_context_injection(runtime_context)
    # 中文注释：L8 业务上下文字段先从结构化 runtime context 读取；
    # 缺失或没有结构化来源时显式 fallback 到 "unknown"，不允许从聊天文本
    # 或页面缓存推断。data_status_summary 是 L9 域内的状态摘要，但 L8
    # 模板里也展示一份只读视图，便于 prompt 看到“数据状态 + 任务状态”全景。
    values: dict[str, object] = {
        "company_id": runtime_context.company_id,
        "locale": runtime_context.locale,
        "module_hint": runtime_context.module_hint,
        "current_page": _string_or_null(runtime_context.surface or runtime_context.mode),
        "data_status_summary": _value_or_unknown(runtime_context.data_status_summary),
        "company_name": _value_or_unknown(runtime_context.company_name),
        "accounting_standard": _value_or_unknown(runtime_context.accounting_standard),
        "currency": _value_or_unknown(runtime_context.base_currency),
        "tax_jurisdiction": _value_or_unknown(runtime_context.tax_jurisdiction),
        "transaction_count": "unknown",
        "unclassified_count": "unknown",
        "available_artifacts_summary": "unknown",
    }
    excluded_placeholders: frozenset[str] = frozenset()
    if runtime_context.channel is Channel.DESKTOP:
        values["desktop_surface"] = _string_or_null(
            runtime_context.desktop_surface.value
            if runtime_context.desktop_surface is not None
            else None
        )
        excluded_placeholders = frozenset({"team_bot_mode"})
    if runtime_context.channel is Channel.TEAM_BOT:
        values["team_bot_mode"] = _string_or_null(
            runtime_context.team_bot_mode.value
            if runtime_context.team_bot_mode is not None
            else None
        )
        excluded_placeholders = frozenset({"desktop_surface"})
    return {
        "template": _render_layer_template(
            layer_texts.get("l8_runtime_context"),
            values,
            excluded_placeholders=excluded_placeholders,
        ),
        "actor_id": runtime_context.actor_id,
        "source_channel": runtime_context.source_channel.value,
        "company_name": values["company_name"],
        "accounting_standard": values["accounting_standard"],
        "base_currency": values["currency"],
        "tax_jurisdiction": values["tax_jurisdiction"],
        "data_status_summary": values["data_status_summary"],
        "surface": _string_or_null(runtime_context.surface),
        "mode": _string_or_null(runtime_context.mode),
    }


def _build_task_verification_items(
    _prompt_reference: PromptReference,
    runtime_context: OcrRuntimeContextContract,
    *,
    layer_texts: Mapping[str, str],
) -> Mapping[str, object]:
    required_action_type = _string_or_null(
        runtime_context.requires_user_action_type.value
        if runtime_context.requires_user_action_type is not None
        else None
    )
    # 中文注释：verifier_required / verification_summary / evidence_refs 必须从
    # 任务执行链路与 verifier evidence 摘要读取。缺失则 fallback 到 unknown / 空集合，
    # 不能由模型按聊天历史或页面文本反推。
    verifier_required_value = _bool_or_unknown(runtime_context.verifier_required)
    verification_summary_value = _value_or_unknown(runtime_context.verification_summary)
    evidence_refs_value = _evidence_refs_or_unknown(runtime_context.evidence_refs)
    data_status_summary_value = _value_or_unknown(runtime_context.data_status_summary)
    return {
        "template": _render_layer_template(
            layer_texts.get("l9_task_verifier"),
            {
                "task_state": runtime_context.task_state.value,
                "verification_status": runtime_context.verification_status.value,
                "risk_summary": "unknown",
                "required_action_type": required_action_type,
                "requires_user_action_type": required_action_type,
                "verification_summary": verification_summary_value,
                "verifier_required": verifier_required_value,
                "verifier_evidence_refs": evidence_refs_value,
            },
        ),
        "task_state": runtime_context.task_state.value,
        "verification_status": runtime_context.verification_status.value,
        "verifier_required": verifier_required_value,
        "verification_summary": verification_summary_value,
        "evidence_refs": evidence_refs_value,
        "data_status_summary": data_status_summary_value,
    }


def _render_layer_template(
    template: str | None,
    values: Mapping[str, object],
    *,
    excluded_placeholders: frozenset[str] = frozenset(),
) -> str:
    # 中文注释：markdown layer 模板只做确定性变量替换。未知变量回落
    # unknown，避免 prompt 中残留占位符或由模型补全业务事实。
    if not template:
        return ""

    rendered_lines: list[str] = []
    for line in template.splitlines():
        placeholders = frozenset(_TEMPLATE_PLACEHOLDER_PATTERN.findall(line))
        if placeholders & excluded_placeholders:
            continue
        rendered_lines.append(
            _TEMPLATE_PLACEHOLDER_PATTERN.sub(
                lambda match: _stringify_template_value(
                    values.get(match.group(1), "unknown")
                ),
                line,
            )
        )
    return "\n".join(rendered_lines).strip()


def _stringify_template_value(value: object) -> str:
    if value is None:
        return "null"
    return str(value)


def _build_memory_summary_items(
    _prompt_reference: PromptReference,
    _runtime_context: OcrRuntimeContextContract,
    *,
    memory_summary: str,
) -> Mapping[str, object]:
    return {
        "memory_source": "short_term_runtime.correction_memory_summary",
        "memory_type": "classification correction memory",
        "correction_memory_summary": memory_summary,
    }


def _validate_runtime_context_injection(
    runtime_context: OcrRuntimeContextContract,
) -> None:
    if runtime_context.channel is Channel.DESKTOP:
        if runtime_context.desktop_surface is None:
            raise InvalidOcrPromptContextError(
                "desktop prompt runtime requires desktop_surface injection"
            )
        if runtime_context.team_bot_mode is not None or runtime_context.mode is not None:
            raise InvalidOcrPromptContextError(
                "desktop prompt runtime must not include team_bot_mode injection"
            )
    if runtime_context.channel is Channel.TEAM_BOT:
        if runtime_context.team_bot_mode is None:
            raise InvalidOcrPromptContextError(
                "team_bot prompt runtime requires team_bot_mode injection"
            )
        if (
            runtime_context.desktop_surface is not None
            or runtime_context.surface is not None
        ):
            raise InvalidOcrPromptContextError(
                "team_bot prompt runtime must not include desktop_surface injection"
            )


def _route_policy(runtime_context: OcrRuntimeContextContract) -> str:
    if runtime_context.role == "owner" and runtime_context.channel is Channel.TEAM_BOT:
        return "owner_team_bot"
    if runtime_context.role == "owner" and runtime_context.channel is Channel.DESKTOP:
        return "owner_desktop"
    if runtime_context.role == "finance" and runtime_context.channel is Channel.DESKTOP:
        return "finance_desktop_only"
    if runtime_context.role == "employee" and runtime_context.channel is Channel.DESKTOP:
        # 员工网页端只代表报销发起入口，不等同于财务 OCR 复核页面。
        # 独立 route policy 让 prompt benchmark 能守住该入口不会继承 finance-only 语义。
        return "employee_desktop_approval_intake"
    if runtime_context.role == "employee" and runtime_context.channel is Channel.TEAM_BOT:
        return "employee_team_bot"
    return "manifest_supported_context"


def _string_or_null(value: str | None) -> str:
    return value if value is not None else "null"


def _value_or_unknown(value: str | None) -> str:
    # 中文注释：L8/L9 业务上下文字段缺失时显式回落 "unknown"，
    # 与 prompt 模板对"未注入字段保持 unknown 语义"的约束保持一致。
    if value is None:
        return "unknown"
    if isinstance(value, str) and not value.strip():
        return "unknown"
    return str(value)


def _bool_or_unknown(value: bool | None) -> str:
    # 中文注释：verifier_required 是布尔域字段，缺失时 fallback "unknown"，
    # 不允许把 None 强行渲染成 "false"，那会让 prompt 误以为已确认 verifier 不需要介入。
    if value is None:
        return "unknown"
    return "true" if value else "false"


def _evidence_refs_or_unknown(refs: list[str] | None) -> str:
    # 中文注释：evidence_refs 只渲染后端结构化 id/path/hash 引用；
    # 空集合渲染为 "[]" 让 prompt 能区分“没有证据”与“后端未提供该字段”。
    if refs is None:
        return "unknown"
    if len(refs) == 0:
        return "[]"
    return ",".join(refs)
