from __future__ import annotations

import json
from collections.abc import Mapping

import pytest

from keeya_api.application.verifier.config import load_verifier_provider_config
from keeya_api.application.verifier.conflict_resolver import resolve_verifier_conflict
from keeya_api.application.verifier.models import (
    VerifierAgentProfile,
    VerifierAgentResult,
    VerifierAgentRun,
    VerifierEvidenceBundle,
)
from keeya_api.application.verifier.orchestrator import VerifierAgentOrchestrator
from keeya_api.application.verifier.provider_factory import (
    build_verifier_profile_from_config,
    build_verifier_provider_from_config,
)
from keeya_api.application.verifier.providers.approval_chat import ApprovalChatVerifierProvider
from keeya_api.application.verifier.providers.classification_chat import (
    ClassificationChatVerifierProvider,
)
from keeya_api.application.verifier.providers.reporting_chat import ReportingChatVerifierProvider
from keeya_api.application.verifier.sync_gate import evaluate_sync_verifier_gate
from keeya_api.application.verifier.trigger_policy import (
    should_require_regression_verifier,
    should_require_verifier,
)
from keeya_domain import VerificationStatus


def _profile(*, model_family: str = "claude") -> VerifierAgentProfile:
    return VerifierAgentProfile(
        profile_name="ocr_high_risk_v1",
        provider_name="fake",
        model="claude-3-5-sonnet-verifier",
        model_family=model_family,
        prompt_id="verification.ocr_high_risk",
        prompt_version="2026-04-16.v1",
        output_schema_version="verifier_agent_result.v1",
    )


def _evidence(
    *,
    checker_status: VerificationStatus = VerificationStatus.FAIL,
    checker_reason_codes: tuple[str, ...] = ("amount_triangle_failed",),
    checker_failure_type: str | None = "amount_triangle_mismatch",
    primary_model_family: str | None = "gemini",
    trigger_flags: tuple[str, ...] = (),
) -> VerifierEvidenceBundle:
    return VerifierEvidenceBundle(
        job_id="job_ocr_1",
        job_version=1,
        job_type="invoice_ocr",
        company_id="company_demo",
        business_ref_type="source_file",
        business_ref_id="file_ocr_1",
        source_channel="desktop",
        primary_model_provider="google",
        primary_model_family=primary_model_family,
        primary_model="gemini-3.5-pro",
        primary_prompt_version="2026-04-14.v2",
        checker_name="invoice_parse_checker",
        checker_status=checker_status,
        checker_reason_codes=checker_reason_codes,
        checker_summary="OCR amount triangle failed",
        checker_failure_type=checker_failure_type,
        checker_required_action_type="upload_missing_file",
        extracted_fields={
            "amount_ht": 100.0,
            "tva_amount": 20.0,
            "amount_ttc": 135.0,
        },
        source_evidence={"source_file_id": "file_ocr_1"},
        verification_question=(
            "Verify whether the OCR amount fields are internally consistent."
        ),
        trigger_flags=trigger_flags,
    )


class _CapturingProvider:
    def __init__(self, payload: Mapping[str, object]) -> None:
        self.payload = payload
        self.calls: list[tuple[VerifierAgentProfile, VerifierEvidenceBundle]] = []

    def run_agent(
        self,
        *,
        profile: VerifierAgentProfile,
        evidence: VerifierEvidenceBundle,
    ) -> Mapping[str, object]:
        self.calls.append((profile, evidence))
        return self.payload


class _RaisingProvider:
    def run_agent(
        self,
        *,
        profile: VerifierAgentProfile,
        evidence: VerifierEvidenceBundle,
    ) -> Mapping[str, object]:
        from keeya_api.application.verifier.providers.base import VerifierProviderError

        raise VerifierProviderError(
            "verifier_provider_timeout",
            "provider timed out in test",
        )


def _require_verifier_result(run: VerifierAgentRun) -> VerifierAgentResult:
    assert run.result is not None
    return run.result


