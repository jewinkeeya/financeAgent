from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final

REPO_ROOT = Path(__file__).resolve().parents[5]
PROMPT_TASK_ROOT = REPO_ROOT / "backend/prompts/tasks"
PROMPT_LAYER_ROOT = REPO_ROOT / "backend/prompts/layers"

_LAYER_REF_NAMES: Final[tuple[str, ...]] = (
    "l2_financial_guardrail",
    "l3_output_contract",
    "l7_tool_policy",
    "l10_memory_summary",
)
_NON_OCR_LAYER_REF_NAMES: Final[tuple[str, ...]] = (
    "l1_base_policy",
    "l2_financial_guardrail",
    "l3_output_contract",
    "l4_role_policy",
    "l5_channel_policy",
    "l6_module_policy",
    "l7_tool_policy",
    "l8_runtime_context",
    "l9_task_verifier",
    "l10_memory_summary",
)
_PATH_BACKED_LAYER_NAMES: Final[frozenset[str]] = frozenset(
    {
        "l1_base_policy",
        "l2_financial_guardrail",
        "l3_output_contract",
        "l4_role_policy",
        "l5_channel_policy",
        "l6_module_policy",
        "l7_tool_policy",
        "l8_runtime_context",
        "l9_task_verifier",
    }
)
DEFAULT_MEMORY_SUMMARY_MAX_CHARS: Final = 240


class PromptRuntimeLayerRefError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class PromptLayerRef:
    layer_name: str
    path: Path | None = None
    max_chars: int | None = None


DEFAULT_PROMPT_LAYER_REFS: Final[tuple[PromptLayerRef, ...]] = (
    PromptLayerRef(
        layer_name="l2_financial_guardrail",
        path=PROMPT_LAYER_ROOT / "l2_financial_guardrail.md",
    ),
    PromptLayerRef(
        layer_name="l3_output_contract",
        path=PROMPT_LAYER_ROOT / "l3_output_contract.md",
    ),
    PromptLayerRef(
        layer_name="l7_tool_policy",
        path=PROMPT_LAYER_ROOT / "l7_tool_policy.md",
    ),
    PromptLayerRef(
        layer_name="l10_memory_summary",
        max_chars=DEFAULT_MEMORY_SUMMARY_MAX_CHARS,
    ),
)
DEFAULT_NON_OCR_PROMPT_LAYER_REFS: Final[tuple[PromptLayerRef, ...]] = (
    PromptLayerRef(
        layer_name="l1_base_policy",
        path=PROMPT_LAYER_ROOT / "l1_base_policy.md",
    ),
    *DEFAULT_PROMPT_LAYER_REFS[:2],
    PromptLayerRef(
        layer_name="l4_role_policy",
        path=PROMPT_LAYER_ROOT / "l4_role_policy.md",
    ),
    PromptLayerRef(
        layer_name="l5_channel_policy",
        path=PROMPT_LAYER_ROOT / "l5_channel_policy.md",
    ),
    PromptLayerRef(
        layer_name="l6_module_policy",
        path=PROMPT_LAYER_ROOT / "l6_module_policy.md",
    ),
    DEFAULT_PROMPT_LAYER_REFS[2],
    PromptLayerRef(
        layer_name="l8_runtime_context",
        path=PROMPT_LAYER_ROOT / "l8_runtime_context.md",
    ),
    PromptLayerRef(
        layer_name="l9_task_verifier",
        path=PROMPT_LAYER_ROOT / "l9_task_verifier.md",
    ),
    DEFAULT_PROMPT_LAYER_REFS[3],
)


@dataclass(frozen=True, slots=True)
class PromptRuntimeToolPolicy:
    prompt_id: str
    route_kind: str
    allowed_functions: tuple[str, ...]
    disabled_functions: tuple[str, ...] = ()


class PromptRuntimeRegistryLookupError(KeyError):
    pass


