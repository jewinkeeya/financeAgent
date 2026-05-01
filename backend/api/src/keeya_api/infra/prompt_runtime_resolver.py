from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from keeya_api.infra.ocr_prompt_reference import (
    InvalidOcrPromptContextError,
    OcrPromptManifestNotFoundError,
    OcrPromptReferenceError,
    OcrPromptReferenceNotFoundError,
    PromptRuntime,
)
from keeya_api.infra.prompt_layers.l7_tool_policy import (
    ToolPolicyMismatch,
)
from keeya_api.infra.prompt_layers.runtime_layer_builder import build_prompt_runtime_builder
from keeya_api.infra.prompt_layers.runtime_manifest import supported_contexts
from keeya_api.infra.prompt_layers.runtime_routing import (
    PromptRuntimeResolutionError,
    PromptRuntimeSelectionBasis,
    normalize_channel,
    normalize_optional,
    select_prompt_id,
)
from keeya_api.infra.prompt_runtime_registry import (
    DEFAULT_PROMPT_RUNTIME_REGISTRY,
    PromptRuntimeLayerRefError,
    PromptRuntimeManifestRegistration,
    PromptRuntimeRegistry,
    PromptRuntimeToolPolicy,
)
from keeya_contracts.shared import OcrRuntimeContextContract


@dataclass(frozen=True, slots=True)
class PromptRuntimeResolution:
    prompt_runtime: PromptRuntime | None = None
    error: PromptRuntimeResolutionError | None = None
    tool_policy: PromptRuntimeToolPolicy | None = None
    selection_basis: PromptRuntimeSelectionBasis | None = None

    @property
    def ok(self) -> bool:
        return self.error is None

    @property
    def layers(self) -> dict[str, str]:
        if self.prompt_runtime is None:
            return {}
        return self.prompt_runtime.layers

    @property
    def sections(self) -> dict[str, str]:
        if self.prompt_runtime is None:
            return {}
        return self.prompt_runtime.sections

    @property
    def assembled_prompt(self) -> str:
        if self.prompt_runtime is None:
            return ""
        return self.prompt_runtime.assembled_prompt