def test_trigger_policy_requires_verifier_for_ocr_amount_ambiguity() -> None:
    """
    测试说明：
    测试场景标识：
    test_trigger_policy_requires_verifier_for_ocr_amount_ambiguity
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    decision = should_require_verifier(_evidence())

    assert decision.required is True
    assert decision.reason_code == "ocr_amount_ambiguity"


def test_trigger_policy_requires_regression_verifier_only_for_high_risk_operations() -> None:
    """
    测试说明：
    测试场景标识：
    test_trigger_policy_requires_regression_verifier_only_for_high_risk_operations
    主聊天 free-form 对话不能把自己当 verifier；只有明确的高风险 module+operation
    才会触发主动 verifier 回归。
    """
    required = should_require_regression_verifier(
        module_hint="reconciliation",
        operation="update_classification",
    )
    free_form = should_require_regression_verifier(
        module_hint="general",
        operation=None,
    )

    assert required.required is True
    assert required.reason_code == "classification_writeback_requires_verifier"
    assert free_form.required is False
    assert free_form.reason_code is None


def test_trigger_policy_declares_all_high_risk_write_operations() -> None:
    """高风险 verifier 触发规则必须集中在 trigger_policy，不散落到 application。"""

    cases = [
        ("classification", "update_classification"),
        ("approval", "approve_request"),
        ("reports", "generate_report"),
        ("ocr", "invoice_confirmed_value_promotion"),
        ("bank_statement", "bank_statement_intake"),
    ]

    for module_hint, operation in cases:
        decision = should_require_regression_verifier(
            module_hint=module_hint,
            operation=operation,
        )
        assert decision.required is True
        assert decision.reason_code


def test_provider_factory_selects_module_specific_chat_providers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """classification / approval verifier provider 有独立类型，generic 只做兜底。"""

    from keeya_api.application.verifier.config import VerifierProviderConfig
    from keeya_api.application.verifier.providers.generic_chat import (
        GenericChatModelVerifierProvider,
    )

    config = VerifierProviderConfig(
        enabled=True,
        provider_name="anthropic_messages",
        model="verifier-model",
        model_family="verifier-family",
        api_key="test-key",
        base_url="https://verifier.test",
        timeout_seconds=1.0,
        max_tokens=128,
        prompt_id="verification.test",
        prompt_version="v1",
        output_schema_version="schema.v1",
    )

    assert isinstance(
        build_verifier_provider_from_config(
            config,
            module_hint="classification",
            operation="update_classification",
        ),
        ClassificationChatVerifierProvider,
    )
    assert isinstance(
        build_verifier_provider_from_config(
            config,
            module_hint="approval",
            operation="approve_request",
        ),
        ApprovalChatVerifierProvider,
    )
    assert isinstance(
        build_verifier_provider_from_config(
            config,
            module_hint="reports",
            operation="generate_report",
        ),
        ReportingChatVerifierProvider,
    )
    assert isinstance(
        build_verifier_provider_from_config(config, module_hint="ocr"),
        GenericChatModelVerifierProvider,
    )


def test_sync_gate_maps_degraded_to_warn_without_new_enum() -> None:
    """provider degraded 只能表现为 WARN + extra，不得制造 degraded verification_status。"""

    decision = evaluate_sync_verifier_gate(
        module_hint="bank_statement",
        operation="bank_statement_intake",
        provider_error_code="verifier_provider_timeout",
        reason_codes=("bank_statement_checker_passed",),
    )

    assert decision.allow_write is False
    assert decision.verification_status is VerificationStatus.WARN
    assert decision.reason_codes == ("verifier_provider_timeout",)
    assert decision.degraded is True
    assert decision.provider_error_code == "verifier_provider_timeout"
    assert decision.human_review_required is True
    assert decision.evidence["verdict"] == "WARN"


def test_sync_gate_without_configured_provider_degrades_instead_of_passing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """默认未配置 provider 时，真实写点不能被合成为 PASS 放行。"""

    monkeypatch.delenv("KEEYA_VERIFIER_ENABLED", raising=False)
    monkeypatch.delenv("KEEYA_VERIFIER_API_KEY", raising=False)

    decision = evaluate_sync_verifier_gate(
        module_hint="classification",
        operation="update_classification",
        reason_codes=("manual_classification_verifier_gate",),
    )

    assert decision.allow_write is False
    assert decision.verification_status is VerificationStatus.WARN
    assert decision.degraded is True
    assert decision.provider_error_code == "verifier_unavailable"
    assert decision.evidence["verdict"] == "WARN"


def test_sync_gate_invokes_provider_and_blocks_fail_verdict() -> None:
    """生产 gate 启用 verifier provider 后，provider FAIL 必须阻断写入。"""

    provider = _CapturingProvider(
        {
            "status": "FAIL",
            "reason_code": "verifier_write_risk_detected",
            "summary": "Verifier rejected the high-risk write.",
            "suggested_action": "human_review",
            "conflict_detected": True,
            "evidence_refs": ["source_evidence.prompt_id"],
        }
    )

    decision = evaluate_sync_verifier_gate(
        module_hint="classification",
        operation="update_classification",
        prompt_id="reconciliation.update_classification",
        prompt_version="2026-04-19.v1",
        runtime_context={
            "company_id": "company_demo",
            "source_channel": "desktop",
            "business_ref_type": "transaction",
            "business_ref_id": "txn_1",
        },
        orchestrator=VerifierAgentOrchestrator(
            profile=_profile(),
            provider=provider,
        ),
    )

    assert len(provider.calls) == 1
    assert decision.allow_write is False
    assert decision.verification_status is VerificationStatus.FAIL
    assert decision.reason_codes == ("verifier_write_risk_detected",)
    assert decision.evidence["trigger_reason_code"] == (
        "classification_writeback_requires_verifier"
    )
    assert decision.evidence["provider_error_code"] is None
    assert any(
        str(link).startswith("verifier_evidence:")
        for link in decision.evidence["evidence_links"]
    )


def test_sync_gate_exposes_sanitized_bank_statement_runtime_summary_to_provider() -> None:
    """银行流水 verifier evidence 只暴露低敏摘要，不能把交易描述或原文侧路发给模型。"""

    provider = _CapturingProvider(
        {
            "status": "PASS",
            "reason_code": "bank_statement_verifier_gate",
            "summary": "Bank statement write gate can continue.",
            "suggested_action": "allow_continuation",
            "conflict_detected": False,
            "evidence_refs": ["source_evidence.runtime_context_summary.row_count"],
        }
    )

    decision = evaluate_sync_verifier_gate(
        module_hint="bank_statement",
        operation="bank_statement_intake",
        prompt_id="ocr.parse_bank_statement",
        verdict=VerificationStatus.PASS,
        reason_codes=("bank_statement_verifier_gate",),
        runtime_context={
            "company_id": "company_demo",
            "job_id": "job_bank_1",
            "source_file_id": "source_file_1",
            "candidate_row_count": 9,
            "period_start": "2020-01-01",
            "period_end": "2020-01-31",
            "total_debit": "70.39",
            "total_credit": "70.00",
            "formal_result_target": "transactions",
            "downstream_intent": ["classification", "reconciliation"],
            "transaction_descriptions": ["salary", "card payment"],
            "file_text": "raw bank statement text must not leak",
        },
        orchestrator=VerifierAgentOrchestrator(
            profile=_profile(),
            provider=provider,
        ),
    )

    assert decision.allow_write is True
    assert len(provider.calls) == 1
    evidence = provider.calls[0][1]
    runtime_summary = evidence.source_evidence["runtime_context_summary"]
    assert runtime_summary == {
        "operation": "bank_statement_intake",
        "candidate_row_count": 9,
        "period_start": "2020-01-01",
        "period_end": "2020-01-31",
        "total_debit": "70.39",
        "total_credit": "70.00",
        "formal_result_target": "transactions",
        "downstream_intent": ["classification", "reconciliation"],
    }
    evidence_text = json.dumps(evidence.snapshot(), ensure_ascii=False, sort_keys=True)
    assert "salary" not in evidence_text
    assert "raw bank statement text must not leak" not in evidence_text


def test_orchestrator_run_regression_returns_structured_pass_warn_fail_results() -> None:
    """
    测试说明：
    测试场景标识：
    test_orchestrator_run_regression_returns_structured_pass_warn_fail_results
    主动回归入口必须接收 module_hint/prompt_ref/tool_result/runtime_context，并输出
    PASS/WARN/FAIL 结构化 evidence；它不读聊天历史，也不写业务表。
    """
    orchestrator = VerifierAgentOrchestrator(profile=_profile(), provider=None)

    passed = orchestrator.run_regression(
        module_hint="reconciliation",
        prompt_ref={"prompt_id": "reconciliation.update_classification"},
        tool_result={
            "operation": "update_classification",
            "verdict": "PASS",
            "reason_codes": ["checker_passed"],
            "evidence_links": ["transaction:txn_1"],
        },
        runtime_context={"company_id": "company_demo"},
    )
    warned = orchestrator.run_regression(
        module_hint="approval",
        prompt_ref={"prompt_id": "approval.owner_team_bot_decision"},
        tool_result={"operation": "approve_request"},
        runtime_context={"company_id": "company_demo"},
    )
    failed = orchestrator.run_regression(
        module_hint="reporting",
        prompt_ref={"prompt_id": "reporting.generate_report"},
        tool_result={
            "operation": "generate_report",
            "verdict": "FAIL",
            "reason_codes": ["report_artifact_missing"],
            "required_action_type": "human_review",
            "evidence_links": ["report:job_1"],
        },
        runtime_context={"company_id": "company_demo"},
    )

    assert passed.verdict is VerificationStatus.PASS
    assert passed.reason_codes == ("checker_passed",)
    assert passed.required_action_type is None
    assert passed.evidence_links == ("transaction:txn_1",)

    assert warned.verdict is VerificationStatus.WARN
    assert warned.reason_codes == ("verifier_evidence_incomplete",)
    assert warned.required_action_type == "human_review"
    assert warned.evidence_links == ("prompt:approval.owner_team_bot_decision",)

    assert failed.verdict is VerificationStatus.FAIL
    assert failed.reason_codes == ("report_artifact_missing",)
    assert failed.required_action_type == "human_review"
    assert failed.evidence_links == ("report:job_1",)


def test_orchestrator_invokes_provider_and_validates_structured_output() -> None:
    """
    测试说明：
    测试场景标识：
    test_orchestrator_invokes_provider_and_validates_structured_output
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    provider = _CapturingProvider(
        {
            "status": "FAIL",
            "reason_code": "verifier_amount_conflict_confirmed",
            "summary": "Verifier confirmed that the OCR amount fields conflict.",
            "suggested_action": "finance_review",
            "conflict_detected": True,
            "evidence_refs": ["extracted_fields.amount_ttc"],
        }
    )

    run = VerifierAgentOrchestrator(profile=_profile(), provider=provider).run(_evidence())

    assert len(provider.calls) == 1
    assert run.required is True
    assert run.trigger_reason_code == "ocr_amount_ambiguity"
    result = _require_verifier_result(run)
    assert result.status is VerificationStatus.FAIL
    assert result.reason_code == "verifier_amount_conflict_confirmed"
    assert result.evidence_refs == ("extracted_fields.amount_ttc",)


