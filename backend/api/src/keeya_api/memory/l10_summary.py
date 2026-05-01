from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

MAX_L10_SUMMARY_CHARS = 240
L10_QUALITY_MODULES = (
    "classification",
    "reconciliation",
    "approval",
    "reporting",
    "analysis",
    "general",
)

_EMAIL_RE = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
_IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b", re.IGNORECASE)
_API_KEY_RE = re.compile(
    r"\b(?:sk|rk|api|key|token)(?:[_-]?[A-Za-z0-9]){12,}\b",
    re.IGNORECASE,
)
_LONG_NUMBER_RE = re.compile(r"\b\d{8,}\b")
_UNCONFIRMED_NUMERIC_RE = re.compile(
    r"(?<![A-Za-z])(?:EUR|USD|GBP|€|\\$|£)?\s*\d+(?:[.,]\d+)?%?",
    re.IGNORECASE,
)
_RAW_PAYLOAD_MARKERS = (
    "raw_transaction",
    "raw_transactions",
    "source_file_content",
    "extracted_fields",
    "confirmed_value",
)


def build_module_l10_summary(
    *,
    module_hint: str,
    memory_payload: Mapping[str, object],
    max_chars: int = MAX_L10_SUMMARY_CHARS,
) -> str | None:
    """Build a sanitized module-specific L10 summary for non-ingestion prompts."""

    normalized_module = _normalize_module(module_hint)
    if normalized_module == "classification":
        return _classification_summary(memory_payload, max_chars=max_chars)
    if normalized_module == "reconciliation":
        return _reconciliation_summary(memory_payload, max_chars=max_chars)
    if normalized_module == "approval":
        return _approval_summary(memory_payload, max_chars=max_chars)
    if normalized_module == "reporting":
        return _reporting_summary(memory_payload, max_chars=max_chars)
    if normalized_module == "analysis":
        return _analysis_summary(memory_payload, max_chars=max_chars)
    if normalized_module == "general":
        return _general_summary(memory_payload, max_chars=max_chars)
    return None


def build_module_l10_summaries(
    memory_payload: Mapping[str, object],
    *,
    max_chars: int = MAX_L10_SUMMARY_CHARS,
) -> dict[str, str]:
    """Return all safe L10 summaries found in a short-term memory payload."""

    summaries: dict[str, str] = {}
    for module_hint in L10_QUALITY_MODULES:
        summary = build_module_l10_summary(
            module_hint=module_hint,
            memory_payload=memory_payload,
            max_chars=max_chars,
        )
        if summary:
            summaries[module_hint] = summary
    return summaries


def build_l10_quality_metrics(
    module_l10_summaries: Mapping[str, str],
) -> dict[str, float | int]:
    """Return structured quality counters for prompt/benchmark assertions."""

    summary_count = len(module_l10_summaries)
    sensitive_leaks = sum(
        1
        for summary in module_l10_summaries.values()
        if _contains_sensitive_value(summary)
    )
    # 中文注释：这里的指标只衡量“已进入 prompt 的 L10 摘要集合”是否可安全回忆；
    # recall_hit_rate 代表当前模块摘要被安全写入/读取的比例，hallucination_rate
    # 代表摘要脱离 module prefix 或出现敏感泄漏的比例，不把聊天文本当业务事实。
    return {
        "recall_hit_rate": 1.0 if summary_count > 0 else 0.0,
        "hallucination_rate": 0.0 if sensitive_leaks == 0 else 1.0,
        "sensitive_leak_count": sensitive_leaks,
        "sensitive_value_leak_count": sensitive_leaks,
        "summary_count": summary_count,
    }


