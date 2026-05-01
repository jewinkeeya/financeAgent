from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping

PROMPT_SELECTION_HASH_SCHEMA_VERSION = "prompt_selection_evidence.v1"


def hash_prompt_layers(layers: Mapping[str, str]) -> str:
    # 中文注释：prompt selection evidence 只 hash 已组装的结构化层内容，
    # 并跳过 prompt_body，避免把完整 prompt 正文或业务上下文泄露进证据。
    hash_payload = [
        {"layer_name": layer_name, "content": layer_text}
        for layer_name, layer_text in layers.items()
        if layer_name != "prompt_body"
    ]
    serialized = json.dumps(
        hash_payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    hasher = hashlib.sha256()
    hasher.update(PROMPT_SELECTION_HASH_SCHEMA_VERSION.encode("utf-8"))
    hasher.update(b"\0")
    hasher.update(serialized.encode("utf-8"))
    return "sha256:" + hasher.hexdigest()