def test_orchestrator_skips_provider_when_model_family_is_not_independent() -> None:
    """
    测试说明：
    测试场景标识：
    test_orchestrator_skips_provider_when_model_family_is_not_independent
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    provider = _CapturingProvider(
        {
            "status": "FAIL",
            "reason_code": "must_not_be_used",
            "summary": "This provider output should not be called.",
            "suggested_action": "finance_review",
            "conflict_detected": False,
            "evidence_refs": [],
        }
    )

    run = VerifierAgentOrchestrator(
        profile=_profile(model_family="gemini"),
        provider=provider,
    ).run(_evidence(primary_model_family="gemini"))

    assert provider.calls == []
    result = _require_verifier_result(run)
    assert result.status is VerificationStatus.WARN
    assert result.reason_code == "verifier_model_not_independent"
    assert result.suggested_action == "human_review"
    assert result.provider_error_code == "verifier_model_not_independent"


def test_orchestrator_converges_invalid_provider_schema_to_conservative_warn() -> None:
    """
    测试说明：
    测试场景标识：
    test_orchestrator_converges_invalid_provider_schema_to_conservative_warn
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    provider = _CapturingProvider(
        {
            "status": "MAYBE",
            "reason_code": "",
            "summary": "",
            "suggested_action": "finance_review",
            "conflict_detected": False,
            "evidence_refs": [],
        }
    )

    run = VerifierAgentOrchestrator(profile=_profile(), provider=provider).run(_evidence())

    assert len(provider.calls) == 1
    result = _require_verifier_result(run)
    assert result.status is VerificationStatus.WARN
    assert result.reason_code == "verifier_schema_invalid"
    assert result.suggested_action == "human_review"
    assert result.provider_error_code == "verifier_schema_invalid"


