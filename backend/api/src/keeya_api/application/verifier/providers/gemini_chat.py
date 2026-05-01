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


class GeminiChatModelVerifierProvider:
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
        request_body = _build_gemini_generate_content_body(
            profile=profile,
            evidence=evidence,
            max_tokens=self._max_tokens,
        )
        url = f"{self._base_url}/v1beta/models/{profile.model}:generateContent"
        params = {"key": self._api_key}
        headers = {"content-type": "application/json"}
        # AI 编辑注释：Gemini provider 与 Anthropic provider 共用 verifier schema，
        # 但 HTTP 入口、认证方式和响应文本提取各自独立；这里仍只发送受控 evidence
        # JSON，不允许模型工具回读业务库或聊天缓存。
        debug_call_id = log_llm_request(
            call_site="verifier.ocr_high_risk",
            provider="gemini_chat",
            model=profile.model,
            request={
                "method": "POST",
                "url": url,
                "headers": headers,
                "params": {"key": "[redacted]"},
                "json": request_body,
            },
        )
        try:
            with self._http_client_factory(self._timeout_seconds) as client:
                response = client.post(
                    url,
                    params=params,
                    headers=headers,
                    json=request_body,
                )
        except httpx.TimeoutException as exc:
            log_llm_response(
                call_id=debug_call_id,
                call_site="verifier.ocr_high_risk",
                provider="gemini_chat",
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
                provider="gemini_chat",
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
                provider="gemini_chat",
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
            # 中文注释：Gemini 网关偶尔会在 200 场景下返回非 JSON 正文（例如代理错误页）。
            # 这类问题如果只抛统一错误码，现场很难判断是 provider 侧格式漂移还是中间层
            # 注入了非 JSON 响应；因此这里要把原始 body 摘要和状态码打进统一 LLM debug 日志。
            log_llm_response(
                call_id=debug_call_id,
                call_site="verifier.ocr_high_risk",
                provider="gemini_chat",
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
            provider="gemini_chat",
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
        normalized = normalize_raw_output(verifier_payload)
        normalized[PROVIDER_METADATA_KEY] = {
            "latency_ms": latency_ms,
            "token_in": _usage_int(response_payload, "promptTokenCount"),
            "token_out": _usage_int(response_payload, "candidatesTokenCount"),
            "provider_error_code": None,
            "response_id": _optional_text(response_payload.get("responseId")),
        }
        return normalized


def _default_http_client_factory(timeout_seconds: float) -> httpx.Client:
    return httpx.Client(timeout=timeout_seconds)


def _build_gemini_generate_content_body(
    *,
    profile: VerifierAgentProfile,
    evidence: VerifierEvidenceBundle,
    max_tokens: int,
) -> dict[str, object]:
    evidence_json = json.dumps(
        evidence.snapshot(),
        ensure_ascii=False,
        sort_keys=True,
        indent=2,
    )
    return {
        "systemInstruction": {
            "parts": [
                {
                    "text": "\n".join(
                        [
                            (
                                "You are an independent verifier for Keeya ingestion "
                                "write decision gates."
                            ),
                            "Review only the supplied evidence bundle.",
                            "Do not modify formal results or invent finance facts.",
                            (
                                "Do not claim OCR extraction, parsing accuracy, accounting "
                                "correctness, or PRD09 readiness unless explicitly present "
                                "in the evidence bundle."
                            ),
                            f"Prompt id: {profile.prompt_id}",
                            f"Prompt version: {profile.prompt_version}",
                            f"Output schema version: {profile.output_schema_version}",
                            "Return exactly one JSON object with fields: status, reason_code, "
                            "summary, suggested_action, conflict_detected, evidence_refs.",
                            "Allowed status values: PASS, WARN, FAIL.",
                        ]
                    )
                }
            ]
        },
        "contents": [
            {
                "role": "user",
                "parts": [
                    {
                        "text": (
                            "Verifier evidence bundle:\n"
                            f"{evidence_json}\n\n"
                            "Answer with the required JSON object only."
                        )
                    }
                ],
            }
        ],
        "generationConfig": {
            "maxOutputTokens": max_tokens,
            "responseMimeType": "application/json",
        },
        "tools": [],
    }


def _extract_text_content(response_payload: object) -> str:
    if not isinstance(response_payload, Mapping):
        raise VerifierProviderError(
            "verifier_provider_response_invalid",
            "Verifier provider response was not a JSON object.",
        )
    candidates = response_payload.get("candidates")
    if not isinstance(candidates, list):
        raise VerifierProviderError(
            "verifier_provider_response_invalid",
            "Verifier provider response candidates were missing.",
        )
    for candidate in candidates:
        if not isinstance(candidate, Mapping):
            continue
        content = candidate.get("content")
        if not isinstance(content, Mapping):
            continue
        parts = content.get("parts")
        if not isinstance(parts, list):
            continue
        for part in parts:
            if isinstance(part, Mapping):
                text = part.get("text")
                if isinstance(text, str) and text.strip():
                    return text.strip()
    raise VerifierProviderError(
        "verifier_provider_response_invalid",
        "Verifier provider response had no text content.",
    )


def _usage_int(response_payload: Mapping[str, object], key: str) -> int | None:
    usage = response_payload.get("usageMetadata")
    if not isinstance(usage, Mapping):
        return None
    value = usage.get(key)
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _http_error_code(status_code: int) -> str:
    if status_code in {401, 403}:
        return "verifier_provider_auth_error"
    if status_code == 429:
        return "verifier_provider_http_429"
    if status_code >= 500:
        return "verifier_provider_http_5xx"
    return f"verifier_provider_http_{status_code}"


def _optional_text(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None