@dataclass(frozen=True, slots=True)
class PromptRuntimeManifestRegistration:
    module_hint: str
    manifest_path: Path
    aliases: tuple[str, ...] = ()
    default_prompt_id: str | None = None
    layer_refs: tuple[PromptLayerRef, ...] = DEFAULT_NON_OCR_PROMPT_LAYER_REFS
    tool_policies: tuple[PromptRuntimeToolPolicy, ...] = ()

    @property
    def accepted_module_hints(self) -> tuple[str, ...]:
        # registry 使用调用入口的模块键做查找，同时允许保留少量别名。
        # manifest 内部的 module_hint 仍由 manifest 自己决定，resolver 不在这里改写。
        return (self.module_hint, *self.aliases)

    def matches(self, module_hint: str) -> bool:
        return _normalize_module_hint(module_hint) in {
            _normalize_module_hint(accepted)
            for accepted in self.accepted_module_hints
        }

    def load_layer_texts(self) -> dict[str, str]:
        validate_prompt_layer_refs(self.layer_refs)
        texts: dict[str, str] = {}
        for layer_ref in self.layer_refs:
            if layer_ref.path is None:
                continue
            texts[layer_ref.layer_name] = layer_ref.path.read_text(encoding="utf-8").strip()
        return texts

    @property
    def memory_summary_max_chars(self) -> int:
        for layer_ref in self.layer_refs:
            if layer_ref.layer_name == "l10_memory_summary":
                return layer_ref.max_chars or DEFAULT_MEMORY_SUMMARY_MAX_CHARS
        return DEFAULT_MEMORY_SUMMARY_MAX_CHARS

    def tool_policy_for(self, prompt_id: str) -> PromptRuntimeToolPolicy:
        for tool_policy in self.tool_policies:
            if tool_policy.prompt_id == prompt_id:
                return tool_policy
        raise ValueError(f"missing prompt runtime tool policy for prompt_id: {prompt_id}")

    def tool_policy_for_tool_request(
        self,
        tool_request: str,
    ) -> PromptRuntimeToolPolicy | None:
        # selector 使用显式 tool_request 收窄 prompt，而不是从用户自由文本猜测。
        # 一个 prompt 可以允许多个同类工具（如 approval 决策动作）；只要请求工具
        # 在该 prompt 的 L7 allowlist 内，就返回对应 policy，否则 default deny。
        normalized_tool_request = tool_request.strip()
        if not normalized_tool_request:
            return None
        for tool_policy in self.tool_policies:
            if normalized_tool_request in tool_policy.allowed_functions:
                return tool_policy
        return None


@dataclass(frozen=True, slots=True)
class PromptRuntimeRegistry:
    registrations: tuple[PromptRuntimeManifestRegistration, ...]

    def __post_init__(self) -> None:
        # 模块键和别名必须全局唯一，否则同一个 module_hint 会被分发到
        # 不同 manifest，后续 role/channel 校验也会变得不可解释。
        seen: dict[str, str] = {}
        for registration in self.registrations:
            if not registration.module_hint:
                raise ValueError("prompt runtime registry module_hint must not be empty")
            for accepted_module_hint in registration.accepted_module_hints:
                normalized = _normalize_module_hint(accepted_module_hint)
                previous = seen.get(normalized)
                if previous is not None:
                    raise ValueError(
                        "duplicate prompt runtime module_hint registration: "
                        f"{accepted_module_hint} in {previous} and "
                        f"{registration.module_hint}"
                    )
                seen[normalized] = registration.module_hint

    @property
    def module_hints(self) -> tuple[str, ...]:
        return tuple(sorted(registration.module_hint for registration in self.registrations))

    def resolve(self, module_hint: str) -> PromptRuntimeManifestRegistration:
        registration = self.resolve_or_none(module_hint)
        if registration is None:
            raise PromptRuntimeRegistryLookupError(
                f"prompt runtime module is not registered: {module_hint}"
            )
        return registration

    def resolve_or_none(
        self,
        module_hint: str,
    ) -> PromptRuntimeManifestRegistration | None:
        # resolver 只依赖这个查找接口，不在执行路径中写 if/else
        # 拼 manifest 路径，从而把“有哪些非 OCR 模块”收束在 registry。
        for registration in self.registrations:
            if registration.matches(module_hint):
                return registration
        return None