def test_orchestrator_converges_provider_timeout_to_conservative_warn() -> None:
    """
    测试说明：
    测试场景标识：
    test_orchestrator_converges_provider_timeout_to_conservative_warn
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    run = VerifierAgentOrchestrator(profile=_profile(), provider=_RaisingProvider()).run(
        _evidence()
    )

    result = _require_verifier_result(run)
    assert result.status is VerificationStatus.WARN
    assert result.reason_code == "verifier_provider_timeout"
    assert result.provider_error_code == "verifier_provider_timeout"
    assert result.suggested_action == "human_review"


def test_orchestrator_records_provider_metadata_on_valid_output() -> None:
    """
    测试说明：
    测试场景标识：
    test_orchestrator_records_provider_metadata_on_valid_output
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    provider = _CapturingProvider(
        {
            "status": "WARN",
            "reason_code": "verifier_finance_review_required",
            "summary": "Verifier requires finance review.",
            "suggested_action": "finance_review",
            "conflict_detected": True,
            "evidence_refs": ["source_evidence.checker"],
            "_provider_metadata": {
                "latency_ms": 321,
                "token_in": 1200,
                "token_out": 98,
                "provider_error_code": None,
            },
        }
    )

    run = VerifierAgentOrchestrator(profile=_profile(), provider=provider).run(_evidence())

    assert run.primary_model_family_unknown is False
    result = _require_verifier_result(run)
    assert result.status is VerificationStatus.WARN
    assert result.latency_ms == 321
    assert result.token_in == 1200
    assert result.token_out == 98
    assert result.provider_error_code is None


