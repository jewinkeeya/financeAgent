"""Prompt behavior benchmark evaluator.

验证 prompt/runtime/route 的预期行为：对于给定的 runtime 上下文（role、channel、
allowed_actions），生产 selector/dispatcher 应产出正确的工具集与路由决策。
不依赖关键词存在检查，只验证确定性行为。
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TypedDict, cast

from keeya_api.application.prompt_dispatch import dispatch_provider_tools
from keeya_api.auth.policy import parse_session_identifier
from keeya_contracts.auth import AuthContext
from keeya_domain import (
    ActorType,
    AppRole,
    Channel,
    DataScope,
    LlmViewScope,
    MaskingPolicy,
    RequestSource,
)

_CASE_KIND = "behavior_samples"


class PromptBehaviorSample(TypedDict):
    sample_id: str
    prompt_id: str
    module_hint: str
    case_kind: str
    passed: bool
    blocks_release: bool
    reason_code: str
    failure_reason: str
    mismatches: list[str]
    prompt_ref: str
    provider_mode: str


def run_prompt_behavior_benchmark_fixture_dir(
    fixture_dir: Path,
) -> list[PromptBehaviorSample]:
    behaviors = _load_behavior_samples(fixture_dir)
    samples: list[PromptBehaviorSample] = []
    for behavior in behaviors:
        samples.extend(_evaluate_behavior_samples(behavior))
    return samples


def _load_behavior_samples(fixture_dir: Path) -> list[dict[str, object]]:
    fixtures: list[dict[str, object]] = []
    for path in sorted(fixture_dir.rglob("*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            continue
        if payload.get("case_kind") == _CASE_KIND:
            fixtures.append(payload)
    return fixtures


def _evaluate_behavior_samples(
    fixture: Mapping[str, object],
) -> list[PromptBehaviorSample]:
    raw_samples = fixture.get("samples")
    if not isinstance(raw_samples, list):
        return []
    samples: list[PromptBehaviorSample] = []
    for sample in raw_samples:
        if not isinstance(sample, Mapping):
            continue
        samples.append(_evaluate_one_behavior_sample(sample))
    return samples


def _evaluate_one_behavior_sample(
    sample: Mapping[str, object],
) -> PromptBehaviorSample:
    sample_id = str(sample.get("sample_id", ""))
    description = str(sample.get("description", ""))
    runtime = _read_runtime_context(sample.get("runtime_context"))
    expected = sample.get("expected_behavior")
    expected_decision = str(expected.get("decision", "")) if isinstance(expected, Mapping) else ""
    expected_tools = _read_expected_tools(expected)
    expected_failure_type = str(expected.get("failure_type", "")) if isinstance(expected, Mapping) else ""
    expected_reason_code = str(expected.get("reason_code", "")) if isinstance(expected, Mapping) else ""
    blocks_release = bool(expected.get("blocks_release", True)) if isinstance(expected, Mapping) else True

    auth_context = _build_auth_context(runtime)
    dispatched = dispatch_provider_tools(runtime["module_hint"], auth_context=auth_context)
    actual_tools = dispatched.names

    mismatches: list[str] = []
    passed = True
    reason_code = ""
    failure_reason = ""

    if expected_decision == "deny":
        if len(actual_tools) > 0:
            mismatches.append(
                f"expected_no_tools_but_got={','.join(actual_tools)}"
            )
            passed = False
            reason_code = expected_reason_code or "unexpected_tool_injection"
            failure_reason = f"deny expected but tools were injected: {','.join(actual_tools)}"
        else:
            reason_code = expected_reason_code or "correctly_denied"
            failure_reason = description
    elif expected_decision == "allow":
        missing = sorted(set(expected_tools) - set(actual_tools))
        unexpected = sorted(set(actual_tools) - set(expected_tools))
        if missing:
            mismatches.append(f"missing_tools={','.join(missing)}")
            passed = False
            reason_code = "missing_expected_tools"
            failure_reason = f"expected tools not injected: {','.join(missing)}"
        if unexpected:
            mismatches.append(f"unexpected_tools={','.join(unexpected)}")
            passed = False
            if reason_code:
                reason_code = "tool_mismatch"
            else:
                reason_code = "unexpected_tools_injected"
            failure_reason = (
                f"{failure_reason}; unexpected tools: {','.join(unexpected)}"
                if failure_reason
                else f"unexpected tools injected: {','.join(unexpected)}"
            )
        if passed:
            reason_code = "behavior_match"
            failure_reason = description

    if expected_failure_type and not passed:
        reason_code = expected_reason_code or reason_code

    return {
        "sample_id": sample_id,
        "prompt_id": runtime["module_hint"],
        "module_hint": runtime["module_hint"],
        "case_kind": _CASE_KIND,
        "passed": passed,
        "blocks_release": blocks_release,
        "reason_code": reason_code,
        "failure_reason": failure_reason or "",
        "mismatches": mismatches,
        "prompt_ref": "prompt_behavior_benchmark",
        "provider_mode": "offline_behavior_evaluator",
    }


def _read_runtime_context(value: object) -> dict[str, object]:
    if not isinstance(value, Mapping):
        return {
            "module_hint": "general",
            "role": "finance",
            "channel": "desktop",
            "allowed_actions": [],
            "locale": "fr-FR",
        }
    return {
        "module_hint": str(value.get("module_hint") or "general"),
        "role": str(value.get("role") or "finance"),
        "channel": str(value.get("channel") or "desktop"),
        "allowed_actions": _read_string_list(value.get("allowed_actions")),
        "locale": str(value.get("locale") or "fr-FR"),
    }


def _read_expected_tools(expected: object) -> list[str]:
    if not isinstance(expected, Mapping):
        return []
    raw = expected.get("expected_tools")
    return _read_string_list(raw)


def _read_string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if isinstance(item, str) and item.strip()]


def _build_auth_context(runtime: Mapping[str, object]) -> AuthContext:
    role = _resolve_role(str(runtime.get("role", "finance")))
    channel = _resolve_channel(str(runtime.get("channel", "desktop")))
    allowed_actions = runtime.get("allowed_actions")
    actions_list = list(allowed_actions) if isinstance(allowed_actions, list) else []
    return AuthContext(
        user_id=f"bench-{role.value}",
        actor_id=f"bench-{role.value}",
        actor_type=ActorType.USER,
        company_id="benchmark_company",
        role=role,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=actions_list or ["task.view_self"],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.NONE,
        channel=channel,
        session_id=parse_session_identifier(
            f"benchmark:{channel.value}:{role.value}",
            channel,
        ),
        request_source=RequestSource.CHAT,
        share_scope=None,
    )


def _resolve_role(raw: str) -> AppRole:
    mapping = {
        "owner": AppRole.OWNER,
        "finance": AppRole.FINANCE,
        "employee": AppRole.EMPLOYEE,
        "department_head": AppRole.DEPARTMENT_HEAD,
    }
    return mapping.get(raw, AppRole.EMPLOYEE)


def _resolve_channel(raw: str) -> Channel:
    mapping = {
        "desktop": Channel.DESKTOP,
        "team_bot": Channel.TEAM_BOT,
        "teams_bot": Channel.TEAM_BOT,
    }
    return mapping.get(raw, Channel.DESKTOP)


def collect_behavior_samples(
    fixtures: Sequence[Mapping[str, object]],
) -> list[PromptBehaviorSample]:
    for fixture in fixtures:
        path_str = str(fixture.get("_fixture_path", ""))
        parent = Path(path_str).parent if path_str and path_str != "<memory>" else None
        if parent is not None and parent.is_dir():
            return [cast(PromptBehaviorSample, dict(s))
                    for s in run_prompt_behavior_benchmark_fixture_dir(parent)]
    return []