def resolve_prompt_runtime(
    module_hint: str,
    role: str,
    channel: str,
    runtime_context: OcrRuntimeContextContract,
    *,
    prompt_id: str | None = None,
    intent: str | None = None,
    tool_request: str | None = None,
    registry: PromptRuntimeRegistry = DEFAULT_PROMPT_RUNTIME_REGISTRY,
    memory_payload: Mapping[str, object] | None = None,
) -> PromptRuntimeResolution:
    # 统一分发入口只负责把 role/channel/module_hint 映射到现有
    # manifest，并组装 Prompt Runtime。它不执行 Tool、不访问数据库，也不证明
    # 权限、租户隔离或业务结果可信。
    normalized_channel = normalize_channel(channel)
    if normalized_channel is None:
        return _error_resolution(
            code="invalid_channel",
            message=f"prompt runtime channel is invalid: {channel}",
            module_hint=module_hint,
            role=role,
            channel=channel,
            prompt_id=prompt_id,
            supported_modules=registry.module_hints,
        )

    if normalize_optional(intent) == "forecast":
        return _error_resolution(
            code="forecast_gateway_required",
            message=(
                "forecast requests are not included in the public distribution; "
                "they must not route to analysis.nl_query"
            ),
            module_hint=module_hint,
            role=role,
            channel=normalized_channel,
            prompt_id=None,
            supported_modules=registry.module_hints,
        )

    context_mismatch_error = _runtime_context_mismatch_error(
        module_hint=module_hint,
        role=role,
        channel=normalized_channel,
        runtime_context=runtime_context,
        prompt_id=prompt_id,
    )
    if context_mismatch_error is not None:
        return PromptRuntimeResolution(error=context_mismatch_error)

    registration = registry.resolve_or_none(module_hint)
    if registration is None:
        return _error_resolution(
            code="unknown_module",
            message=f"prompt runtime module is not registered: {module_hint}",
            module_hint=module_hint,
            role=role,
            channel=normalized_channel,
            prompt_id=prompt_id,
            supported_modules=registry.module_hints,
        )

    try:
        layer_texts = registration.load_layer_texts()
    except PromptRuntimeLayerRefError as exc:
        return _error_resolution(
            code="layer_ref_mismatch",
            message=f"prompt runtime layer_refs are invalid: {exc}",
            module_hint=module_hint,
            role=role,
            channel=normalized_channel,
            prompt_id=prompt_id,
            supported_modules=registry.module_hints,
        )

    selected_prompt_id = select_prompt_id(
        registration=registration,
        role=role,
        channel=normalized_channel,
        prompt_id=prompt_id,
        intent=intent,
        tool_request=tool_request,
    )
    if isinstance(selected_prompt_id, PromptRuntimeResolutionError):
        return PromptRuntimeResolution(error=selected_prompt_id)
    selected_tool_policy, selection_basis = selected_prompt_id

    builder = build_prompt_runtime_builder(
        registration.manifest_path,
        layer_texts=layer_texts,
        tool_policy=selected_tool_policy,
        memory_payload=memory_payload,
        memory_summary_max_chars=registration.memory_summary_max_chars,
        layer_order=tuple(layer_ref.layer_name for layer_ref in registration.layer_refs),
    )
    try:
        prompt_runtime = builder.resolve_prompt_runtime(
            selected_tool_policy.prompt_id,
            runtime_context=runtime_context,
        )
    except InvalidOcrPromptContextError:
        return _unsupported_context_resolution(
            registration=registration,
            module_hint=module_hint,
            role=role,
            channel=normalized_channel,
            prompt_id=selected_tool_policy.prompt_id,
        )
    except OcrPromptManifestNotFoundError as exc:
        return _error_resolution(
            code="manifest_not_found",
            message=str(exc),
            module_hint=module_hint,
            role=role,
            channel=normalized_channel,
            prompt_id=selected_tool_policy.prompt_id,
            supported_modules=registry.module_hints,
        )
    except OcrPromptReferenceNotFoundError as exc:
        return _error_resolution(
            code="prompt_not_found",
            message=str(exc),
            module_hint=module_hint,
            role=role,
            channel=normalized_channel,
            prompt_id=selected_tool_policy.prompt_id,
            supported_contexts=supported_contexts(registration.manifest_path),
            supported_modules=registry.module_hints,
        )
    except OcrPromptReferenceError as exc:
        return _error_resolution(
            code="manifest_error",
            message=str(exc),
            module_hint=module_hint,
            role=role,
            channel=normalized_channel,
            prompt_id=selected_tool_policy.prompt_id,
            supported_modules=registry.module_hints,
        )
    except ToolPolicyMismatch as exc:
        return _error_resolution(
            code="tool_policy_mismatch",
            message=f"default-deny: {exc}",
            module_hint=module_hint,
            role=role,
            channel=normalized_channel,
            prompt_id=selected_tool_policy.prompt_id,
            supported_modules=registry.module_hints,
        )
    return PromptRuntimeResolution(
        prompt_runtime=prompt_runtime,
        tool_policy=selected_tool_policy,
        selection_basis=selection_basis,
    )


def _runtime_context_mismatch_error(
    *,
    module_hint: str,
    role: str,
    channel: str,
    runtime_context: OcrRuntimeContextContract,
    prompt_id: str | None,
) -> PromptRuntimeResolutionError | None:
    if runtime_context.role == role and runtime_context.channel.value == channel:
        return None
    return PromptRuntimeResolutionError(
        code="runtime_context_mismatch",
        message=(
            "prompt runtime role/channel arguments must match runtime_context: "
            f"{role} + {channel} != "
            f"{runtime_context.role} + {runtime_context.channel.value}"
        ),
        module_hint=module_hint,
        role=role,
        channel=channel,
        prompt_id=prompt_id,
    )


def _unsupported_context_resolution(
    *,
    registration: PromptRuntimeManifestRegistration,
    module_hint: str,
    role: str,
    channel: str,
    prompt_id: str | None,
) -> PromptRuntimeResolution:
    return _error_resolution(
        code="unsupported_context",
        message=(
            "prompt runtime does not support role/channel context: "
            f"{role} + {channel}"
        ),
        module_hint=module_hint,
        role=role,
        channel=channel,
        prompt_id=prompt_id,
        supported_contexts=supported_contexts(registration.manifest_path),
    )


def _error_resolution(
    *,
    code: str,
    message: str,
    module_hint: str,
    role: str,
    channel: str,
    prompt_id: str | None = None,
    supported_contexts: tuple[str, ...] = (),
    supported_modules: tuple[str, ...] = (),
) -> PromptRuntimeResolution:
    return PromptRuntimeResolution(
        error=PromptRuntimeResolutionError(
            code=code,
            message=message,
            module_hint=module_hint,
            role=role,
            channel=channel,
            prompt_id=prompt_id,
            supported_contexts=supported_contexts,
            supported_modules=supported_modules,
        )
    )