def test_orchestrator_marks_unknown_primary_model_family_without_blocking_provider() -> None:
    """
    测试说明：
    测试场景标识：
    test_orchestrator_marks_unknown_primary_model_family_without_blocking_provider
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    provider = _CapturingProvider(
        {
            "status": "FAIL",
            "reason_code": "verifier_amount_conflict_confirmed",
            "summary": "Verifier confirmed the amount conflict.",
            "suggested_action": "finance_review",
            "conflict_detected": True,
            "evidence_refs": ["extracted_fields.amount_ttc"],
        }
    )

    run = VerifierAgentOrchestrator(profile=_profile(), provider=provider).run(
        _evidence(primary_model_family=None)
    )

    assert len(provider.calls) == 1
    assert run.primary_model_family_unknown is True
    assert _require_verifier_result(run).status is VerificationStatus.FAIL


def test_conflict_resolution_never_downgrades_deterministic_checker_fail() -> None:
    """
    测试说明：
    测试场景标识：
    test_conflict_resolution_never_downgrades_deterministic_checker_fail
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    verifier_result = VerifierAgentResult(
        profile_name="ocr_high_risk_v1",
        provider_name="fake",
        model="claude-3-5-sonnet-verifier",
        model_family="claude",
        prompt_id="verification.ocr_high_risk",
        prompt_version="2026-04-16.v1",
        output_schema_version="verifier_agent_result.v1",
        status=VerificationStatus.PASS,
        reason_code="verifier_amounts_look_consistent",
        summary="Verifier did not find an amount conflict.",
        suggested_action="none",
        conflict_detected=False,
        evidence_refs=("extracted_fields.amount_ttc",),
        raw_output={"status": "PASS", "reason_code": "verifier_amounts_look_consistent"},
    )

    resolution = resolve_verifier_conflict(
        checker_status=VerificationStatus.FAIL,
        checker_reason_codes=("amount_triangle_failed",),
        checker_summary="OCR amount triangle failed",
        checker_required_action_type="upload_missing_file",
        checker_failure_type="amount_triangle_mismatch",
        verifier_result=verifier_result,
    )

    assert resolution.final_status is VerificationStatus.FAIL
    assert resolution.final_required_action_type == "upload_missing_file"
    assert resolution.persisted_verifier_result.status is VerificationStatus.FAIL
    assert (
        resolution.persisted_verifier_result.reason_code
        == "verifier_conflict:deterministic_checker_more_severe"
    )
    assert "amount_triangle_failed" in resolution.final_reason_codes


