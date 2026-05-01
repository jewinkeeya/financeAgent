from keeya_contracts.base import StrictContractModel
from keeya_domain import Channel


class PromptContextContract(StrictContractModel):
    role: str
    channel: Channel


class PromptManifestEntryContract(StrictContractModel):
    prompt_id: str
    prompt_version: str
    module_hint: str
    purpose: str
    path: str
    supported_role: list[str]
    supported_channel: list[Channel]
    supported_contexts: list[PromptContextContract]


class PromptManifestContract(StrictContractModel):
    prompts: list[PromptManifestEntryContract]


class PromptRuntimeReferenceContract(StrictContractModel):
    prompt_id: str
    prompt_version: str
    prompt_path: str
    module_hint: str | None = None
    role: str | None = None
    channel: Channel | None = None
