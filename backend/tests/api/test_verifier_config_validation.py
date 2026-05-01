from __future__ import annotations

import logging

import pytest
from fastapi.testclient import TestClient

from keeya_api.app import create_app
from keeya_api.application.verifier.config import load_verifier_provider_config
from keeya_api.application.verifier.config_validation import (
    VerifierConfigMismatchError,
    build_verifier_config_diagnostics,
)


@pytest.mark.parametrize(
    ("env", "expected_mode", "expected_enabled", "expected_warning_codes"),
    [
        (
            {"KEEYA_VERIFIER_ENABLED": "true"},
            "live",
            True,
            [],
        ),
        (
            {"KEEYA_VERIFIER_ENABLED": "true", "VERIFIER_PROVIDER_MODE": "live"},
            "live",
            True,
            [],
        ),
        (
            {"KEEYA_VERIFIER_ENABLED": "false", "VERIFIER_PROVIDER_MODE": "live"},
            "live",
            True,
            ["verifier_config_legacy_key_ignored"],
        ),
        ({}, "live", True, []),
    ],
)
def test_verifier_config_diagnostics_cover_legacy_mode_combinations(
    env: dict[str, str],
    expected_mode: str,
    expected_enabled: bool,
    expected_warning_codes: list[str],
) -> None:
    """Verifier live 只由 provider mode 控制，legacy key 只提供低敏诊断。"""

    diagnostics = build_verifier_config_diagnostics(env)
    config = load_verifier_provider_config(env)

    assert diagnostics.provider_mode == expected_mode
    assert diagnostics.enabled is expected_enabled
    assert config.provider_mode == expected_mode
    assert config.enabled is expected_enabled
    assert [warning.code for warning in diagnostics.warnings] == expected_warning_codes
    for warning in diagnostics.warnings:
        assert (
            warning.recommendation
            == "remove KEEYA_VERIFIER_ENABLED; use VERIFIER_PROVIDER_MODE=live or "
            "VERIFIER_PROVIDER_MODE=fake"
        )
        assert "secret" not in warning.message.casefold()


def test_verifier_config_mismatch_logs_warning_without_secrets(caplog: pytest.LogCaptureFixture) -> None:
    """启动/首次加载配置时必须暴露 legacy mismatch，但不能泄露 key 值。"""

    caplog.set_level(logging.WARNING)

    load_verifier_provider_config(
        {
            "KEEYA_VERIFIER_ENABLED": "false",
            "VERIFIER_PROVIDER_MODE": "live",
            "KEEYA_VERIFIER_API_KEY": "secret-verifier-key",
        }
    )

    assert "verifier_config_legacy_key_ignored" in caplog.text
    assert "remove KEEYA_VERIFIER_ENABLED" in caplog.text
    assert "secret-verifier-key" not in caplog.text


def test_verifier_config_mismatch_fails_fast_in_production() -> None:
    """产线 profile 下 legacy/mode 不一致必须 fail fast，不能静默 fake。"""

    with pytest.raises(VerifierConfigMismatchError) as exc_info:
        build_verifier_config_diagnostics(
            {"ENV": "production", "KEEYA_VERIFIER_ENABLED": "false"}
        )

    assert exc_info.value.reason_code == "verifier_config_mismatch"


def test_healthz_verifier_config_exposes_low_sensitive_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("KEEYA_VERIFIER_ENABLED", raising=False)
    monkeypatch.delenv("VERIFIER_PROVIDER_MODE", raising=False)
    monkeypatch.setenv("KEEYA_VERIFIER_API_KEY", "secret-verifier-key")

    response = TestClient(create_app()).get("/healthz/verifier-config")

    assert response.status_code == 200
    payload = response.json()
    assert payload["provider_mode"] == "live"
    assert payload["enabled"] is True
    assert payload["legacy_keys_present"] == []
    assert payload["production_profile"] is False
    assert payload["warnings"] == []
    assert "secret-verifier-key" not in str(payload)
