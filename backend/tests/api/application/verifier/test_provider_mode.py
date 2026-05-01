from __future__ import annotations

from keeya_api.application.verifier.config import load_verifier_provider_config
from keeya_api.application.verifier.models import VerifierAgentResult, VerifierAgentRun
from keeya_api.application.verifier.provider_factory import (
    build_verifier_provider_from_config,
)
from keeya_api.application.verifier.providers import base as provider_base
from keeya_api.application.verifier.providers.approval_chat import ApprovalChatVerifierProvider
from keeya_api.application.verifier.providers.gemini_chat import GeminiChatModelVerifierProvider
from keeya_api.application.verifier.sync_gate import evaluate_sync_verifier_gate
from keeya_domain import VerificationStatus


def test_verifier_provider_mode_defaults_to_live_without_api_key() -> None:
    """未设置 provider mode 时默认启用 live 语义，但缺 key 仍不会构建外部 provider。"""

    config = load_verifier_provider_config({})

    assert config.provider_mode == "live"
    assert config.enabled is True
    assert build_verifier_provider_from_config(config) is None


def test_verifier_provider_mode_live_accepts_anthropic_api_key_alias() -> None:
    """live 模式允许通过 ANTHROPIC_API_KEY 本地一键运行 verifier smoke。"""

    config = load_verifier_provider_config(
        {
            "VERIFIER_PROVIDER_MODE": "live",
            "KEEYA_VERIFIER_PROVIDER": "anthropic_messages",
            "KEEYA_VERIFIER_MODEL": "claude-verifier-live",
            "KEEYA_VERIFIER_MODEL_FAMILY": "claude",
            "ANTHROPIC_API_KEY": "anthropic-live-key",
        }
    )
    provider = build_verifier_provider_from_config(
        config,
        module_hint="approval",
        operation="approve_request",
    )

    assert config.provider_mode == "live"
    assert config.enabled is True
    assert config.api_key == "anthropic-live-key"
    assert isinstance(provider, ApprovalChatVerifierProvider)


def test_verifier_provider_mode_live_accepts_gemini_api_key_alias() -> None:
    """Gemini live provider 也必须通过同一 factory 进入真实 HTTP adapter。"""

    config = load_verifier_provider_config(
        {
            "VERIFIER_PROVIDER_MODE": "live",
            "KEEYA_VERIFIER_PROVIDER": "gemini_chat",
            "KEEYA_VERIFIER_MODEL": "gemini-2.5-pro",
            "KEEYA_VERIFIER_MODEL_FAMILY": "gemini",
            "GEMINI_API_KEY": "gemini-live-key",
        }
    )
    provider = build_verifier_provider_from_config(
        config,
        module_hint="reporting",
        operation="report_finalize",
    )

    assert config.provider_mode == "live"
    assert config.enabled is True
    assert config.api_key == "gemini-live-key"
    assert config.base_url == "https://generativelanguage.googleapis.com"
    assert isinstance(provider, GeminiChatModelVerifierProvider)


def test_verifier_provider_mode_fake_ignores_legacy_enabled_flag() -> None:
    """fake 模式下历史 KEEYA_VERIFIER_ENABLED 不能单独触发外部 provider。"""

    config = load_verifier_provider_config(
        {
            "VERIFIER_PROVIDER_MODE": "fake",
            "KEEYA_VERIFIER_ENABLED": "true",
            "KEEYA_VERIFIER_PROVIDER": "anthropic_messages",
            "KEEYA_VERIFIER_API_KEY": "legacy-key",
        }
    )

    assert config.provider_mode == "fake"
    assert config.enabled is False
    assert build_verifier_provider_from_config(config) is None


def test_verifier_live_failure_reason_classes_are_stable() -> None:
    """live smoke 失败分类必须稳定落到 auth/quota/timeout/invalid_response。"""

    assert hasattr(provider_base, "classify_live_provider_failure")
    classify_live_provider_failure = provider_base.classify_live_provider_failure

    assert classify_live_provider_failure("verifier_provider_timeout") == "timeout"
    assert classify_live_provider_failure("verifier_provider_http_429") == "quota_exhausted"
    assert classify_live_provider_failure("verifier_provider_auth_error") == "auth_failed"
    assert (
        classify_live_provider_failure("verifier_provider_response_invalid")
        == "invalid_response"
    )
    assert classify_live_provider_failure("verifier_provider_invalid_json") == "invalid_response"


class _FailingGateOrchestrator:
    def run(self, evidence):
        module_hint, _operation = evidence.job_type.split(".", 1)
        return VerifierAgentRun(
            required=True,
            trigger_reason_code=f"{module_hint}_requires_verifier",
            result=VerifierAgentResult(
                profile_name="test_profile",
                provider_name="test_provider",
                model="test_model",
                model_family="test_family",
                prompt_id="test.prompt",
                prompt_version="2026-04-19.test",
                output_schema_version="test.schema",
                status=VerificationStatus.FAIL,
                reason_code=f"{module_hint}_forced_fail",
                summary="forced fail",
                suggested_action="human_review",
                conflict_detected=True,
                evidence_refs=("test:evidence",),
                raw_output={"status": "fail"},
            ),
            evidence_hash=f"{module_hint}_hash",
        )


def test_sync_gate_blocks_all_five_high_risk_entrypoint_modules_on_fail() -> None:
    """五个高风险入口遇到 verifier FAIL 时必须阻断，不能 WARN 冒充 FAIL。"""

    cases = (
        ("classification", "update_classification"),
        ("approval", "approve_request"),
        ("reporting", "generate_report"),
        ("ocr", "invoice_confirmed_value_promotion"),
        ("bank_statement", "bank_statement_intake"),
    )

    for module_hint, operation in cases:
        decision = evaluate_sync_verifier_gate(
            module_hint=module_hint,
            operation=operation,
            prompt_id=f"{module_hint}.{operation}",
            verdict=VerificationStatus.PASS,
            reason_codes=("seed_pass",),
            orchestrator=_FailingGateOrchestrator(),
        )

        assert decision.allow_write is False
        assert decision.verification_status is VerificationStatus.FAIL
        assert decision.reason_codes == (f"{module_hint}_forced_fail",)
