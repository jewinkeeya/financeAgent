"""Main Chat 语言路由测试。"""

from __future__ import annotations

import json
from typing import Any

import httpx

from keeya_api.application.main_chat_language import resolve_main_chat_language_for_report


def test_report_language_resolution_keeps_supported_languages_deterministic(
    monkeypatch,
) -> None:
    """中英文已知场景不应触发模型调用，保证上一轮规则稳定可预测。"""

    monkeypatch.delenv("KEEYA_AGENT_API_KEY", raising=False)

    english = resolve_main_chat_language_for_report(
        "I would like to view March 2026 financial reports"
    )
    assert english.source == "deterministic"
    assert english.response_language == "en"
    assert english.report_content_language == "en"

    chinese_with_english_report = resolve_main_chat_language_for_report(
        "我想看2026-03的英文版财务报表"
    )
    assert chinese_with_english_report.source == "deterministic"
    assert chinese_with_english_report.response_language == "zh"
    assert chinese_with_english_report.report_content_language == "en"


def test_report_language_resolution_uses_main_agent_llm_for_unsupported_report_language(
    monkeypatch,
) -> None:
    """未知产物语言才走 Main Agent 大模型，并且只采纳结构化语言与 UI copy。"""

    observed_request: dict[str, object] = {}
    original_send = httpx.Client.send

    def fake_send(
        self: httpx.Client,
        request: httpx.Request,
        **kwargs: Any,
    ) -> httpx.Response:
        if request.url.host == "api.main-agent.test":
            observed_request["json"] = json.loads(request.content.decode())
            return httpx.Response(
                200,
                json={
                    "id": "msg_language_router_1",
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(
                                {
                                    "response_language": "zh",
                                    "report_content_language": "fr",
                                    "report_content_copy": {
                                        "cashBasisDisclaimer": (
                                            "Avertissement : ce rapport est généré à partir "
                                            "des données bancaires selon une méthode de "
                                            "trésorerie. Il ne constitue pas un état annuel "
                                            "officiel en comptabilité d'engagement et nécessite "
                                            "encore les ajustements liés aux créances, dettes, "
                                            "amortissements, stocks et écritures de clôture."
                                        ),
                                        "openDetailLabel": "Détails du rapport",
                                        "generatedTitleTemplate": (
                                            "{period} {reportType} généré"
                                        ),
                                        "warningTitleTemplate": (
                                            "{count} avertissements à examiner"
                                        ),
                                        "reportTypeLabels": {
                                            "pnl": "Compte de résultat",
                                        },
                                        "warningBody": (
                                            "Les résultats sont visibles, mais les transactions "
                                            "non classées, les factures manquantes ou les écarts "
                                            "de rapprochement de trésorerie ne peuvent pas être "
                                            "considérés comme une conclusion sans risque."
                                        ),
                                    },
                                },
                                ensure_ascii=False,
                            ),
                        }
                    ],
                    "usage": {"input_tokens": 20, "output_tokens": 12},
                },
                request=request,
            )
        return original_send(self, request, **kwargs)

    monkeypatch.setenv("KEEYA_AGENT_PROVIDER", "anthropic_messages")
    monkeypatch.setenv("KEEYA_AGENT_MODEL", "claude-sonnet-4-5")
    monkeypatch.setenv("KEEYA_AGENT_API_KEY", "main-agent-key")
    monkeypatch.setenv("KEEYA_AGENT_BASE_URL", "https://api.main-agent.test")
    monkeypatch.setattr(httpx.Client, "send", fake_send)

    resolution = resolve_main_chat_language_for_report("我想看2026-03的法文版财务报表")

    assert resolution.source == "llm"
    assert resolution.response_language == "zh"
    assert resolution.report_content_language == "fr"
    assert resolution.provider_response_id == "msg_language_router_1"
    assert resolution.report_content_copy is not None
    assert resolution.report_content_copy["openDetailLabel"] == "Détails du rapport"
    assert "transactions non classées" in str(resolution.report_content_copy["warningBody"])
    assert "comptabilité d'engagement" in str(
        resolution.report_content_copy["cashBasisDisclaimer"]
    )

    request_json = observed_request["json"]
    assert isinstance(request_json, dict)
    assert request_json["tools"] == []
    assert "Product-critical UI" in str(request_json["system"])
    assert "not short summaries" in str(request_json["system"])
    assert "unclassified transactions" in str(request_json["system"])
    assert "法文版" in json.dumps(request_json["messages"], ensure_ascii=False)


def test_report_language_resolution_drops_too_short_model_risk_copy(
    monkeypatch,
) -> None:
    """模型把长风险披露压缩成几个词时，后端不把短摘要透传给前端。"""

    original_send = httpx.Client.send

    def fake_send(
        self: httpx.Client,
        request: httpx.Request,
        **kwargs: Any,
    ) -> httpx.Response:
        if request.url.host == "api.main-agent.test":
            return httpx.Response(
                200,
                json={
                    "id": "msg_language_router_short_copy",
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(
                                {
                                    "response_language": "zh",
                                    "report_content_language": "fr",
                                    "report_content_copy": {
                                        "cashBasisDisclaimer": "Basé sur la trésorerie",
                                        "openDetailLabel": "Détails du rapport",
                                        "warningBody": "Veuillez vérifier les données",
                                    },
                                },
                                ensure_ascii=False,
                            ),
                        }
                    ],
                    "usage": {"input_tokens": 20, "output_tokens": 12},
                },
                request=request,
            )
        return original_send(self, request, **kwargs)

    monkeypatch.setenv("KEEYA_AGENT_PROVIDER", "anthropic_messages")
    monkeypatch.setenv("KEEYA_AGENT_MODEL", "claude-sonnet-4-5")
    monkeypatch.setenv("KEEYA_AGENT_API_KEY", "main-agent-key")
    monkeypatch.setenv("KEEYA_AGENT_BASE_URL", "https://api.main-agent.test")
    monkeypatch.setattr(httpx.Client, "send", fake_send)

    resolution = resolve_main_chat_language_for_report("我想看2026-03的法文版财务报表")

    assert resolution.report_content_copy is not None
    assert resolution.report_content_copy["openDetailLabel"] == "Détails du rapport"
    assert "warningBody" not in resolution.report_content_copy
    assert "cashBasisDisclaimer" not in resolution.report_content_copy


def test_report_language_resolution_falls_back_when_llm_config_is_unavailable(
    monkeypatch,
) -> None:
    """provider 不可用时回到旧规则，不因语言兜底失败阻断报表主流程。"""

    monkeypatch.delenv("KEEYA_AGENT_API_KEY", raising=False)

    resolution = resolve_main_chat_language_for_report(
        "Je voudrais voir les rapports financiers 2026-03"
    )

    assert resolution.source == "fallback"
    assert resolution.response_language == "en"
    assert resolution.report_content_language == "en"
    assert resolution.provider_error_code == "main_agent_provider_api_key_missing"
