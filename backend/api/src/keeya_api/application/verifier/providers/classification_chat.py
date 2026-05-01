from __future__ import annotations

from keeya_api.application.verifier.providers.generic_chat import GenericChatModelVerifierProvider


class ClassificationChatVerifierProvider(GenericChatModelVerifierProvider):
    """Module-specific verifier provider marker for classification writebacks."""