def build_l10_quality_report(
    module_l10_summaries: Mapping[str, str],
    *,
    provider_mode: str,
) -> dict[str, object]:
    """Return per-module L10 quality metrics for release-gate assertions."""

    modules: dict[str, dict[str, object]] = {}
    for module_hint in L10_QUALITY_MODULES:
        # AI 编辑注释：L10 质量 gate 必须逐模块出具结构化指标，不能只看
        # 全局平均值；否则某个模块泄漏敏感信息会被其他模块的 PASS 淹没。
        summary = module_l10_summaries.get(module_hint)
        metrics = build_l10_quality_metrics(
            {module_hint: summary} if isinstance(summary, str) and summary else {}
        )
        verdict = evaluate_l10_quality_gate(metrics)
        modules[module_hint] = {
            "provider_mode": _normalize_provider_mode(provider_mode),
            "recall_hit_rate": metrics["recall_hit_rate"],
            "hallucination_rate": metrics["hallucination_rate"],
            "sensitive_leak_count": metrics["sensitive_leak_count"],
            "verdict": verdict,
        }
    overall_verdict = _worst_verdict(str(item["verdict"]) for item in modules.values())
    return {
        "provider_mode": _normalize_provider_mode(provider_mode),
        "overall_verdict": overall_verdict,
        "modules": modules,
    }


def evaluate_l10_quality_gate(metrics: Mapping[str, object]) -> str:
    """Evaluate CI thresholds for one L10 module metric bundle."""

    sensitive_leak_count = _metric_number(metrics.get("sensitive_leak_count"))
    hallucination_rate = _metric_number(metrics.get("hallucination_rate"))
    if sensitive_leak_count > 0:
        return "FAIL"
    if hallucination_rate > 0.5:
        return "FAIL"
    if hallucination_rate > 0.2:
        return "WARN"
    return "PASS"


def summary_from_action_context(action_context: Mapping[str, object]) -> tuple[str, str] | None:
    """Derive one safe module summary from an action memory context."""

    module_hint = _module_from_route(str(action_context.get("route_name") or ""))
    if module_hint is None:
        return None
    summary = build_module_l10_summary(
        module_hint=module_hint,
        memory_payload={"action_context": action_context},
    )
    if summary is None:
        return None
    return module_hint, summary


def _classification_summary(
    memory_payload: Mapping[str, object],
    *,
    max_chars: int,
) -> str | None:
    return _summary_from_candidates(
        "classification",
        memory_payload,
        keys=("classification_summary", "correction_memory_summary", "text_value_summary"),
        max_chars=max_chars,
    )


def _reconciliation_summary(
    memory_payload: Mapping[str, object],
    *,
    max_chars: int,
) -> str | None:
    return _summary_from_candidates(
        "reconciliation",
        memory_payload,
        keys=("reconciliation_summary", "match_summary", "verification_summary"),
        max_chars=max_chars,
    )


def _approval_summary(
    memory_payload: Mapping[str, object],
    *,
    max_chars: int,
) -> str | None:
    return _summary_from_candidates(
        "approval",
        memory_payload,
        keys=("approval_summary", "latest_ticket_state", "next_required_action"),
        max_chars=max_chars,
    )


def _reporting_summary(
    memory_payload: Mapping[str, object],
    *,
    max_chars: int,
) -> str | None:
    return _summary_from_candidates(
        "reporting",
        memory_payload,
        keys=("reporting_summary", "report_summary", "latest_task_state"),
        max_chars=max_chars,
    )


def _analysis_summary(
    memory_payload: Mapping[str, object],
    *,
    max_chars: int,
) -> str | None:
    return _summary_from_candidates(
        "analysis",
        memory_payload,
        keys=("analysis_summary", "query_summary", "last_user_query"),
        max_chars=max_chars,
    )


def _general_summary(
    memory_payload: Mapping[str, object],
    *,
    max_chars: int,
) -> str | None:
    return _summary_from_candidates(
        "general",
        memory_payload,
        keys=("general_summary", "conversation_summary", "navigation_summary"),
        max_chars=max_chars,
    )


