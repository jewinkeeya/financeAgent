from __future__ import annotations

from keeya_api.application.verifier.config import (
    VerifierProviderConfig,
    load_verifier_provider_config,
)
from keeya_api.application.verifier.models import VerifierAgentProfile
from keeya_api.application.verifier.providers.approval_chat import (
    ApprovalChatVerifierProvider,
)
from keeya_api.application.verifier.providers.base import VerifierAgentProvider
from keeya_api.application.verifier.providers.classification_chat import (
    ClassificationChatVerifierProvider,
)
from keeya_api.application.verifier.providers.gemini_chat import (
    GeminiChatModelVerifierProvider,
)
from keeya_api.application.verifier.providers.generic_chat import (
    GenericChatModelVerifierProvider,
)
from keeya_api.application.verifier.providers.reporting_chat import (
    ReportingChatVerifierProvider,
)

_SUPPORTED_ANTHROPIC_CHAT_PROVIDERS = {"anthropic_messages", "generic_chat_model"}
_SUPPORTED_GEMINI_CHAT_PROVIDERS = {"gemini", "google_gemini", "gemini_chat"}
_SUPPORTED_GENERIC_CHAT_PROVIDERS = (
    _SUPPORTED_ANTHROPIC_CHAT_PROVIDERS | _SUPPORTED_GEMINI_CHAT_PROVIDERS
)


def build_verifier_profile_from_config(
    config: VerifierProviderConfig,
) -> VerifierAgentProfile:
    # profile 是 Verifier 审计身份，不代表 provider 一定可用。
    # 即使 disabled 或缺 API key，也保留配置中的 provider/model 信息写入
    # unavailable 结果，方便排查是配置关闭还是外部服务失败。
    return VerifierAgentProfile(
        profile_name="ocr_high_risk_v1",
        provider_name=config.provider_name,
        model=config.model,
        model_family=config.model_family,
        prompt_id=config.prompt_id,
        prompt_version=config.prompt_version,
        output_schema_version=config.output_schema_version,
    )


def build_verifier_provider_from_config(
    config: VerifierProviderConfig,
    *,
    module_hint: str | None = None,
    operation: str | None = None,
) -> VerifierAgentProvider | None:
    if not config.enabled or config.api_key is None:
        return None
    if config.provider_name not in _SUPPORTED_GENERIC_CHAT_PROVIDERS:
        return None
    provider_class = _provider_class_for_config(
        provider_name=config.provider_name,
        module_hint=module_hint,
        operation=operation,
    )
    return provider_class(
        api_key=config.api_key,
        base_url=config.base_url,
        timeout_seconds=config.timeout_seconds,
        max_tokens=config.max_tokens,
    )


def build_default_verifier_runtime() -> tuple[VerifierAgentProfile, VerifierAgentProvider | None]:
    config = load_verifier_provider_config()
    return build_verifier_profile_from_config(config), build_verifier_provider_from_config(config)


def _provider_class_for_config(
    *,
    provider_name: str,
    module_hint: str | None,
    operation: str | None,
) -> type[GenericChatModelVerifierProvider] | type[GeminiChatModelVerifierProvider]:
    normalized_provider = provider_name.strip().casefold()
    if normalized_provider in _SUPPORTED_GEMINI_CHAT_PROVIDERS:
        # AI 编辑注释：Gemini 是另一套真实外部 HTTP 协议，不能复用
        # Anthropic module marker subclass；module_hint 仍进入 profile/evidence，
        # 所以不会新增聊天到业务真相源的旁路。
        return GeminiChatModelVerifierProvider
    return _provider_class_for_module(
        module_hint=module_hint,
        operation=operation,
    )


def _provider_class_for_module(
    *,
    module_hint: str | None,
    operation: str | None,
) -> type[GenericChatModelVerifierProvider]:
    # 中文注释：module-specific provider 目前复用 generic chat adapter 的
    # HTTP/schema 逻辑，只在 factory 层保留独立类型，便于后续替换专用 prompt。
    normalized_module = (module_hint or "").strip().lower()
    normalized_operation = (operation or "").strip()
    if normalized_module in {"classification", "reconciliation"} and (
        normalized_operation in {"", "update_classification"}
    ):
        return ClassificationChatVerifierProvider
    if normalized_module in {"approval", "approvals"}:
        return ApprovalChatVerifierProvider
    if normalized_module in {"reporting", "reports"}:
        return ReportingChatVerifierProvider
    return GenericChatModelVerifierProvider
