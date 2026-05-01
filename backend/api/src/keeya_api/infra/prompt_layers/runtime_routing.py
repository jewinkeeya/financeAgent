from __future__ import annotations

from dataclasses import dataclass

from keeya_api.infra.prompt_layers.runtime_manifest import (
    load_prompt_manifest,
    supported_contexts_for_manifest,
)
from keeya_api.infra.prompt_runtime_registry import (
    PromptRuntimeManifestRegistration,
    PromptRuntimeToolPolicy,
)
from keeya_domain import Channel

_ALLOWED_SELECTOR_INTENTS: frozenset[str] = frozenset(
    {
        "upload",
        "report",
        "analysis",
        "classification",
        "reconciliation",
        "forecast",
        "approval",
    }
)
_INTENT_BY_TOOL_REQUEST: dict[str, str] = {
    "parse_invoice_document": "upload",
    "parse_bank_statement": "upload",
    "confirm_parsed_fields": "upload",
    "match_invoice": "reconciliation",
    "classify_transactions": "classification",
    "update_classification": "classification",
    "generate_report": "report",
    "nl_query": "analysis",
    "approve_request": "approval",
    "reject_request": "approval",
    "return_for_supplement": "approval",
}
_MODULE_HINTS_BY_INTENT: dict[str, frozenset[str]] = {
    "report": frozenset({"reports", "reporting"}),
    "analysis": frozenset({"analysis"}),
    "classification": frozenset({"reconciliation"}),
    "reconciliation": frozenset({"reconciliation"}),
    "approval": frozenset({"approvals", "approval"}),
}


@dataclass(frozen=True, slots=True)
class PromptRuntimeResolutionError:
    code: str
    message: str
    module_hint: str
    role: str
    channel: str
    prompt_id: str | None = None
    supported_contexts: tuple[str, ...] = ()
    supported_modules: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PromptRuntimeSelectionBasis:
    intent: str | None
    tool_request: str | None
    module_hint: str
    reason_code: str


def normalize_channel(channel: str) -> str | None:
    try:
        return Channel(channel).value
    except ValueError:
        return None


