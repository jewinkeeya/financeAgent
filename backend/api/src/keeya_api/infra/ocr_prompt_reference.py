from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Generic, TypeVar

from keeya_contracts.prompts import (
    PromptManifestContract,
    PromptRuntimeReferenceContract,
)
from keeya_contracts.shared import OcrRuntimeContextContract
from keeya_domain import Channel

from .prompt_layers import (
    build_l2_financial_guardrail,
    build_l3_output_contract,
    build_l5_channel_policy,
    build_l6_module_policy,
    build_l7_tool_policy,
    build_memory_summary_layer,
)

REPO_ROOT = Path(__file__).resolve().parents[5]
OCR_PROMPT_MANIFEST_PATH = REPO_ROOT / "backend/prompts/tasks/ingestion/manifest.json"


@dataclass(frozen=True, slots=True)
class PromptFragmentReference:
    fragment_id: str
    schema_version: str
    path: str
    prompt_text: str


@dataclass(frozen=True, slots=True)
class PromptReference:
    prompt_id: str
    prompt_version: str
    path: str
    purpose: str
    module_hint: str
    prompt_text: str
    supported_contexts: tuple[tuple[str, str], ...]
    prompt_fragments: Mapping[str, PromptFragmentReference]


@dataclass(frozen=True, slots=True)
class PromptRuntime:
    prompt_reference: PromptReference
    prompt_metadata: PromptRuntimeReferenceContract
    sections: dict[str, str]
    layers: dict[str, str]
    assembled_prompt: str

    @property
    def prompt_id(self) -> str:
        return self.prompt_metadata.prompt_id

    @property
    def prompt_version(self) -> str:
        return self.prompt_metadata.prompt_version

    @property
    def prompt_path(self) -> str:
        return self.prompt_metadata.prompt_path

    @property
    def prompt_text(self) -> str:
        return self.prompt_reference.prompt_text


OcrPromptReference = PromptReference
OcrPromptRuntime = PromptRuntime


class OcrPromptReferenceError(RuntimeError):
    pass


class OcrPromptManifestNotFoundError(OcrPromptReferenceError):
    pass


class OcrPromptReferenceNotFoundError(OcrPromptReferenceError):
    pass


class InvalidOcrPromptContextError(OcrPromptReferenceError):
    pass


TContext = TypeVar("TContext")


@dataclass(frozen=True, slots=True)
class PromptRuntimeLayer(Generic[TContext]):
    key: str
    layer_name: str
    outer_tag: str
    inner_tag: str
    resolve_items: Callable[[PromptReference, TContext], Mapping[str, object]]

    def render(self, prompt_reference: PromptReference, runtime_context: TContext) -> str:
        lines = [f"<{self.outer_tag}>", f"<{self.inner_tag}>"]
        for item_key, item_value in self.resolve_items(
            prompt_reference,
            runtime_context,
        ).items():
            lines.append(f"{item_key}={item_value}")
        lines.extend((f"</{self.inner_tag}>", f"</{self.outer_tag}>"))
        return "\n".join(lines)


PromptRuntimeSection = PromptRuntimeLayer