def test_verifier_provider_config_disabled_builds_no_provider() -> None:
    """
    测试说明：
    测试场景标识：
    test_verifier_provider_config_disabled_builds_no_provider
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    config = load_verifier_provider_config(
        {
            "VERIFIER_PROVIDER_MODE": "fake",
            "KEEYA_VERIFIER_ENABLED": "false",
            "KEEYA_VERIFIER_PROVIDER": "anthropic_messages",
            "KEEYA_VERIFIER_MODEL": "claude-sonnet-4-5",
            "KEEYA_VERIFIER_API_KEY": "should-not-be-used",
        }
    )

    profile = build_verifier_profile_from_config(config)
    provider = build_verifier_provider_from_config(config)

    assert config.enabled is False
    assert profile.provider_name == "anthropic_messages"
    assert provider is None


def test_verifier_provider_config_requires_api_key_before_building_provider() -> None:
    """
    测试说明：
    测试场景标识：
    test_verifier_provider_config_requires_api_key_before_building_provider
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    config = load_verifier_provider_config(
        {
            "VERIFIER_PROVIDER_MODE": "live",
            "KEEYA_VERIFIER_ENABLED": "true",
            "KEEYA_VERIFIER_PROVIDER": "anthropic_messages",
            "KEEYA_VERIFIER_MODEL": "claude-sonnet-4-5",
            "KEEYA_VERIFIER_MODEL_FAMILY": "claude",
        }
    )

    provider = build_verifier_provider_from_config(config)

    assert config.enabled is True
    assert provider is None


def test_verifier_factory_env_config_drives_anthropic_request_and_metadata() -> None:
    """Verifier factory 必须只从 KEEYA_VERIFIER_* 取模型、key 与 base URL。"""

    import httpx

    captured: dict[str, object] = {}

    def fake_send(
        self: httpx.Client,
        request: httpx.Request,
        **kwargs: object,
    ) -> httpx.Response:
        if request.url.host == "api.verifier-env.test":
            captured["url"] = str(request.url)
            captured["headers"] = dict(request.headers)
            captured["body"] = json.loads(request.content.decode("utf-8"))
            return httpx.Response(
                200,
                json={
                    "id": "msg_verifier_env_1",
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(
                                {
                                    "status": "WARN",
                                    "reason_code": "verifier_finance_review_required",
                                    "summary": "Finance review remains required.",
                                    "suggested_action": "finance_review",
                                    "conflict_detected": True,
                                    "evidence_refs": ["checker.reason_codes"],
                                }
                            ),
                        }
                    ],
                    "usage": {"input_tokens": 222, "output_tokens": 33},
                },
                request=request,
            )
        raise AssertionError(f"unexpected external HTTP request: {request.url}")

    config = load_verifier_provider_config(
        {
            "VERIFIER_PROVIDER_MODE": "live",
            "KEEYA_VERIFIER_ENABLED": "true",
            "KEEYA_VERIFIER_PROVIDER": "anthropic_messages",
            "KEEYA_VERIFIER_MODEL": "claude-verifier-env",
            "KEEYA_VERIFIER_MODEL_FAMILY": "claude",
            "KEEYA_VERIFIER_PROMPT_ID": "verification.ocr_high_risk",
            "KEEYA_VERIFIER_PROMPT_VERSION": "2026-04-18.v1",
            "KEEYA_VERIFIER_SCHEMA_VERSION": "verifier_agent_result.v1",
            "KEEYA_VERIFIER_TIMEOUT_SECONDS": "4",
            "KEEYA_VERIFIER_MAX_TOKENS": "512",
            "KEEYA_VERIFIER_API_KEY": "verifier-env-key",
            "KEEYA_VERIFIER_BASE_URL": "https://api.verifier-env.test",
            "KEEYA_AGENT_MODEL": "claude-main-agent",
            "KEEYA_AGENT_API_KEY": "main-agent-key",
            "OCR_PROVIDER": "gemini",
            "GEMINI_API_KEY": "gemini-key",
        }
    )
    profile = build_verifier_profile_from_config(config)
    provider = build_verifier_provider_from_config(config)
    assert provider is not None

    import pytest

    with pytest.MonkeyPatch.context() as patcher:
        patcher.setattr(httpx.Client, "send", fake_send)
        output = provider.run_agent(profile=profile, evidence=_evidence())

    assert captured["url"] == "https://api.verifier-env.test/v1/messages"
    headers = captured["headers"]
    assert isinstance(headers, Mapping)
    assert headers["x-api-key"] == "verifier-env-key"
    body = captured["body"]
    assert isinstance(body, Mapping)
    assert body["model"] == "claude-verifier-env"
    assert body["max_tokens"] == 512
    metadata = output["_provider_metadata"]
    assert isinstance(metadata, Mapping)
    assert metadata["response_id"] == "msg_verifier_env_1"
    assert metadata["token_in"] == 222
    assert metadata["token_out"] == 33
    assert metadata["provider_error_code"] is None