def build_default_prompt_runtime_registry() -> PromptRuntimeRegistry:
    # 这里只注册现有非 OCR prompt pack 的 manifest 路径。
    # 不注册 OCR，避免统一分发器误接管 OCR 专用 runtime；也不注册 forecast，
    # 因为公开版不包含财务预测工作区，预测意图只能 fail closed。
    return PromptRuntimeRegistry(
        registrations=(
            PromptRuntimeManifestRegistration(
                module_hint="reconciliation",
                manifest_path=PROMPT_TASK_ROOT / "reconciliation/manifest.json",
                layer_refs=load_manifest_layer_refs(
                    PROMPT_TASK_ROOT / "reconciliation/manifest.json"
                ),
                tool_policies=(
                    PromptRuntimeToolPolicy(
                        prompt_id="reconciliation.match_invoice",
                        route_kind="reconciliation",
                        allowed_functions=("match_invoice",),
                        disabled_functions=_disabled_functions_except("match_invoice"),
                    ),
                    PromptRuntimeToolPolicy(
                        prompt_id="reconciliation.classify_transactions",
                        route_kind="classification",
                        allowed_functions=("classify_transactions",),
                        disabled_functions=_disabled_functions_except(
                            "classify_transactions"
                        ),
                    ),
                    PromptRuntimeToolPolicy(
                        prompt_id="reconciliation.update_classification",
                        route_kind="classification",
                        allowed_functions=("update_classification",),
                        disabled_functions=_disabled_functions_except(
                            "update_classification"
                        ),
                    ),
                ),
            ),
            PromptRuntimeManifestRegistration(
                module_hint="approvals",
                manifest_path=PROMPT_TASK_ROOT / "approvals/manifest.json",
                aliases=("approval",),
                layer_refs=load_manifest_layer_refs(
                    PROMPT_TASK_ROOT / "approvals/manifest.json"
                ),
                tool_policies=(
                    PromptRuntimeToolPolicy(
                        prompt_id="approval.owner_team_bot_decision",
                        route_kind="approval",
                        allowed_functions=(
                            "approve_request",
                            "reject_request",
                            "return_for_supplement",
                        ),
                        disabled_functions=_disabled_functions_except(
                            "approve_request",
                            "reject_request",
                            "return_for_supplement",
                        ),
                    ),
                ),
            ),
            PromptRuntimeManifestRegistration(
                module_hint="approval_intake",
                manifest_path=PROMPT_TASK_ROOT / "approval_intake/manifest.json",
                layer_refs=load_manifest_layer_refs(
                    PROMPT_TASK_ROOT / "approval_intake/manifest.json"
                ),
                tool_policies=(
                    PromptRuntimeToolPolicy(
                        prompt_id="approval_intake.prepare_approval_submission_card",
                        route_kind="approval_intake",
                        allowed_functions=("prepare_approval_submission_card",),
                        disabled_functions=_disabled_functions_except(
                            "prepare_approval_submission_card"
                        ),
                    ),
                ),
            ),
            PromptRuntimeManifestRegistration(
                module_hint="reports",
                manifest_path=PROMPT_TASK_ROOT / "reports/manifest.json",
                aliases=("reporting",),
                layer_refs=load_manifest_layer_refs(
                    PROMPT_TASK_ROOT / "reports/manifest.json"
                ),
                tool_policies=(
                    PromptRuntimeToolPolicy(
                        prompt_id="reporting.generate_report",
                        route_kind="report",
                        allowed_functions=("generate_report",),
                        disabled_functions=_disabled_functions_except("generate_report"),
                    ),
                ),
            ),
            PromptRuntimeManifestRegistration(
                module_hint="analysis",
                manifest_path=PROMPT_TASK_ROOT / "analysis/manifest.json",
                layer_refs=load_manifest_layer_refs(
                    PROMPT_TASK_ROOT / "analysis/manifest.json"
                ),
                tool_policies=(
                    PromptRuntimeToolPolicy(
                        prompt_id="analysis.nl_query",
                        route_kind="analysis",
                        allowed_functions=("nl_query",),
                        disabled_functions=_disabled_functions_except("nl_query"),
                    ),
                ),
            ),
        )
    )


