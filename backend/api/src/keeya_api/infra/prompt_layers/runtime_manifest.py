from __future__ import annotations

import json
from pathlib import Path

from keeya_contracts.prompts import PromptManifestContract


def load_prompt_manifest(manifest_path: Path) -> PromptManifestContract:
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    # 中文注释：非 OCR manifest 允许附加 layer_refs 治理 metadata；正式
    # prompt contract 仍只消费 prompts，避免治理字段外溢成业务契约。
    return PromptManifestContract.model_validate({"prompts": payload.get("prompts")})


def supported_contexts(manifest_path: Path) -> tuple[str, ...]:
    try:
        return supported_contexts_for_manifest(load_prompt_manifest(manifest_path))
    except Exception:
        return ()


def supported_contexts_for_manifest(
    manifest: PromptManifestContract,
) -> tuple[str, ...]:
    contexts: set[str] = set()
    for prompt in manifest.prompts:
        for context in prompt.supported_contexts:
            contexts.add(f"{context.role}:{context.channel.value}")
    return tuple(sorted(contexts))
