from __future__ import annotations

import json
from pathlib import Path

import pytest

from keeya_api.application.verifier.live_evidence import (
    REQUIRED_VERIFIER_LIVE_EVIDENCE_FIELDS,
    build_verifier_live_evidence_samples,
    load_verifier_live_evidence_cache,
    run_verifier_live_evidence_samples,
)


def test_live_provider_evidence_plan_has_three_samples_per_provider() -> None:
    """live evidence 计划必须覆盖 4 个 provider x 3 样本，且每类至少含 PASS/FAIL。"""

    samples = build_verifier_live_evidence_samples()

    assert len(samples) == 12
    providers = {sample.provider_name for sample in samples}
    assert providers == {
        "approval_chat",
        "classification_chat",
        "generic_chat",
        "reporting_chat",
    }
    for provider_name in providers:
        verdicts = {
            sample.expected_verdict
            for sample in samples
            if sample.provider_name == provider_name
        }
        assert {"PASS", "FAIL"} <= verdicts


def test_live_provider_evidence_missing_credentials_is_structured_deferral(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """没有 API key 时 live runner 必须写结构化 deferral，不得异常崩溃或伪造 PASS。"""

    monkeypatch.delenv("KEEYA_VERIFIER_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    output_path = tmp_path / "verifier-live-evidence.json"

    records = run_verifier_live_evidence_samples(
        output_path=output_path,
        env={
            "VERIFIER_PROVIDER_MODE": "live",
            "KEEYA_VERIFIER_PROVIDER": "anthropic_messages",
            "KEEYA_VERIFIER_MODEL": "claude-verifier-live",
        },
    )

    assert output_path.exists()
    persisted = json.loads(output_path.read_text(encoding="utf-8"))
    assert persisted["status"] == "structured_deferral"
    assert persisted["business_result_generated"] is False
    assert persisted["deferral"]["reason_code"] == "missing_live_credentials"
    assert persisted["deferral"]["required_actions"] == [
        "request_provider_api_key",
        "bind_ci_or_local_secret",
        "rerun_verifier_live_evidence_command",
    ]
    assert len(records) == 12
    assert len(persisted["records"]) == 12
    for record in persisted["records"]:
        assert REQUIRED_VERIFIER_LIVE_EVIDENCE_FIELDS <= set(record)
        assert record["verdict"] == "FAIL"
        assert record["reason_code"] == "missing_live_credentials"
        assert record["business_result_generated"] is False
        assert record["job_id"].startswith("verifier-live:")
        assert isinstance(record["request_hash"], str) and len(record["request_hash"]) == 64
        assert isinstance(record["response_hash"], str) and len(record["response_hash"]) == 64
        assert record["latency_ms"] >= 0


@pytest.mark.live
def test_live_provider_evidence_fake_mode_replays_cached_request_hash(
    tmp_path: Path,
) -> None:
    """fake 模式只能命中本地 request_hash cache；live 模式必须忽略 cache 真调用。"""

    output_path = tmp_path / "verifier-live-evidence.json"
    records = run_verifier_live_evidence_samples(
        output_path=output_path,
        env={
            "VERIFIER_PROVIDER_MODE": "live",
            "KEEYA_VERIFIER_PROVIDER": "anthropic_messages",
        },
    )
    cached_by_hash = load_verifier_live_evidence_cache(output_path)
    assert cached_by_hash

    replay_records = run_verifier_live_evidence_samples(
        output_path=tmp_path / "fake-replay.json",
        env={
            "VERIFIER_PROVIDER_MODE": "fake",
            "KEEYA_VERIFIER_PROVIDER": "anthropic_messages",
        },
        cache=cached_by_hash,
    )

    assert [record.request_hash for record in replay_records] == [
        record.request_hash for record in records
    ]
    assert {record.reason_code for record in replay_records} == {"cache_replay"}
