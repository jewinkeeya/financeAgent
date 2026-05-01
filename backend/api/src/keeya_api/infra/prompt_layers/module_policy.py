from __future__ import annotations

import json
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Final, cast

REPO_ROOT = Path(__file__).resolve().parents[6]
PROMPT_TASK_ROOT = REPO_ROOT / "backend/prompts/tasks"


@dataclass(frozen=True, slots=True)
class _ModulePolicySpec:
    canonical_module_hint: str
    aliases: tuple[str, ...]
    route_boundary: str
    manifest_path: Path | None


_MODULE_POLICY_SPECS: Final[tuple[_ModulePolicySpec, ...]] = (
    _ModulePolicySpec(
        canonical_module_hint="ocr",
        aliases=(),
        route_boundary=(
            "OCR 模块路由边界：触发 OCR Tool，解释待确认/复核/完成状态，"
            "不自行抽字段。"
        ),
        manifest_path=PROMPT_TASK_ROOT / "ingestion/manifest.json",
    ),
    _ModulePolicySpec(
        canonical_module_hint="reconciliation",
        aliases=(),
        route_boundary=(
            "reconciliation 模块路由边界：触发对账 Tool，解释低置信度冲突，"
            "不自行决定最终科目。"
        ),
        manifest_path=PROMPT_TASK_ROOT / "reconciliation/manifest.json",
    ),
    _ModulePolicySpec(
        canonical_module_hint="approval",
        aliases=("approvals",),
        route_boundary="approval 模块路由边界：引导审批动作，解释状态，不绕过规则直接批准或拒绝。",
        manifest_path=PROMPT_TASK_ROOT / "approvals/manifest.json",
    ),
    _ModulePolicySpec(
        canonical_module_hint="reporting",
        aliases=("reports",),
        route_boundary="reporting 模块路由边界：触发报表 Tool，仅解释已校验结果。",
        manifest_path=PROMPT_TASK_ROOT / "reports/manifest.json",
    ),
    _ModulePolicySpec(
        canonical_module_hint="analysis",
        aliases=(),
        route_boundary=(
            "analysis 模块路由边界：触发受控数据查询 Tool，说明口径和局限，"
            "不在 Tool 调用前给出数据结论。"
        ),
        manifest_path=PROMPT_TASK_ROOT / "analysis/manifest.json",
    ),
    _ModulePolicySpec(
        canonical_module_hint="forecast",
        aliases=(),
        route_boundary=(
            "forecast 模块路由边界：公开版不包含该能力；不自行计算，不提供入口，"
            "也不把预测请求包装成受控查询。"
        ),
        manifest_path=None,
    ),
)


def build_l6_module_policy(module_hint: str, purpose: str | None = None) -> str:
    # L6 是按 module_hint 参数化的半稳定层。OCR runtime 会把
    # manifest-backed `prompt_reference.purpose` 传入这里，确保模块边界从
    # manifest purpose 派生；standalone 调用才读取现有 manifest 聚合 purpose。
    normalized_module_hint = _normalize_module_hint(module_hint)
    spec = _resolve_module_policy_spec(normalized_module_hint, original=module_hint)
    manifest_purpose = purpose or _manifest_purpose_summary(spec)

    return "\n".join(
        (
            "L6 Module Policy",
            f"module_hint={spec.canonical_module_hint}",
            f"requested_module_hint={normalized_module_hint}",
            f"manifest_purpose={manifest_purpose}",
            "policy_source=从 manifest purpose 派生模块路由边界，并叠加 PRD 07 的模块职责边界。",
            f"route_boundary={spec.route_boundary}",
        )
    )


def _normalize_module_hint(module_hint: str) -> str:
    return module_hint.strip().lower()


def _resolve_module_policy_spec(
    normalized_module_hint: str,
    *,
    original: str,
) -> _ModulePolicySpec:
    for spec in _MODULE_POLICY_SPECS:
        accepted_module_hints = (spec.canonical_module_hint, *spec.aliases)
        if normalized_module_hint in accepted_module_hints:
            return spec
    raise ValueError(f"unsupported prompt module_hint: {original}")


def _manifest_purpose_summary(spec: _ModulePolicySpec) -> str:
    if spec.manifest_path is None:
        return "manifest_purpose_unavailable=forecast is not included in the public distribution"
    return " | ".join(
        _load_manifest_purposes(
            spec.manifest_path,
            module_hint=spec.canonical_module_hint,
        )
    )


@cache
def _load_manifest_purposes(
    manifest_path: Path,
    *,
    module_hint: str,
) -> tuple[str, ...]:
    # 这里只读取 manifest 的 purpose 字段，不读取 prompt body、
    # 不修改 backend/prompts，也不把 manifest 外的信息当作模块边界来源。
    payload = cast(dict[str, object], json.loads(manifest_path.read_text(encoding="utf-8")))
    raw_prompts = payload.get("prompts")
    if not isinstance(raw_prompts, list):
        raise ValueError(f"invalid prompt manifest prompts: {manifest_path}")

    purposes: list[str] = []
    for raw_prompt in raw_prompts:
        if not isinstance(raw_prompt, dict):
            raise ValueError(f"invalid prompt manifest entry: {manifest_path}")
        prompt = cast(dict[str, object], raw_prompt)
        if prompt.get("module_hint") != module_hint:
            continue
        purpose = prompt.get("purpose")
        if not isinstance(purpose, str) or not purpose:
            raise ValueError(f"invalid prompt manifest purpose: {manifest_path}")
        purposes.append(purpose)

    if not purposes:
        raise ValueError(
            "prompt manifest has no purpose for module_hint "
            f"{module_hint}: {manifest_path}"
        )
    return tuple(purposes)
