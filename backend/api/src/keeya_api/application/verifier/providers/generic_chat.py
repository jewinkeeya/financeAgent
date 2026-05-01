from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from time import perf_counter

import httpx

from keeya_api.application.verifier.models import (
    PROVIDER_METADATA_KEY,
    VerifierAgentProfile,
    VerifierEvidenceBundle,
    normalize_raw_output,
)
from keeya_api.application.verifier.providers.base import (
    VerifierProviderError,
    parse_verifier_json_object_text,
)
from keeya_skills.llm_debug_logging import log_llm_request, log_llm_response

ANTHROPIC_VERSION = "2023-06-01"


class GenericChatModelVerifierProvider:
    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        timeout_seconds: float,
        max_tokens: int,
        http_client_factory: Callable[[float], httpx.Client] | None = None,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._timeout_seconds = timeout_seconds
        self._max_tokens = max_tokens
        self._http_client_factory = http_client_factory or _default_http_client_factory

    def run_agent(
        self,
        *,
        profile: VerifierAgentProfile,
        evidence: VerifierEvidenceBundle,
    ) -> Mapping[str, object]:
        started = perf_counter()
        request_body = _build_anthropic_messages_body(
            profile=profile,
            evidence=evidence,
            max_tokens=self._max_tokens,
        )
        url = f"{self._base_url}/v1/messages"
        headers = {
            "content-type": "application/json",
            "x-api-key": self._api_key,
            "anthropic-version": ANTHROPIC_VERSION,
        }
        # 中文注释：Verifier 的模型日志必须和 Main Agent 分开标记 call_site，
        # 这样调试时能确认高风险 OCR 复核是否真正进入独立 verifier provider。
        # 请求证据会进入日志，仅在本地显式开启调试时使用。
        debug_call_id = log_llm_request(
            call_site="verifier.ocr_high_risk",
            provider="anthropic_messages",
            model=profile.model,
            request={
                "method": "POST",
                "url": url,
                "headers": headers,
                "json": request_body,
            },
        )
        try:
            with self._http_client_factory(self._timeout_seconds) as client:
                response = client.post(
                    url,
                    headers=headers,
                    json=request_body,
                )
        except httpx.TimeoutException as exc:
            log_llm_response(
                call_id=debug_call_id,
                call_site="verifier.ocr_high_risk",
                provider="anthropic_messages",
                model=profile.model,
                response={
                    "error_type": type(exc).__name__,
                    "error_code": "verifier_provider_timeout",
                },
            )
            raise VerifierProviderError(
                "verifier_provider_timeout",
                "Verifier provider request timed out.",
            ) from exc
        except httpx.HTTPError as exc:
            log_llm_response(
                call_id=debug_call_id,
                call_site="verifier.ocr_high_risk",
                provider="anthropic_messages",
                model=profile.model,
                response={
                    "error_type": type(exc).__name__,
                    "error_code": "verifier_provider_network_error",
                },
            )
            raise VerifierProviderError(
                "verifier_provider_network_error",
                "Verifier provider network request failed.",
            ) from exc

        latency_ms = max(0, int((perf_counter() - started) * 1000))
        if response.status_code >= 400:
            log_llm_response(
                call_id=debug_call_id,
                call_site="verifier.ocr_high_risk",
                provider="anthropic_messages",
                model=profile.model,
                response={
                    "status_code": response.status_code,
                    "text": response.text,
                    "latency_ms": latency_ms,
                },
            )
            raise VerifierProviderError(
                _http_error_code(response.status_code),
                f"Verifier provider returned HTTP {response.status_code}.",
            )

        try:
            response_payload = response.json()
        except ValueError as exc:
            log_llm_response(
                call_id=debug_call_id,
                call_site="verifier.ocr_high_risk",
                provider="anthropic_messages",
                model=profile.model,
                response={
                    "status_code": response.status_code,
                    "text": response.text,
                    "latency_ms": latency_ms,
                },
            )
            raise VerifierProviderError(
                "verifier_provider_response_invalid",
                "Verifier provider response was not valid JSON.",
            ) from exc
        log_llm_response(
            call_id=debug_call_id,
            call_site="verifier.ocr_high_risk",
            provider="anthropic_messages",
            model=profile.model,
            response={
                "status_code": response.status_code,
                "json": response_payload,
                "latency_ms": latency_ms,
            },
        )

        verifier_payload = parse_verifier_json_object_text(
            _extract_text_content(response_payload)
        )

        # 只把模型返回的结构化 JSON 和运行元数据交给 orchestrator。
        # 不保存完整 HTTP response、请求 prompt 或源文件正文，避免审计字段承载 PII
        # 或把 provider 响应细节误当作业务事实源。
        normalized = normalize_raw_output(verifier_payload)
        normalized[PROVIDER_METADATA_KEY] = {
            "latency_ms": latency_ms,
            "token_in": _usage_int(response_payload, "input_tokens"),
            "token_out": _usage_int(response_payload, "output_tokens"),
            "provider_error_code": None,
            "response_id": _optional_text(response_payload.get("id")),
        }
        return normalized


