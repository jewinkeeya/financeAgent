from __future__ import annotations

from dataclasses import dataclass

from keeya_skills.ingestion.invoice_response_normalizer import (
    InvoiceResponseNormalizationError,
)

PROVIDER_DISABLED = "provider_disabled"
PROVIDER_UNAVAILABLE = "provider_unavailable"
PROVIDER_TIMEOUT = "provider_timeout"
PROVIDER_INVALID_JSON = "provider_invalid_json"
PROVIDER_QUOTA = "provider_quota"


@dataclass(frozen=True, slots=True)
class ProviderFailureMapping:
    reason_code: str
    redacted_summary: str | None


def map_exception_to_provider_failure(exc: Exception) -> ProviderFailureMapping:
    if isinstance(exc, InvoiceResponseNormalizationError):
        return ProviderFailureMapping(
            reason_code=PROVIDER_INVALID_JSON,
            redacted_summary=exc.redacted_summary or exc.reason_code,
        )
    if _is_timeout_exception(exc):
        return ProviderFailureMapping(
            reason_code=PROVIDER_TIMEOUT,
            redacted_summary=type(exc).__name__,
        )
    if _is_quota_exception(exc):
        return ProviderFailureMapping(
            reason_code=PROVIDER_QUOTA,
            redacted_summary=type(exc).__name__,
        )
    error_code = getattr(exc, "error_code", None)
    if isinstance(error_code, str) and error_code:
        return ProviderFailureMapping(
            reason_code=_canonical_provider_reason_code(error_code),
            redacted_summary=error_code,
        )
    return ProviderFailureMapping(
        reason_code=PROVIDER_INVALID_JSON,
        redacted_summary=type(exc).__name__,
    )


def _canonical_provider_reason_code(error_code: str) -> str:
    if error_code in {
        PROVIDER_DISABLED,
        PROVIDER_UNAVAILABLE,
        PROVIDER_TIMEOUT,
        PROVIDER_INVALID_JSON,
        PROVIDER_QUOTA,
    }:
        return error_code
    if error_code in {"invalid_json", "invalid_schema"}:
        return PROVIDER_INVALID_JSON
    if "timeout" in error_code:
        return PROVIDER_TIMEOUT
    if any(token in error_code for token in ("quota", "rate", "429")):
        return PROVIDER_QUOTA
    return PROVIDER_INVALID_JSON


def _is_timeout_exception(exc: Exception) -> bool:
    if isinstance(exc, TimeoutError):
        return True
    return any("timeout" in cls.__name__.casefold() for cls in type(exc).mro())


def _is_quota_exception(exc: Exception) -> bool:
    exception_text = f"{type(exc).__name__} {exc}".casefold()
    return any(token in exception_text for token in ("quota", "rate", "429", "resourceexhausted"))