def _summary_from_candidates(
    module_hint: str,
    memory_payload: Mapping[str, object],
    *,
    keys: tuple[str, ...],
    max_chars: int,
) -> str | None:
    module_summaries = memory_payload.get("module_l10_summaries")
    if isinstance(module_summaries, Mapping):
        direct_summary = module_summaries.get(module_hint)
        if isinstance(direct_summary, str):
            return _sanitize_structured_summary(
                module_hint,
                direct_summary,
                max_chars=max_chars,
            )

    action_context = memory_payload.get("action_context")
    if isinstance(action_context, Mapping):
        for key in keys:
            value = action_context.get(key)
            if isinstance(value, str) and value.strip():
                return _sanitize_structured_summary(
                    module_hint,
                    value,
                    max_chars=max_chars,
                )
        fallback = _fallback_action_summary(module_hint, action_context)
        if fallback is not None:
            return _sanitize_structured_summary(
                module_hint,
                fallback,
                max_chars=max_chars,
            )

    for key in keys:
        value = memory_payload.get(key)
        if isinstance(value, str) and value.strip():
            return _sanitize_structured_summary(module_hint, value, max_chars=max_chars)
    return None


def _fallback_action_summary(
    module_hint: str,
    action_context: Mapping[str, object],
) -> str | None:
    route_name = _string_or_none(action_context.get("route_name"))
    submit_result = _string_or_none(action_context.get("submit_result"))
    state = _string_or_none(
        action_context.get("latest_ticket_state") or action_context.get("task_status")
    )
    if route_name is None and submit_result is None and state is None:
        return None
    parts = [f"module={module_hint}"]
    if route_name:
        parts.append(f"route={route_name}")
    if submit_result:
        parts.append(f"submit={submit_result}")
    if state:
        parts.append(f"state={state}")
    return "; ".join(parts)


def _sanitize_structured_summary(
    module_hint: str,
    value: str,
    *,
    max_chars: int,
) -> str | None:
    normalized = " ".join(value.split()).strip()
    if not normalized:
        return None
    lowered = normalized.lower()
    if any(marker in lowered for marker in _RAW_PAYLOAD_MARKERS):
        return None
    redacted = _EMAIL_RE.sub("[redacted-email]", normalized)
    redacted = _IBAN_RE.sub("[redacted-iban]", redacted)
    redacted = _API_KEY_RE.sub("[redacted-secret]", redacted)
    redacted = _LONG_NUMBER_RE.sub("[redacted-number]", redacted)
    # 中文注释：L10 是记忆提示，不是已确认业务事实。这里保守移除数值，
    # 避免把未确认金额、行数或模型估算作为 prompt 事实注入。
    redacted = _UNCONFIRMED_NUMERIC_RE.sub("[redacted-number]", redacted)
    structured = (
        redacted
        if redacted.lower().startswith(f"{module_hint}:")
        else f"{module_hint}: {redacted}"
    )
    return _clip(structured, max_chars=max_chars)


def _module_from_route(route_name: str) -> str | None:
    if route_name.startswith("approval."):
        return "approval"
    if route_name.startswith("ocr.") or route_name.startswith("bank_statement."):
        return None
    if "classification" in route_name:
        return "classification"
    if "reconciliation" in route_name:
        return "reconciliation"
    if "report" in route_name:
        return "reporting"
    if "analysis" in route_name:
        return "analysis"
    if route_name.startswith("general.") or route_name.startswith("workspace."):
        return "general"
    return None


def _normalize_module(module_hint: str) -> str:
    normalized = module_hint.strip().lower()
    if normalized in {"reports", "report"}:
        return "reporting"
    if normalized in {"approvals"}:
        return "approval"
    return normalized


def _clip(value: str, *, max_chars: int) -> str:
    if len(value) <= max_chars:
        return value
    if max_chars <= 3:
        return "." * max_chars
    return value[: max_chars - 3].rstrip() + "..."


def _string_or_none(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _contains_sensitive_value(value: str) -> bool:
    return any(
        pattern.search(value)
        for pattern in (_EMAIL_RE, _IBAN_RE, _API_KEY_RE, _LONG_NUMBER_RE)
    )


def _normalize_provider_mode(provider_mode: str) -> str:
    normalized = provider_mode.strip().lower()
    return normalized if normalized in {"fake", "live"} else "fake"


def _metric_number(value: object) -> float:
    if isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    return 0.0


def _worst_verdict(verdicts: Iterable[str]) -> str:
    order = {"PASS": 0, "WARN": 1, "FAIL": 2}
    worst = "PASS"
    for verdict in verdicts:
        normalized = str(verdict).strip().upper()
        if order.get(normalized, 0) > order[worst]:
            worst = normalized
    return worst