def test_generic_chat_provider_calls_anthropic_messages_api_with_structured_prompt(
    monkeypatch,
    caplog,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_generic_chat_provider_calls_anthropic_messages_api_with_structured_prompt
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    import httpx

    from keeya_api.application.verifier.providers.generic_chat import (
        GenericChatModelVerifierProvider,
    )

    captured: dict[str, object] = {}
    monkeypatch.setenv("KEEYA_LLM_DEBUG_LOGGING", "true")
    caplog.set_level("INFO", logger="keeya.llm_debug")

    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "id": "msg_test_1",
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(
                            {
                                "status": "FAIL",
                                "reason_code": "verifier_amount_conflict_confirmed",
                                "summary": "Verifier confirmed the amount conflict.",
                                "suggested_action": "finance_review",
                                "conflict_detected": True,
                                "evidence_refs": ["extracted_fields.amount_ttc"],
                            }
                        ),
                    }
                ],
                "usage": {"input_tokens": 111, "output_tokens": 22},
            },
        )

    transport = httpx.MockTransport(handler)
    provider = GenericChatModelVerifierProvider(
        api_key="test-key",
        base_url="https://api.anthropic.test",
        timeout_seconds=3.5,
        max_tokens=700,
        http_client_factory=lambda timeout_seconds: httpx.Client(
            transport=transport,
            timeout=timeout_seconds,
        ),
    )

    output = provider.run_agent(profile=_profile(), evidence=_evidence())

    assert captured["method"] == "POST"
    assert captured["url"] == "https://api.anthropic.test/v1/messages"
    headers = captured["headers"]
    assert isinstance(headers, Mapping)
    assert headers["x-api-key"] == "test-key"
    assert headers["anthropic-version"] == "2023-06-01"
    body = captured["body"]
    assert isinstance(body, dict)
    assert body["model"] == "claude-3-5-sonnet-verifier"
    assert body["max_tokens"] == 700
    assert "Return exactly one JSON object" in str(body["system"])
    assert "ingestion write decision" in str(body["system"])
    assert "Do not claim OCR extraction" in str(body["system"])
    assert "Keeya OCR results" not in str(body["system"])
    assert "OCR amount triangle failed" in str(body["messages"])
    assert output["status"] == "FAIL"
    metadata = output["_provider_metadata"]
    assert isinstance(metadata, Mapping)
    assert metadata["token_in"] == 111
    assert metadata["token_out"] == 22
    assert isinstance(metadata["latency_ms"], int)
    llm_events = [
        record.args[0]
        for record in caplog.records
        if record.name == "keeya.llm_debug" and record.args
    ]
    assert [event["event_type"] for event in llm_events] == ["llm.request", "llm.response"]
    assert llm_events[0]["call_site"] == "verifier.ocr_high_risk"
    assert llm_events[0]["provider"] == "anthropic_messages"
    assert llm_events[0]["model"] == "claude-3-5-sonnet-verifier"
    assert "OCR amount triangle failed" in str(llm_events[0]["request"])
    assert "verifier_amount_conflict_confirmed" in str(llm_events[1]["response"])
    assert "test-key" not in str(llm_events)