def _default_http_client_factory(timeout_seconds: float) -> httpx.Client:
    return httpx.Client(timeout=timeout_seconds)


def _build_anthropic_messages_body(
    *,
    profile: VerifierAgentProfile,
    evidence: VerifierEvidenceBundle,
    max_tokens: int,
) -> dict[str, object]:
    # Messages API 只有一次受控 user message，不暴露工具，也不允许
    # provider 回查业务库。证据快照以稳定 JSON 进入模型，prompt/profile 元信息
    # 只用于约束输出 schema 和后续审计。
    evidence_json = json.dumps(
        evidence.snapshot(),
        ensure_ascii=False,
        sort_keys=True,
        indent=2,
    )
    return {
        "model": profile.model,
        "max_tokens": max_tokens,
        "tools": [],
        "system": "\n".join(
            [
                "You are an independent verifier for Keeya ingestion write decision gates.",
                "Review only the supplied evidence bundle.",
                "Do not modify formal results or invent finance facts.",
                "Do not claim OCR extraction, parsing accuracy, accounting correctness, "
                "or PRD09 readiness unless explicitly present in the evidence bundle.",
                f"Prompt id: {profile.prompt_id}",
                f"Prompt version: {profile.prompt_version}",
                f"Output schema version: {profile.output_schema_version}",
                "Return exactly one JSON object with fields: status, reason_code, "
                "summary, suggested_action, conflict_detected, evidence_refs.",
                "Allowed status values: PASS, WARN, FAIL.",
            ]
        ),
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": (
                            "Verifier evidence bundle:\n"
                            f"{evidence_json}\n\n"
                            "Answer with the required JSON object only."
                        ),
                    }
                ],
            }
        ],
    }


def _extract_text_content(response_payload: object) -> str:
    if not isinstance(response_payload, Mapping):
        raise VerifierProviderError(
            "verifier_provider_response_invalid",
            "Verifier provider response was not a JSON object.",
        )
    content = response_payload.get("content")
    if not isinstance(content, list):
        raise VerifierProviderError(
            "verifier_provider_response_invalid",
            "Verifier provider response content was missing.",
        )
    for block in content:
        if isinstance(block, Mapping) and block.get("type") == "text":
            text = block.get("text")
            if isinstance(text, str) and text.strip():
                return text.strip()
    raise VerifierProviderError(
        "verifier_provider_response_invalid",
        "Verifier provider response had no text content.",
    )


def _usage_int(response_payload: object, key: str) -> int | None:
    if not isinstance(response_payload, Mapping):
        return None
    usage = response_payload.get("usage")
    if not isinstance(usage, Mapping):
        return None
    value = usage.get(key)
    return value if isinstance(value, int) else None


def _optional_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _http_error_code(status_code: int) -> str:
    if status_code in {401, 403}:
        return "verifier_provider_auth_error"
    if status_code == 429:
        return "verifier_provider_http_429"
    if status_code in {502, 504}:
        return f"verifier_provider_http_{status_code}"
    return f"verifier_provider_http_{status_code}"