def load_manifest_layer_refs(
    manifest_path: Path,
    *,
    expected_refs: tuple[PromptLayerRef, ...] = DEFAULT_NON_OCR_PROMPT_LAYER_REFS,
) -> tuple[PromptLayerRef, ...]:
    # 中文注释：非 OCR runtime 的层顺序由 manifest layer_refs 驱动，而不是
    # resolver 私自硬编码。这里在 registry 构建阶段 fail closed，避免缺安全层
    # 的 prompt pack 被注册进主聊天 runtime。
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    raw_layer_refs = payload.get("layer_refs")
    if not isinstance(raw_layer_refs, list):
        raise PromptRuntimeLayerRefError(
            f"missing layer_refs in prompt runtime manifest: {manifest_path}"
        )
    parsed_refs = _parse_manifest_layer_refs(
        raw_layer_refs,
        manifest_path=manifest_path,
    )
    validate_prompt_layer_refs(parsed_refs)
    _validate_refs_match_expected(parsed_refs, expected_refs)
    return parsed_refs


def validate_prompt_layer_refs(
    layer_refs: tuple[PromptLayerRef, ...],
    *,
    layer_root: Path = PROMPT_LAYER_ROOT,
) -> None:
    # registry-level refs 是非 OCR runtime 的 layer source of truth。
    # 这里 fail closed 校验层名、路径边界和文件存在性，避免 resolver 在缺少
    # L2/L3/L7/L10 任一安全层时继续组装 prompt。
    names = tuple(layer_ref.layer_name for layer_ref in layer_refs)
    duplicate_names = sorted({name for name in names if names.count(name) > 1})
    if duplicate_names:
        raise PromptRuntimeLayerRefError(
            f"duplicate layer ref: {', '.join(duplicate_names)}"
        )

    actual_names = set(names)
    expected_names = set(_expected_layer_ref_names(actual_names))
    missing_names = expected_names - actual_names
    if missing_names:
        raise PromptRuntimeLayerRefError(
            f"missing layer refs: {', '.join(sorted(missing_names))}"
        )
    unknown_names = actual_names - expected_names
    if unknown_names:
        raise PromptRuntimeLayerRefError(
            f"unknown layer refs: {', '.join(sorted(unknown_names))}"
        )

    root = layer_root.resolve()
    for layer_ref in layer_refs:
        if layer_ref.layer_name in _PATH_BACKED_LAYER_NAMES:
            if layer_ref.path is None:
                raise PromptRuntimeLayerRefError(
                    f"missing layer ref path: {layer_ref.layer_name}"
                )
            _validate_layer_file(layer_ref.layer_name, layer_ref.path, layer_root=root)
            continue
        if layer_ref.layer_name == "l10_memory_summary":
            if layer_ref.max_chars is None or layer_ref.max_chars <= 0:
                raise PromptRuntimeLayerRefError(
                    "l10_memory_summary layer ref requires positive max_chars"
                )


def validate_manifest_layer_refs(
    payload: Mapping[str, object],
    *,
    manifest_path: Path,
    expected_refs: tuple[PromptLayerRef, ...] = DEFAULT_PROMPT_LAYER_REFS,
) -> None:
    # ingestion manifest 的 layer_refs 是静态治理 mirror，不驱动 resolver。
    # 测试调用本函数来保证 mirror 与 shared markdown / registry refs 一致。
    raw_layer_refs = payload.get("layer_refs")
    if not isinstance(raw_layer_refs, list):
        raise PromptRuntimeLayerRefError("missing layer_refs")

    parsed_refs = _parse_manifest_layer_refs(raw_layer_refs, manifest_path=manifest_path)

    validate_prompt_layer_refs(parsed_refs)
    _validate_refs_match_expected(parsed_refs, expected_refs)