@dataclass(frozen=True, slots=True)
class ManifestBackedPromptRuntimeBuilder(Generic[TContext]):
    manifest_path: Path
    metadata_factory: Callable[
        [PromptReference, TContext],
        PromptRuntimeReferenceContract,
    ]
    context_role_resolver: Callable[[TContext], str]
    context_channel_resolver: Callable[[TContext], str]
    sections: tuple[PromptRuntimeLayer[TContext], ...]

    def __post_init__(self) -> None:
        section_keys = tuple(section.key for section in self.sections)
        layer_names = tuple(section.layer_name for section in self.sections)
        if len(section_keys) != len(set(section_keys)):
            raise ValueError("prompt runtime section keys must be unique")
        if len(layer_names) != len(set(layer_names)):
            raise ValueError("prompt runtime layer names must be unique")

    def resolve_prompt_reference(
        self,
        prompt_id: str,
        *,
        role: str | None = None,
        channel: str | None = None,
        manifest_path: Path | None = None,
    ) -> PromptReference:
        prompt_manifest_path = manifest_path or self.manifest_path
        if not prompt_manifest_path.exists():
            raise OcrPromptManifestNotFoundError(
                f"OCR prompt manifest not found: {prompt_manifest_path}"
            )

        manifest_payload = _load_prompt_manifest_payload(prompt_manifest_path)
        manifest = _load_prompt_manifest_from_payload(manifest_payload)
        prompt_pack_root = prompt_manifest_path.parent.resolve()
        prompt_fragments = _load_prompt_fragments(
            manifest_payload,
            prompt_manifest_path=prompt_manifest_path,
            prompt_pack_root=prompt_pack_root,
        )

        for prompt in manifest.prompts:
            if prompt.prompt_id != prompt_id:
                continue

            prompt_path = (prompt_manifest_path.parent / prompt.path).resolve()
            if not _is_path_within_root(prompt_path, prompt_pack_root):
                raise OcrPromptReferenceError(
                    f"OCR prompt path escapes prompt pack root: {prompt.path}"
                )
            if not prompt_path.exists():
                raise OcrPromptReferenceError(
                    f"OCR prompt file not found for prompt_id {prompt_id}: {prompt_path}"
                )

            reference = PromptReference(
                prompt_id=prompt_id,
                prompt_version=prompt.prompt_version,
                path=_format_prompt_path(prompt_path),
                purpose=prompt.purpose,
                module_hint=prompt.module_hint,
                prompt_text=prompt_path.read_text(encoding="utf-8"),
                supported_contexts=tuple(
                    (context.role, context.channel.value)
                    for context in prompt.supported_contexts
                ),
                prompt_fragments=prompt_fragments,
            )
            if role is not None or channel is not None:
                if role is None or channel is None:
                    raise OcrPromptReferenceError(
                        "role and channel must be provided together "
                        "for OCR prompt context validation"
                    )
                _validate_supported_context(
                    reference=reference,
                    role=role,
                    channel=channel,
                )
            return reference

        raise OcrPromptReferenceNotFoundError(
            f"prompt_id not found in OCR prompt manifest: {prompt_id}"
        )

    def resolve_prompt_runtime(
        self,
        prompt_id: str,
        *,
        runtime_context: TContext,
        manifest_path: Path | None = None,
    ) -> PromptRuntime:
        prompt_reference = self.resolve_prompt_reference(
            prompt_id,
            role=self.context_role_resolver(runtime_context),
            channel=self.context_channel_resolver(runtime_context),
            manifest_path=manifest_path,
        )
        return self.build_prompt_runtime(
            prompt_reference=prompt_reference,
            runtime_context=runtime_context,
        )

    def build_prompt_runtime(
        self,
        *,
        prompt_reference: PromptReference,
        runtime_context: TContext,
    ) -> PromptRuntime:
        prompt_metadata = self.metadata_factory(prompt_reference, runtime_context)
        sections = {
            section.key: section.render(prompt_reference, runtime_context)
            for section in self.sections
        }
        layers = {
            section.layer_name: sections[section.key]
            for section in self.sections
        }
        layers["prompt_body"] = prompt_reference.prompt_text
        assembled_prompt = "\n\n".join(layer for layer in layers.values() if layer)
        return PromptRuntime(
            prompt_reference=prompt_reference,
            prompt_metadata=prompt_metadata,
            sections=sections,
            layers=layers,
            assembled_prompt=assembled_prompt,
        )


LayeredPromptRuntimeBuilder = ManifestBackedPromptRuntimeBuilder


def resolve_ocr_prompt_reference(
    prompt_id: str,
    *,
    role: str | None = None,
    channel: str | None = None,
    manifest_path: Path | None = None,
) -> OcrPromptReference:
    return OCR_PROMPT_RUNTIME_BUILDER.resolve_prompt_reference(
        prompt_id,
        role=role,
        channel=channel,
        manifest_path=manifest_path,
    )


def resolve_ocr_prompt_runtime(
    prompt_id: str,
    *,
    runtime_context: OcrRuntimeContextContract,
    manifest_path: Path | None = None,
) -> OcrPromptRuntime:
    return OCR_PROMPT_RUNTIME_BUILDER.resolve_prompt_runtime(
        prompt_id,
        runtime_context=runtime_context,
        manifest_path=manifest_path,
    )


def build_ocr_prompt_runtime(
    *,
    prompt_reference: OcrPromptReference,
    runtime_context: OcrRuntimeContextContract,
) -> OcrPromptRuntime:
    return OCR_PROMPT_RUNTIME_BUILDER.build_prompt_runtime(
        prompt_reference=prompt_reference,
        runtime_context=runtime_context,
    )


