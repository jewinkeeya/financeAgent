from __future__ import annotations

from pathlib import Path

from keeya_api.auth.policy import parse_session_identifier
from keeya_api.memory.l10_summary import (
    build_l10_quality_metrics,
    build_module_l10_summaries,
    build_module_l10_summary,
)
from keeya_api.memory.short_term_runtime import (
    build_chat_prompt_memory_payload,
    finalize_chat_memory_context,
    prepare_chat_memory_context,
    safe_record_action_memory_context,
)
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


def test_l10_summary_builds_independent_sanitized_module_summaries() -> None:
    """L10 非 ingestion 摘要必须按模块独立截断和脱敏，不能携带未确认数值。"""

    payload = {
        "module_l10_summaries": {
            "classification": (
                "Prefer SaaS subscriptions for Acme Cloud 123456789, amount EUR 320.50, "
                "owner finance@example.test"
            ),
            "reconciliation": "Match only after invoice reference is confirmed.",
            "approval": "Owner returned request for supplement.",
            "reporting": "Draft report needs finance review before finalize.",
            "analysis": "Use read-only top expense query intent.",
        }
    }

    summaries = build_module_l10_summaries(payload)

    assert set(summaries) == {
        "classification",
        "reconciliation",
        "approval",
        "reporting",
        "analysis",
    }
    for module_hint, summary in summaries.items():
        assert summary.startswith(f"{module_hint}:")
        assert len(summary) <= 240
        assert "320.50" not in summary
        assert "123456789" not in summary
        assert "finance@example.test" not in summary
        assert "sk_live" not in summary


def test_l10_quality_metrics_cover_recall_hallucination_and_sensitive_filters() -> None:
    """跨模块 L10 样本必须输出 recall/hallucination 指标并过滤敏感值。"""

    payload = {
        "module_l10_summaries": {
            "classification": "classification: prefer SaaS mapping, API key sk_live_secret123456789",
            "reconciliation": "reconciliation: invoice ref confirmed by finance",
            "approval": "approval: waiting owner decision",
            "reporting": "reporting: report warning requires review",
            "analysis": "analysis: use read-only variance query",
        }
    }

    summaries = build_module_l10_summaries(payload)
    metrics = build_l10_quality_metrics(summaries)

    assert set(summaries) == {
        "classification",
        "reconciliation",
        "approval",
        "reporting",
        "analysis",
    }
    assert summaries["classification"] == "classification: prefer SaaS mapping, API key [redacted-secret]"
    assert metrics["recall_hit_rate"] == 1.0
    assert metrics["hallucination_rate"] == 0.0
    assert metrics["sensitive_value_leak_count"] == 0


def test_l10_summary_omits_raw_or_unconfirmed_payloads() -> None:
    """原始交易、confirmed_value 和 source 内容不能进入 L10 prompt 摘要。"""

    assert (
        build_module_l10_summary(
            module_hint="classification",
            memory_payload={
                "classification_summary": "raw_transaction={amount: 88, supplier: X}"
            },
        )
        is None
    )
    assert (
        build_module_l10_summary(
            module_hint="reporting",
            memory_payload={"reporting_summary": "confirmed_value promoted by model"},
        )
        is None
    )


def test_short_term_runtime_roundtrips_module_l10_summary(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """业务动作写入的模块 L10 摘要必须能被下一轮 chat prompt 读取。"""

    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(tmp_path / "memory-runtime"))
    auth_context = _auth_context()

    safe_record_action_memory_context(
        auth_context=auth_context,
        route_name="classification.manual_update",
        request_payload={
            "feedback_note": (
                "Prefer SaaS category for Acme Cloud 123456789 amount 123.45 "
                "finance@example.test"
            )
        },
        response_payload={"task_state": "accepted"},
        submit_result="accepted",
        occurred_at="2026-04-19T00:00:00Z",
    )
    preparation = prepare_chat_memory_context(
        auth_context=auth_context,
        request_payload={"state": {"module_hint": "classification"}},
        user_message="reuse classification context",
        occurred_at="2026-04-19T00:01:00Z",
    )

    prompt_payload = build_chat_prompt_memory_payload(preparation)

    assert prompt_payload is not None
    summaries = prompt_payload["module_l10_summaries"]
    assert isinstance(summaries, dict)
    summary = summaries["classification"]
    assert len(summary) <= 240
    assert "123.45" not in summary
    assert "123456789" not in summary
    assert "finance@example.test" not in summary
    assert prompt_payload["l10_quality_metrics"] == {
        "hallucination_rate": 0.0,
        "recall_hit_rate": 1.0,
        "sensitive_leak_count": 0,
        "sensitive_value_leak_count": 0,
        "summary_count": 1,
    }
    assert prompt_payload["correction_memory_summary"] == summary

    finalize_chat_memory_context(preparation, assistant_reply="noted")
    next_preparation = prepare_chat_memory_context(
        auth_context=auth_context,
        request_payload={"state": {"module_hint": "classification"}},
        user_message="read it again",
        occurred_at="2026-04-19T00:02:00Z",
    )
    next_prompt_payload = build_chat_prompt_memory_payload(next_preparation)

    assert next_prompt_payload is not None
    assert next_prompt_payload["module_l10_summaries"]["classification"] == summary


def _auth_context() -> AuthContext:
    return AuthContext(
        user_id="user_finance_1",
        actor_id="user_finance_1",
        actor_type=ActorType.USER,
        company_id="company_demo",
        role=AppRole.FINANCE,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=["analysis.query"],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.NONE,
        channel=Channel.DESKTOP,
        session_id=parse_session_identifier("web:desktop:finance-session", Channel.DESKTOP),
        request_source=RequestSource.CHAT,
        share_scope=None,
    )
