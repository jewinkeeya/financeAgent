from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Protocol

from keeya_api.application.verifier.models import (
    VerifierAgentProfile,
    VerifierEvidenceBundle,
)


class VerifierProviderError(RuntimeError):
    def __init__(self, error_code: str, message: str) -> None:
        # provider 错误必须带机器可读 code，orchestrator 才能把
        # 外部模型失败稳定收口到审计字段，而不是依赖异常文本做恢复判断。
        super().__init__(message)
        self.error_code = error_code


_JSON_FENCE_RE = re.compile(
    r"\A```[ \t]*(?:json)?[ \t]*\r?\n(?P<body>.*?)(?:\r?\n)?```[ \t]*\Z",
    re.IGNORECASE | re.DOTALL,
)


def parse_verifier_json_object_text(raw_text: str) -> Mapping[str, object]:
    """Parse the verifier model text into the single JSON object required by the contract."""

    # AI 编辑注释：Verifier prompt 仍要求模型只返回 JSON 对象；这里仅兼容真实模型
    # 偶发把同一个 JSON 对象包进 Markdown fence 的情况。函数不会从解释性文本中
    # 猜测或截取 JSON，避免把不满足输出契约的多段回答误判为可信 verifier 结果。
    text = raw_text.strip()
    match = _JSON_FENCE_RE.fullmatch(text)
    if match is not None:
        text = match.group("body").strip()
    try:
        payload = json.loads(text)
    except ValueError as exc:
        raise VerifierProviderError(
            "verifier_provider_invalid_json",
            "Verifier provider text content was not a JSON object.",
        ) from exc
    if not isinstance(payload, Mapping):
        raise VerifierProviderError(
            "verifier_provider_invalid_json",
            "Verifier provider text content was not a JSON object.",
        )
    return payload


def classify_live_provider_failure(error_code: str | None) -> str:
    """Map provider-specific failures into stable live-smoke reason classes."""

    # 中文注释：live provider smoke 需要稳定 reason_code，不能把 HTTP/provider
    # 细节泄漏到验收文档或 CI 断言里；这里统一压缩为四类可恢复原因。
    normalized = (error_code or "").strip().casefold()
    if "timeout" in normalized:
        return "timeout"
    if "429" in normalized or "quota" in normalized or "rate" in normalized:
        return "quota_exhausted"
    if "auth" in normalized or "401" in normalized or "403" in normalized:
        return "auth_failed"
    return "invalid_response"


class VerifierAgentProvider(Protocol):
    def run_agent(
        self,
        *,
        profile: VerifierAgentProfile,
        evidence: VerifierEvidenceBundle,
    ) -> Mapping[str, object]:
        """Run one logical Verifier Agent invocation.

        provider 只负责把受控证据包交给某个模型/Agent 运行时并返回
        原始结构化输出。它不能写数据库、不能改正式业务结果，也不能自行扩大
        工具权限；这些边界由 orchestrator 和调用方统一收口。
        """
