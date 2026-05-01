from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass

from .config import DEFAULT_VERIFIER_PROVIDER_MODE, SUPPORTED_VERIFIER_PROVIDER_MODES

logger = logging.getLogger(__name__)

LEGACY_VERIFIER_ENABLED_KEY = "KEEYA_VERIFIER_ENABLED"
VERIFIER_PROVIDER_MODE_KEY = "VERIFIER_PROVIDER_MODE"
PRODUCTION_ENV_KEY = "ENV"
VERIFIER_CONFIG_MISMATCH_REASON_CODE = "verifier_config_mismatch"
LEGACY_KEY_IGNORED_WARNING_CODE = "verifier_config_legacy_key_ignored"
LEGACY_KEY_RECOMMENDATION = (
    "remove KEEYA_VERIFIER_ENABLED; use VERIFIER_PROVIDER_MODE=live or "
    "VERIFIER_PROVIDER_MODE=fake"
)


class VerifierConfigMismatchError(RuntimeError):
    """产线 verifier 配置不一致时的 fail-fast 错误。"""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.reason_code = VERIFIER_CONFIG_MISMATCH_REASON_CODE


@dataclass(frozen=True, slots=True)
class VerifierConfigWarning:
    code: str
    message: str
    recommendation: str


@dataclass(frozen=True, slots=True)
class VerifierConfigDiagnostics:
    provider_mode: str
    enabled: bool
    legacy_keys_present: tuple[str, ...]
    warnings: tuple[VerifierConfigWarning, ...]
    production_profile: bool


def build_verifier_config_diagnostics(
    env: Mapping[str, str],
    *,
    fail_on_production_mismatch: bool = True,
) -> VerifierConfigDiagnostics:
    """解析 verifier 开关并生成低敏诊断信息。

    AI 编辑注释：本函数是 legacy `KEEYA_VERIFIER_ENABLED` 与新
    `VERIFIER_PROVIDER_MODE` 的唯一语义收敛点。它只返回 key 是否存在、
    mode 和建议，不返回 env value、API key、DB URL 或 provider raw output；
    这样 health/log 可以安全消费同一结构，不会把诊断面变成 secret 泄漏面。
    """

    provider_mode = _provider_mode(env.get(VERIFIER_PROVIDER_MODE_KEY))
    legacy_value = _optional_text(env.get(LEGACY_VERIFIER_ENABLED_KEY))
    legacy_keys_present = (
        (LEGACY_VERIFIER_ENABLED_KEY,) if legacy_value is not None else ()
    )
    production_profile = _is_production_profile(env)
    warnings = _legacy_warnings(
        legacy_value=legacy_value,
        provider_mode=provider_mode,
    )
    if production_profile and warnings and fail_on_production_mismatch:
        raise VerifierConfigMismatchError(
            f"{VERIFIER_CONFIG_MISMATCH_REASON_CODE}: verifier legacy key does "
            "not match VERIFIER_PROVIDER_MODE"
        )
    return VerifierConfigDiagnostics(
        provider_mode=provider_mode,
        enabled=provider_mode == "live",
        legacy_keys_present=legacy_keys_present,
        warnings=warnings,
        production_profile=production_profile,
    )


def emit_verifier_config_warnings(diagnostics: VerifierConfigDiagnostics) -> None:
    """把配置诊断写入结构化 warning 日志。"""

    for warning in diagnostics.warnings:
        # AI 编辑注释：日志字段只包含 warning code、解析后的 mode 和推荐修复动作。
        # legacy 原始值和 provider key 不进入日志，避免本地 smoke 或生产日志
        # 把 `.env` 中的密钥暴露给诊断系统。
        logger.warning(
            "%s recommendation=%s",
            warning.code,
            warning.recommendation,
            extra={
                "event": warning.code,
                "provider_mode": diagnostics.provider_mode,
                "enabled": diagnostics.enabled,
                "legacy_keys_present": list(diagnostics.legacy_keys_present),
                "recommendation": warning.recommendation,
            },
        )


def verifier_config_diagnostics_to_dict(
    diagnostics: VerifierConfigDiagnostics,
) -> dict[str, object]:
    """序列化给 health endpoint，保持字段存在且低敏。"""

    return {
        "provider_mode": diagnostics.provider_mode,
        "enabled": diagnostics.enabled,
        "legacy_keys_present": list(diagnostics.legacy_keys_present),
        "warnings": [
            {
                "code": warning.code,
                "message": warning.message,
                "recommendation": warning.recommendation,
            }
            for warning in diagnostics.warnings
        ],
        "production_profile": diagnostics.production_profile,
    }


def _legacy_warnings(
    *,
    legacy_value: str | None,
    provider_mode: str,
) -> tuple[VerifierConfigWarning, ...]:
    if legacy_value is None:
        return ()
    legacy_enabled = _bool_env(legacy_value)
    mismatch = (legacy_enabled and provider_mode != "live") or (
        not legacy_enabled and provider_mode == "live"
    )
    if not mismatch:
        return ()
    if legacy_enabled:
        message = (
            "KEEYA_VERIFIER_ENABLED=true is ignored unless "
            "VERIFIER_PROVIDER_MODE=live is set"
        )
    else:
        message = (
            "KEEYA_VERIFIER_ENABLED=false is ignored because "
            "VERIFIER_PROVIDER_MODE=live enables the live provider"
        )
    return (
        VerifierConfigWarning(
            code=LEGACY_KEY_IGNORED_WARNING_CODE,
            message=message,
            recommendation=LEGACY_KEY_RECOMMENDATION,
        ),
    )


def _provider_mode(value: str | None) -> str:
    normalized = _optional_text(value)
    if normalized is None:
        return DEFAULT_VERIFIER_PROVIDER_MODE
    lowered = normalized.casefold()
    if lowered in SUPPORTED_VERIFIER_PROVIDER_MODES:
        return lowered
    return DEFAULT_VERIFIER_PROVIDER_MODE


def _is_production_profile(env: Mapping[str, str]) -> bool:
    return _optional_text(env.get(PRODUCTION_ENV_KEY)) == "production"


def _bool_env(value: str) -> bool:
    return value.strip().casefold() in {"1", "true", "yes", "y", "on"}


def _optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None