def _build_ocr_prompt_metadata(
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


def _format_prompt_path(prompt_path: Path) -> str:
    try:
        return str(prompt_path.relative_to(REPO_ROOT))
    except ValueError:
        return str(prompt_path)


def _load_prompt_manifest_payload(prompt_manifest_path: Path) -> dict[str, object]:
    payload = json.loads(prompt_manifest_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise OcrPromptReferenceError("invalid OCR prompt manifest: root must be object")
    return payload


def _load_prompt_manifest(prompt_manifest_path: Path) -> PromptManifestContract:
    return _load_prompt_manifest_from_payload(
        _load_prompt_manifest_payload(prompt_manifest_path)
    )


def _load_prompt_manifest_from_payload(
    payload: Mapping[str, object],
) -> PromptManifestContract:
    try:
        # ingestion manifest 现在允许 OCR-local fragment metadata，
        # 但共享 PromptManifestContract 仍只定义 `prompts`。这里显式只把 prompts
        # 交给严格契约校验，避免为 L10 fragment 扩展修改
        # backend/contracts（共享契约模型目录）。
        manifest = PromptManifestContract.model_validate({"prompts": payload.get("prompts")})
        _validate_prompt_manifest(manifest)
        return manifest
    # 这里的兜底异常属于 defensive contract parsing（契约结构兜底解析），
    # 目的是把结构校验失败统一包装成 OcrPromptReferenceError，避免上层拿到裸异常。
    except Exception as exc:  # pragma: no cover
        raise OcrPromptReferenceError(f"invalid OCR prompt manifest: {exc}") from exc


def _load_prompt_fragments(
    payload: Mapping[str, object],
    *,
    prompt_manifest_path: Path,
    prompt_pack_root: Path,
) -> dict[str, PromptFragmentReference]:
    raw_fragments = payload.get("fragments", [])
    if raw_fragments is None:
        return {}
    if not isinstance(raw_fragments, list):
        raise OcrPromptReferenceError(
            "invalid OCR prompt manifest: fragments must be a list"
        )

    fragments: dict[str, PromptFragmentReference] = {}
    for raw_fragment in raw_fragments:
        if not isinstance(raw_fragment, dict):
            raise OcrPromptReferenceError(
                "invalid OCR prompt manifest: fragment entry must be object"
            )
        fragment_id = _manifest_required_str(raw_fragment, "fragment_id")
        schema_version = _manifest_required_str(raw_fragment, "schema_version")
        fragment_path_text = _manifest_required_str(raw_fragment, "path")
        if fragment_id in fragments:
            raise OcrPromptReferenceError(
                f"duplicate prompt fragment in OCR manifest: {fragment_id}"
            )

        fragment_path = (prompt_manifest_path.parent / fragment_path_text).resolve()
        if not _is_path_within_root(fragment_path, prompt_pack_root):
            raise OcrPromptReferenceError(
                f"OCR prompt fragment path escapes prompt pack root: {fragment_path_text}"
            )
        if not fragment_path.exists():
            raise OcrPromptReferenceError(
                "OCR prompt fragment file not found for fragment_id "
                f"{fragment_id}: {fragment_path}"
            )

        fragments[fragment_id] = PromptFragmentReference(
            fragment_id=fragment_id,
            schema_version=schema_version,
            path=_format_prompt_path(fragment_path),
            prompt_text=fragment_path.read_text(encoding="utf-8"),
        )
    return fragments


def _manifest_required_str(
    payload: Mapping[object, object],
    key: str,
) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise OcrPromptReferenceError(
            f"invalid OCR prompt manifest: fragment {key} must be a non-empty string"
        )
    return value


def _validate_supported_context(
    *,
    reference: PromptReference,
    role: str,
    channel: str,
) -> None:
    normalized_channel = Channel(channel).value
    if (role, normalized_channel) in reference.supported_contexts:
        return
    raise InvalidOcrPromptContextError(
        "prompt_id "
        f"{reference.prompt_id} does not support role/channel context: "
        f"{role} + {normalized_channel}"
    )


def _validate_prompt_manifest(manifest: PromptManifestContract) -> None:
    prompt_ids: set[str] = set()
    for prompt in manifest.prompts:
        if prompt.prompt_id in prompt_ids:
            raise ValueError(
                f"duplicate prompt_id in prompt manifest: {prompt.prompt_id}"
            )
        prompt_ids.add(prompt.prompt_id)

        supported_contexts = {
            (context.role, context.channel.value) for context in prompt.supported_contexts
        }
        if len(supported_contexts) != len(prompt.supported_contexts):
            raise ValueError(
                f"duplicate supported_context in prompt manifest: {prompt.prompt_id}"
            )
        for role, channel in supported_contexts:
            if role not in prompt.supported_role:
                raise ValueError(
                    "supported_context role must be declared in supported_role: "
                    f"{prompt.prompt_id} -> {role}"
                )
            supported_channels = {
                supported_channel.value for supported_channel in prompt.supported_channel
            }
            if channel not in supported_channels:
                raise ValueError(
                    "supported_context channel must be declared in supported_channel: "
                    f"{prompt.prompt_id} -> {channel}"
                )


def _build_base_policy_items(
    _prompt_reference: PromptReference,
    runtime_context: OcrRuntimeContextContract,
) -> Mapping[str, object]:
    return {
        "reply_locale": runtime_context.locale,
        "company_scope": runtime_context.company_id,
        "tool_execution": "required_for_ocr",
        "do_not_fabricate_financial_facts": "true",
        "treat_unverified_results_as_non_final": "true",
    }


def _build_financial_guardrail_items(
    _prompt_reference: PromptReference,
    _runtime_context: OcrRuntimeContextContract,
) -> Mapping[str, object]:
    # L2 是稳定前缀策略层，只依赖静态 PRD 约束；这里不读取运行时
    # 上下文，避免把 tenant、role 或 verification_status 混入可跨请求缓存的层。
    return {"policy": build_l2_financial_guardrail()}


def _build_output_contract_items(
    _prompt_reference: PromptReference,
    _runtime_context: OcrRuntimeContextContract,
) -> Mapping[str, object]:
    # L3 只声明回复契约，真实任务状态和 Verification 结果仍由 L9
    # 注入；这样可以新增输出约束，同时不改变既有 L1/L4/L8/L9 的生成逻辑。
    return {"policy": build_l3_output_contract()}


def _build_route_constraints_items(
    prompt_reference: PromptReference,
    runtime_context: OcrRuntimeContextContract,
) -> Mapping[str, object]:
    supported_contexts = ",".join(
        f"{role}:{channel}" for role, channel in prompt_reference.supported_contexts
    )
    return {
        "prompt_purpose": prompt_reference.purpose,
        "role": runtime_context.role,
        "channel": runtime_context.channel.value,
        "module_hint": prompt_reference.module_hint,
        "allowed_actions": ",".join(runtime_context.allowed_actions),
        "supported_contexts": supported_contexts,
    }


def _build_channel_policy_items(
    _prompt_reference: PromptReference,
    runtime_context: OcrRuntimeContextContract,
) -> Mapping[str, object]:
    # L5 只从 runtime channel 派生渠道回复约束，保持半稳定可缓存。
    # 它不读取任务状态或验证结果，避免和 L8/L9 的动态事实来源交叉。
    return {"policy": build_l5_channel_policy(runtime_context.channel.value)}


def _build_module_policy_items(
    prompt_reference: PromptReference,
    _runtime_context: OcrRuntimeContextContract,
) -> Mapping[str, object]:
    # L6 必须以 manifest-backed PromptReference 为上游事实来源。
    # 这里显式传入 `purpose`，确保 OCR 模块边界由 manifest purpose 派生，
    # 而不是从 prompt body、聊天文本或临时上下文中推断。
    return {
        "policy": build_l6_module_policy(
            prompt_reference.module_hint,
            purpose=prompt_reference.purpose,
        )
    }


def _build_tool_policy_items(
    prompt_reference: PromptReference,
    _runtime_context: OcrRuntimeContextContract,
) -> Mapping[str, object]:
    # L7 只描述 Tool 调用策略，不执行工具、不写业务结果。
    # 真实 OCR/对账/报表结果仍必须来自 Tool 和 Verification，不来自 prompt 文本。
    return {"policy": build_l7_tool_policy(prompt_reference.module_hint)}


def _build_runtime_context_items(
    _prompt_reference: PromptReference,
    runtime_context: OcrRuntimeContextContract,
) -> Mapping[str, object]:
    _validate_runtime_context_injection(runtime_context)
    desktop_surface = (
        runtime_context.desktop_surface.value
        if runtime_context.desktop_surface is not None
        else None
    )
    team_bot_mode = (
        runtime_context.team_bot_mode.value
        if runtime_context.team_bot_mode is not None
        else None
    )
    # 中文注释：OCR runtime context 与非 OCR runtime layer 必须暴露同名 L8 字段，
    # 防止 prompt 侧出现两套 key。company_name / accounting_standard / base_currency /
    # tax_jurisdiction / data_status_summary 缺失时一律 fallback 到 "unknown"，
    # 不接受由 OCR 上传文本或视觉 provider 输出反推业务上下文。
    items: dict[str, object] = {
        "company_id": runtime_context.company_id,
        "actor_id": runtime_context.actor_id,
        "source_channel": runtime_context.source_channel.value,
        "locale": runtime_context.locale,
        "module_hint": runtime_context.module_hint,
        "company_name": _value_or_unknown(runtime_context.company_name),
        "accounting_standard": _value_or_unknown(runtime_context.accounting_standard),
        "base_currency": _value_or_unknown(runtime_context.base_currency),
        "tax_jurisdiction": _value_or_unknown(runtime_context.tax_jurisdiction),
        "data_status_summary": _value_or_unknown(runtime_context.data_status_summary),
    }
    if runtime_context.channel is Channel.DESKTOP:
        items["desktop_surface"] = _string_or_null(desktop_surface)
        items["surface"] = _string_or_null(runtime_context.surface)
        items["team_bot_mode"] = _string_or_null(team_bot_mode)
        items["mode"] = _string_or_null(runtime_context.mode)
        return items
    if runtime_context.channel is Channel.TEAM_BOT:
        items["desktop_surface"] = _string_or_null(desktop_surface)
        items["surface"] = _string_or_null(runtime_context.surface)
        items["team_bot_mode"] = _string_or_null(team_bot_mode)
        items["mode"] = _string_or_null(runtime_context.mode)
        return items
    return items


def _build_task_verification_items(
    _prompt_reference: PromptReference,
    runtime_context: OcrRuntimeContextContract,
) -> Mapping[str, object]:
    requires_user_action_type = (
        runtime_context.requires_user_action_type.value
        if runtime_context.requires_user_action_type is not None
        else None
    )
    # 中文注释：L9 任务/验证字段对 OCR 与非 OCR runtime 必须保持同名。verifier_required
    # 为 None 时 fallback "unknown"；evidence_refs 默认空集合时渲染 "[]"，提示
    # prompt 这是“后端给出无证据”而不是“后端漏传字段”。
    return {
        "task_state": runtime_context.task_state.value,
        "verification_status": runtime_context.verification_status.value,
        "requires_user_action_type": _string_or_null(requires_user_action_type),
        "verifier_required": _bool_or_unknown(runtime_context.verifier_required),
        "verification_summary": _value_or_unknown(runtime_context.verification_summary),
        "evidence_refs": _evidence_refs_or_unknown(runtime_context.evidence_refs),
        "data_status_summary": _value_or_unknown(runtime_context.data_status_summary),
    }


def _value_or_unknown(value: str | None) -> str:
    # 中文注释：OCR prompt runtime sections 的可选业务上下文字段缺失时
    # fallback "unknown"，与 prompt 模板"未注入即 unknown"的语义保持一致。
    if value is None:
        return "unknown"
    if isinstance(value, str) and not value.strip():
        return "unknown"
    return str(value)


def _bool_or_unknown(value: bool | None) -> str:
    if value is None:
        return "unknown"
    return "true" if value else "false"


def _evidence_refs_or_unknown(refs: list[str] | None) -> str:
    if refs is None:
        return "unknown"
    if len(refs) == 0:
        return "[]"
    return ",".join(refs)


def _build_memory_summary_items(
    prompt_reference: PromptReference,
    runtime_context: OcrRuntimeContextContract,
) -> Mapping[str, object]:
    fragment = prompt_reference.prompt_fragments.get("l10_memory_summary")
    # L10 只读取 manifest 声明的 fragment 模板，并把 company-scoped
    # recall 摘要作为提示词上下文注入。它不改变 checker、任务状态或任何业务结果；
    # recall 失败时 `build_memory_summary_layer` 会输出空占位，保证 prompt build 降级。
    return {
        "fragment_schema_version": (
            fragment.schema_version if fragment is not None else "l10_memory_summary.v1"
        ),
        "correction_memory_summary": build_memory_summary_layer(
            runtime_context.company_id,
            prompt_reference.prompt_id,
            template=fragment.prompt_text if fragment is not None else None,
        ),
    }


def _string_or_null(value: str | None) -> str:
    return value if value is not None else "null"


def _validate_runtime_context_injection(
    runtime_context: OcrRuntimeContextContract,
) -> None:
    if runtime_context.channel is Channel.DESKTOP:
        if runtime_context.desktop_surface is None:
            raise InvalidOcrPromptContextError(
                "desktop OCR prompt runtime requires desktop_surface injection"
            )
        if runtime_context.team_bot_mode is not None or runtime_context.mode is not None:
            raise InvalidOcrPromptContextError(
                "desktop OCR prompt runtime must not include team_bot_mode injection"
            )
        return
    if runtime_context.channel is Channel.TEAM_BOT:
        if runtime_context.team_bot_mode is None:
            raise InvalidOcrPromptContextError(
                "team_bot OCR prompt runtime requires team_bot_mode injection"
            )
        if (
            runtime_context.desktop_surface is not None
            or runtime_context.surface is not None
        ):
            raise InvalidOcrPromptContextError(
                "team_bot OCR prompt runtime must not include desktop_surface injection"
            )


def _is_path_within_root(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


OCR_PROMPT_RUNTIME_BUILDER = ManifestBackedPromptRuntimeBuilder[
    OcrRuntimeContextContract
](
    manifest_path=OCR_PROMPT_MANIFEST_PATH,
    metadata_factory=_build_ocr_prompt_metadata,
    context_role_resolver=_context_role,
    context_channel_resolver=_context_channel,
    sections=(
        PromptRuntimeLayer(
            key="base_policy",
            layer_name="l1_base_policy",
            outer_tag="l1_base_policy",
            inner_tag="base_policy",
            resolve_items=_build_base_policy_items,
        ),
        PromptRuntimeLayer(
            key="financial_guardrail",
            layer_name="l2_financial_guardrail",
            outer_tag="l2_financial_guardrail",
            inner_tag="financial_guardrail",
            resolve_items=_build_financial_guardrail_items,
        ),
        PromptRuntimeLayer(
            key="output_contract",
            layer_name="l3_output_contract",
            outer_tag="l3_output_contract",
            inner_tag="output_contract",
            resolve_items=_build_output_contract_items,
        ),
        PromptRuntimeLayer(
            key="route_constraints",
            layer_name="l4_role_channel_policy",
            outer_tag="l4_role_channel_policy",
            inner_tag="route_constraints",
            resolve_items=_build_route_constraints_items,
        ),
        PromptRuntimeLayer(
            key="channel_policy",
            layer_name="l5_channel_policy",
            outer_tag="l5_channel_policy",
            inner_tag="channel_policy",
            resolve_items=_build_channel_policy_items,
        ),
        PromptRuntimeLayer(
            key="module_policy",
            layer_name="l6_module_policy",
            outer_tag="l6_module_policy",
            inner_tag="module_policy",
            resolve_items=_build_module_policy_items,
        ),
        PromptRuntimeLayer(
            key="tool_policy",
            layer_name="l7_tool_policy",
            outer_tag="l7_tool_policy",
            inner_tag="tool_policy",
            resolve_items=_build_tool_policy_items,
        ),
        PromptRuntimeLayer(
            key="runtime_context",
            layer_name="l8_runtime_context",
            outer_tag="l8_runtime_context",
            inner_tag="runtime_context",
            resolve_items=_build_runtime_context_items,
        ),
        PromptRuntimeLayer(
            key="task_verification",
            layer_name="l9_task_verification",
            outer_tag="l9_task_verification",
            inner_tag="task_verification",
            resolve_items=_build_task_verification_items,
        ),
        PromptRuntimeLayer(
            key="memory_summary",
            layer_name="l10_memory_summary",
            outer_tag="l10_memory_summary",
            inner_tag="memory_summary",
            resolve_items=_build_memory_summary_items,
        ),
    ),
)
