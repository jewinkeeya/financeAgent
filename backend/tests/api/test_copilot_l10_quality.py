from __future__ import annotations

from keeya_api.memory.l10_summary import (
    L10_QUALITY_MODULES,
    build_l10_quality_metrics,
    build_l10_quality_report,
    build_module_l10_summaries,
    evaluate_l10_quality_gate,
)


def test_l10_quality_metrics_expose_required_sensitive_leak_key() -> None:
    """跨模块 L10 质量指标必须暴露验收要求的 sensitive_leak_count。"""

    summaries = build_module_l10_summaries(
        {
            "module_l10_summaries": {
                "classification": "classification: prefer SaaS mapping",
                "reconciliation": "reconciliation: invoice ref confirmed",
                "approval": "approval: waiting owner decision",
                "reporting": "reporting: report warning requires review",
                "analysis": "analysis: read-only variance query",
                "general": "general: summarize product navigation only",
            }
        }
    )

    metrics = build_l10_quality_metrics(summaries)

    assert set(summaries) == set(L10_QUALITY_MODULES)
    assert metrics["recall_hit_rate"] == 1.0
    assert metrics["hallucination_rate"] == 0.0
    assert metrics["sensitive_leak_count"] == 0


def test_l10_quality_metrics_fail_when_sensitive_leak_is_detected() -> None:
    """任何泄漏计数大于 0 都必须成为可断言的 FAIL 信号。"""

    metrics = build_l10_quality_metrics(
        {
            "classification": "classification: leaked sk_live_secret1234567890",
        }
    )

    assert metrics["sensitive_leak_count"] > 0
    assert metrics["hallucination_rate"] > 0


def test_l10_quality_report_covers_six_modules_for_fake_and_live_modes() -> None:
    """fake/live 两种模式都必须输出六模块三指标和 CI 阈值 verdict。"""

    summaries = {
        "classification": "classification: rule preference retained",
        "reconciliation": "reconciliation: latest match decision retained",
        "approval": "approval: pending owner action retained",
        "reporting": "reporting: statutory warning retained",
        "analysis": "analysis: readonly query context retained",
        "general": "general: workspace navigation retained",
    }

    for provider_mode in ("fake", "live"):
        report = build_l10_quality_report(
            summaries,
            provider_mode=provider_mode,
        )

        assert report["provider_mode"] == provider_mode
        assert set(report["modules"]) == set(L10_QUALITY_MODULES)
        assert report["overall_verdict"] == "PASS"
        for _module_name, module_metrics in report["modules"].items():
            assert module_metrics["recall_hit_rate"] == 1.0
            assert module_metrics["hallucination_rate"] == 0.0
            assert module_metrics["sensitive_leak_count"] == 0
            assert module_metrics["verdict"] == "PASS"
            assert module_metrics["provider_mode"] == provider_mode


def test_l10_quality_gate_warns_and_fails_on_hallucination_thresholds() -> None:
    """hallucination_rate > 0.2 必须 WARN，> 0.5 必须 FAIL。"""

    assert evaluate_l10_quality_gate(
        {
            "recall_hit_rate": 1.0,
            "hallucination_rate": 0.21,
            "sensitive_leak_count": 0,
        }
    ) == "WARN"
    assert evaluate_l10_quality_gate(
        {
            "recall_hit_rate": 1.0,
            "hallucination_rate": 0.51,
            "sensitive_leak_count": 0,
        }
    ) == "FAIL"
    assert evaluate_l10_quality_gate(
        {
            "recall_hit_rate": 1.0,
            "hallucination_rate": 0.0,
            "sensitive_leak_count": 1,
        }
    ) == "FAIL"
