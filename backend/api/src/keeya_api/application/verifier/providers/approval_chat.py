from __future__ import annotations

from keeya_api.application.verifier.providers.generic_chat import GenericChatModelVerifierProvider


class ApprovalChatVerifierProvider(GenericChatModelVerifierProvider):
    """Module-specific verifier provider marker for approval decisions."""