def _parse_manifest_layer_refs(
    raw_layer_refs: object,
    *,
    manifest_path: Path,
) -> tuple[PromptLayerRef, ...]:
    if not isinstance(raw_layer_refs, list):
        raise PromptRuntimeLayerRefError("missing layer_refs")
    parsed_refs: list[PromptLayerRef] = []
    for raw_ref in raw_layer_refs:
        if not isinstance(raw_ref, Mapping):
            raise PromptRuntimeLayerRefError("invalid layer_ref entry")
        layer_name = raw_ref.get("layer_name")
        if not isinstance(layer_name, str) or not layer_name.strip():
            raise PromptRuntimeLayerRefError("invalid layer_ref layer_name")
        raw_path = raw_ref.get("path")
        path = (
            (manifest_path.parent / raw_path).resolve()
            if isinstance(raw_path, str) and raw_path.strip()
            else None
        )
        max_chars = raw_ref.get("max_chars")
        parsed_refs.append(
            PromptLayerRef(
                layer_name=layer_name,
                path=path,
                max_chars=max_chars if isinstance(max_chars, int) else None,
            )
        )
    return tuple(parsed_refs)


def _validate_refs_match_expected(
    actual_refs: tuple[PromptLayerRef, ...],
    expected_refs: tuple[PromptLayerRef, ...],
) -> None:
    actual_by_name = {layer_ref.layer_name: layer_ref for layer_ref in actual_refs}
    for expected_ref in expected_refs:
        actual_ref = actual_by_name[expected_ref.layer_name]
        if expected_ref.path is not None:
            if actual_ref.path is None or actual_ref.path.name != expected_ref.path.name:
                raise PromptRuntimeLayerRefError(
                    "layer_ref path mismatch: "
                    f"{expected_ref.layer_name}"
                )
        if expected_ref.max_chars is not None and actual_ref.max_chars != expected_ref.max_chars:
            raise PromptRuntimeLayerRefError(
                f"layer_ref max_chars mismatch: {expected_ref.layer_name}"
            )


def _validate_layer_file(layer_name: str, path: Path, *, layer_root: Path) -> None:
    resolved_path = path.resolve()
    try:
        resolved_path.relative_to(layer_root)
    except ValueError as exc:
        raise PromptRuntimeLayerRefError(
            f"layer ref path escapes prompt layer root: {layer_name}"
        ) from exc
    if resolved_path.suffix != ".md":
        raise PromptRuntimeLayerRefError(
            f"layer ref path must point to markdown: {layer_name}"
        )
    if not resolved_path.exists():
        raise PromptRuntimeLayerRefError(f"layer ref file not found: {layer_name}")


def _expected_layer_ref_names(actual_names: set[str]) -> tuple[str, ...]:
    # ingestion manifest 继续使用旧的 L2/L3/L7/L10 静态 mirror；非 OCR
    # registry 使用完整 L1-L10 refs。用实际层名是否含新增非 OCR 层来选择校验
    # 口径，避免本任务为了非 OCR 补层而要求修改 ingestion manifest。
    non_ocr_only_names = set(_NON_OCR_LAYER_REF_NAMES) - set(_LAYER_REF_NAMES)
    if actual_names.intersection(non_ocr_only_names):
        return _NON_OCR_LAYER_REF_NAMES
    return _LAYER_REF_NAMES


_REGISTERED_PROMPT_FUNCTIONS: Final[tuple[str, ...]] = (
    "parse_invoice_document",
    "parse_bank_statement",
    "confirm_parsed_fields",
    "match_invoice",
    "classify_transactions",
    "update_classification",
    "generate_report",
    "nl_query",
    "approve_request",
    "reject_request",
    "return_for_supplement",
    "prepare_approval_submission_card",
    "close_approval",
)


def _disabled_functions_except(*allowed_functions: str) -> tuple[str, ...]:
    allowed = set(allowed_functions)
    return tuple(
        function_name
        for function_name in _REGISTERED_PROMPT_FUNCTIONS
        if function_name not in allowed
    )


def _normalize_module_hint(module_hint: str) -> str:
    return module_hint.strip().lower()


DEFAULT_PROMPT_RUNTIME_REGISTRY = build_default_prompt_runtime_registry()