def normalize_optional(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip().lower()
    return normalized or None


def select_prompt_id(
    *,
    registration: PromptRuntimeManifestRegistration,
    role: str,
    channel: str,
    prompt_id: str | None,
    intent: str | None,
    tool_request: str | None,
) -> tuple[PromptRuntimeToolPolicy, PromptRuntimeSelectionBasis] | PromptRuntimeResolutionError:
    # 中文注释：module routing 只处理 selector 到 prompt/tool policy 的映射，
    # resolver 负责调用顺序与错误承载，避免路由细节继续膨胀在 resolver。
    normalized_intent = normalize_optional(intent)
    normalized_tool_request = normalize_optional(tool_request)
    if prompt_id is not None:
        try:
            tool_policy = registration.tool_policy_for(prompt_id)
        except ValueError as exc:
            return PromptRuntimeResolutionError(
                code="tool_policy_mismatch",
                message=f"default-deny: {exc}",
                module_hint=registration.module_hint,
                role=role,
                channel=channel,
                prompt_id=prompt_id,
            )
        selector_error = _validate_explicit_prompt_selector(
            registration=registration,
            tool_policy=tool_policy,
            intent=normalized_intent,
            tool_request=normalized_tool_request,
            role=role,
            channel=channel,
        )
        if selector_error is not None:
            return selector_error
        return (
            tool_policy,
            PromptRuntimeSelectionBasis(
                intent=normalized_intent,
                tool_request=normalized_tool_request,
                module_hint=registration.module_hint,
                reason_code="prompt_id_explicit",
            ),
        )

    if normalized_intent is None:
        return PromptRuntimeResolutionError(
            code="prompt_selector_required",
            message=(
                "prompt runtime selector is required when prompt_id is omitted; "
                "provide explicit intent and tool_request"
            ),
            module_hint=registration.module_hint,
            role=role,
            channel=channel,
        )
    if normalized_intent == "forecast":
        return PromptRuntimeResolutionError(
            code="forecast_gateway_required",
            message=(
                "forecast requests are not included in the public distribution; "
                "they must not route to analysis.nl_query"
            ),
            module_hint=registration.module_hint,
            role=role,
            channel=channel,
        )
    if normalized_intent not in _ALLOWED_SELECTOR_INTENTS:
        return PromptRuntimeResolutionError(
            code="prompt_selector_unknown_intent",
            message=f"prompt runtime selector intent is unsupported: {normalized_intent}",
            module_hint=registration.module_hint,
            role=role,
            channel=channel,
        )
    if normalized_tool_request is None:
        return PromptRuntimeResolutionError(
            code="prompt_selector_tool_required",
            message=(
                "prompt runtime selector requires tool_request for non-forecast "
                f"intent: {normalized_intent}"
            ),
            module_hint=registration.module_hint,
            role=role,
            channel=channel,
        )
    if not _selector_matches_module(
        registration=registration,
        intent=normalized_intent,
    ):
        return PromptRuntimeResolutionError(
            code="prompt_selector_tool_mismatch",
            message=(
                "prompt runtime selector intent/tool_request does not match module: "
                f"{normalized_intent} + {normalized_tool_request}"
            ),
            module_hint=registration.module_hint,
            role=role,
            channel=channel,
        )

    selected_policy = registration.tool_policy_for_tool_request(normalized_tool_request)
    if selected_policy is None:
        return PromptRuntimeResolutionError(
            code="tool_policy_denied",
            message=(
                "default-deny: tool_request is not allowed by registered L7 policy: "
                f"{normalized_tool_request}"
            ),
            module_hint=registration.module_hint,
            role=role,
            channel=channel,
        )
    tool_policy = selected_policy
    expected_intent = _INTENT_BY_TOOL_REQUEST.get(normalized_tool_request)
    if expected_intent != normalized_intent:
        return PromptRuntimeResolutionError(
            code="prompt_selector_tool_mismatch",
            message=(
                "prompt runtime selector intent/tool_request does not match: "
                f"{normalized_intent} + {normalized_tool_request}"
            ),
            module_hint=registration.module_hint,
            role=role,
            channel=channel,
            prompt_id=tool_policy.prompt_id,
        )

    try:
        manifest = load_prompt_manifest(registration.manifest_path)
    except Exception as exc:  # noqa: BLE001 - structured resolver errors must be returned
        return PromptRuntimeResolutionError(
            code="manifest_error",
            message=f"invalid prompt runtime manifest: {exc}",
            module_hint=registration.module_hint,
            role=role,
            channel=channel,
            supported_modules=(),
        )

    for prompt in manifest.prompts:
        if prompt.prompt_id != tool_policy.prompt_id:
            continue
        supported = {
            (context.role, context.channel.value)
            for context in prompt.supported_contexts
        }
        if (role, channel) in supported:
            return (
                tool_policy,
                PromptRuntimeSelectionBasis(
                    intent=normalized_intent,
                    tool_request=normalized_tool_request,
                    module_hint=registration.module_hint,
                    reason_code="selector_matched",
                ),
            )
    return PromptRuntimeResolutionError(
        code="unsupported_context",
        message=(
            "prompt runtime does not support role/channel context: "
            f"{role} + {channel}"
        ),
        module_hint=registration.module_hint,
        role=role,
        channel=channel,
        prompt_id=tool_policy.prompt_id,
        supported_contexts=supported_contexts_for_manifest(manifest),
    )


def _validate_explicit_prompt_selector(
    *,
    registration: PromptRuntimeManifestRegistration,
    tool_policy: PromptRuntimeToolPolicy,
    intent: str | None,
    tool_request: str | None,
    role: str,
    channel: str,
) -> PromptRuntimeResolutionError | None:
    # 中文注释：显式 prompt_id 只缩小候选 prompt；仍需 selector 与
    # L7 allowlist 对齐，防止调用方通过 prompt_id 绕过 tool policy。
    if intent is not None and not _selector_matches_module(
        registration=registration,
        intent=intent,
    ):
        return PromptRuntimeResolutionError(
            code="prompt_selector_tool_mismatch",
            message=(
                "prompt runtime selector intent does not match explicit prompt module: "
                f"{intent}"
            ),
            module_hint=registration.module_hint,
            role=role,
            channel=channel,
            prompt_id=tool_policy.prompt_id,
        )
    if tool_request is None:
        return None
    if tool_request not in tool_policy.allowed_functions:
        return PromptRuntimeResolutionError(
            code="prompt_selector_tool_mismatch",
            message=(
                "default-deny: explicit prompt_id does not allow tool_request: "
                f"{tool_request}"
            ),
            module_hint=registration.module_hint,
            role=role,
            channel=channel,
            prompt_id=tool_policy.prompt_id,
        )
    expected_intent = _INTENT_BY_TOOL_REQUEST.get(tool_request)
    if intent is not None and expected_intent != intent:
        return PromptRuntimeResolutionError(
            code="prompt_selector_tool_mismatch",
            message=(
                "prompt runtime selector intent/tool_request does not match explicit "
                f"prompt: {intent} + {tool_request}"
            ),
            module_hint=registration.module_hint,
            role=role,
            channel=channel,
            prompt_id=tool_policy.prompt_id,
        )
    return None


def _selector_matches_module(
    *,
    registration: PromptRuntimeManifestRegistration,
    intent: str,
) -> bool:
    accepted_module_hints = _MODULE_HINTS_BY_INTENT.get(intent)
    if accepted_module_hints is None:
        return False
    return any(registration.matches(module_hint) for module_hint in accepted_module_hints)