def test_generic_chat_provider_http_failure_has_machine_readable_error_code() -> None:
    """
    测试说明：
    测试场景标识：
    test_generic_chat_provider_http_failure_has_machine_readable_error_code
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    import httpx
    import pytest

    from keeya_api.application.verifier.providers.base import VerifierProviderError
    from keeya_api.application.verifier.providers.generic_chat import (
        GenericChatModelVerifierProvider,
    )

    transport = httpx.MockTransport(
        lambda _request: httpx.Response(429, json={"error": {"message": "rate limited"}})
    )
    provider = GenericChatModelVerifierProvider(
        api_key="test-key",
        base_url="https://api.anthropic.test",
        timeout_seconds=3.5,
        max_tokens=700,
        http_client_factory=lambda timeout_seconds: httpx.Client(
            transport=transport,
            timeout=timeout_seconds,
        ),
    )

    with pytest.raises(VerifierProviderError) as exc_info:
        provider.run_agent(profile=_profile(), evidence=_evidence())

    assert exc_info.value.error_code == "verifier_provider_http_429"


def test_generic_chat_provider_rejects_non_json_model_text() -> None:
    """
    测试说明：
    测试场景标识：
    test_generic_chat_provider_rejects_non_json_model_text
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    import httpx
    import pytest

    from keeya_api.application.verifier.providers.base import VerifierProviderError
    from keeya_api.application.verifier.providers.generic_chat import (
        GenericChatModelVerifierProvider,
    )

    transport = httpx.MockTransport(
        lambda _request: httpx.Response(
            200,
            json={
                "content": [{"type": "text", "text": "not-json"}],
                "usage": {"input_tokens": 10, "output_tokens": 4},
            },
        )
    )
    provider = GenericChatModelVerifierProvider(
        api_key="test-key",
        base_url="https://api.anthropic.test",
        timeout_seconds=3.5,
        max_tokens=700,
        http_client_factory=lambda timeout_seconds: httpx.Client(
            transport=transport,
            timeout=timeout_seconds,
        ),
    )

    with pytest.raises(VerifierProviderError) as exc_info:
        provider.run_agent(profile=_profile(), evidence=_evidence())

    assert exc_info.value.error_code == "verifier_provider_invalid_json"


def test_generic_chat_provider_accepts_single_json_object_wrapped_in_markdown_fence() -> None:
    """Verifier 模型偶尔会把唯一 JSON 对象包在 Markdown fence 中，adapter 应稳定解包。"""

    import httpx

    from keeya_api.application.verifier.providers.generic_chat import (
        GenericChatModelVerifierProvider,
    )

    transport = httpx.MockTransport(
        lambda _request: httpx.Response(
            200,
            json={
                "id": "msg_fenced_json_1",
                "content": [
                    {
                        "type": "text",
                        "text": (
                            "```json\n"
                            "{\n"
                            '  "status": "PASS",\n'
                            '  "reason_code": "bank_statement_verifier_gate",\n'
                            '  "summary": "Bank statement intake may continue.",\n'
                            '  "suggested_action": "ALLOW_CONTINUE",\n'
                            '  "conflict_detected": false,\n'
                            '  "evidence_refs": ["checker_status: PASS"]\n'
                            "}\n"
                            "```"
                        ),
                    }
                ],
                "usage": {"input_tokens": 10, "output_tokens": 40},
            },
        )
    )
    provider = GenericChatModelVerifierProvider(
        api_key="test-key",
        base_url="https://api.anthropic.test",
        timeout_seconds=3.5,
        max_tokens=700,
        http_client_factory=lambda timeout_seconds: httpx.Client(
            transport=transport,
            timeout=timeout_seconds,
        ),
    )

    output = provider.run_agent(profile=_profile(), evidence=_evidence())

    assert output["status"] == "PASS"
    assert output["reason_code"] == "bank_statement_verifier_gate"
