"""Main Chat 本轮语言判定 helper。"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Literal

from keeya_api.application.copilot_chat_config import load_copilot_chat_provider_config

MainChatLanguage = Literal["en", "zh"]
MainChatLanguageResolutionSource = Literal["deterministic", "llm", "fallback"]
SUPPORTED_MAIN_CHAT_REPORT_I18N_LANGUAGES: Final[frozenset[str]] = frozenset({"en", "zh"})

_CHINESE_CHARACTER_RE: Final = re.compile(r"[\u3400-\u9fff]")
_LATIN_WORD_RE: Final = re.compile(r"[A-Za-z]+(?:'[A-Za-z]+)?")
_EXPLICIT_ENGLISH_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(
        r"英文版|英语版|用英文|以英文|英文(?:展示|显示|输出|回复|报表|版本)?|"
        r"英语(?:展示|显示|输出|回复|报表|版本)?",
        re.IGNORECASE,
    ),
    re.compile(r"\bin\s+english\b|\benglish\s+version\b", re.IGNORECASE),
)
_EXPLICIT_CHINESE_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"中文版|用中文|以中文|中文(?:展示|显示|输出|回复|报表|版本)?", re.IGNORECASE),
    re.compile(r"\bin\s+chinese\b|\bchinese\s+version\b", re.IGNORECASE),
)
_UNSUPPORTED_LANGUAGE_DIRECTIVE_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(
        r"法文|法语|德文|德语|西班牙(?:文|语)|葡萄牙(?:文|语)|意大利(?:文|语)|"
        r"日(?:文|语)|韩(?:文|语)|荷兰(?:文|语)|俄(?:文|语)|阿拉伯(?:文|语)",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:in|with|use|using|version|language|langue|idioma)\s+"
        r"(?:french|german|spanish|portuguese|italian|japanese|korean|dutch|"
        r"russian|arabic)\b|"
        r"\b(?:french|german|spanish|portuguese|italian|japanese|korean|dutch|"
        r"russian|arabic)\s+(?:version|language)\b",
        re.IGNORECASE,
    ),
)
_ENGLISH_SIGNAL_WORDS: Final[frozenset[str]] = frozenset(
    {
        "a",
        "and",
        "balance",
        "cash",
        "create",
        "export",
        "financial",
        "flow",
        "for",
        "generate",
        "give",
        "i",
        "income",
        "like",
        "loss",
        "may",
        "me",
        "monthly",
        "need",
        "pnl",
        "profit",
        "report",
        "reports",
        "see",
        "sheet",
        "show",
        "statement",
        "the",
        "to",
        "view",
        "want",
        "would",
    }
)
_LANGUAGE_CODE_RE: Final = re.compile(r"^(?:[a-z]{2}(?:-[a-z]{2})?|other)$")
_LONG_COPY_MIN_LENGTHS: Final[dict[str, int]] = {
    "cashBasisDisclaimer": 90,
    "warningBody": 60,
}
_LANGUAGE_FALLBACK_SYSTEM_PROMPT: Final = "\n".join(
    (
        "You are the Main Chat language router for a finance application.",
        "Return strict JSON only, with no Markdown fences and no extra prose.",
        "Rules:",
        (
            '1. response_language is only the surrounding assistant message language '
            'supported by current deterministic templates: "en" or "zh". Use "zh" '
            "when the user's message is mainly Chinese; otherwise use \"en\"."
        ),
        (
            "2. report_content_language is the requested language for report cards, "
            "report artifact copy, and export context. Explicit report/output language "
            "requests win over the surrounding message language."
        ),
        (
            "3. Never invent financial facts, amounts, dates, artifact ids, "
            "verification status, or file names. This call only routes language and "
            "optional UI copy."
        ),
        (
            "4. Product-critical UI should use code i18n when available. If "
            'report_content_language is "en" or "zh", report_content_copy must be null.'
        ),
        (
            '5. If report_content_language is not "en" or "zh", provide '
            "report_content_copy with translated UI labels plus the required long "
            "risk/disclaimer messages. Keep numbers, currency, dates, artifact ids, "
            "status codes, and export file names structured for code formatting."
        ),
        (
            "6. warningBody and cashBasisDisclaimer are not button labels. They must "
            "be faithful full translations of the source text below, not short "
            "summaries such as 'check the data' or 'cash basis'."
        ),
        (
            "Source warningBody: Results are visible, but unclassified transactions, "
            "missing invoices, or cash route differences cannot be treated as a "
            "no-risk conclusion."
        ),
        (
            "Source cashBasisDisclaimer: Disclaimer: this report is generated from "
            "bank-statement cash-basis data. It is not a formal accrual annual "
            "statement and still requires receivables, payables, depreciation, "
            "inventory, and closing adjustments."
        ),
        "JSON shape:",
        "{",
        '  "response_language": "en|zh",',
        (
            '  "report_content_language": '
            '"en|zh|fr|de|es|pt|it|ja|ko|nl|ru|ar|other",'
        ),
        '  "report_content_copy": null | {',
        '    "additionalReportsLabel": "...",',
        '    "cashBasisDisclaimer": "...",',
        '    "combinedReportTitleLabel": "...",',
        '    "exportExcelLabel": "...",',
        '    "exportFailedLabel": "...",',
        '    "exportPdfLabel": "...",',
        '    "errorBadgeLabel": "...",',
        '    "generatedArtifactLabel": "...",',
        '    "generatedTitleTemplate": "{period} {reportType} ...",',
        '    "openDetailLabel": "...",',
        '    "periodFallback": "...",',
        '    "sourceModeLabel": "...",',
        '    "strictModeLabel": "...",',
        '    "templateUsedLabel": "...",',
        '    "verificationLabel": "...",',
        '    "versionLabel": "...",',
        '    "warningBadgeLabel": "...",',
        '    "warningBody": "...",',
        '    "warningTitleTemplate": "{count} ...",',
        '    "metricLabels": {',
        '      "closing_cash": {"label": "...", "helper": "..."},',
        '      "expenses": {"label": "...", "helper": "..."},',
        '      "equity": {"label": "...", "helper": "..."},',
        '      "liabilities": {"label": "...", "helper": "..."},',
        '      "net_cash": {"label": "...", "helper": "..."},',
        '      "net_result": {"label": "...", "helper": "..."},',
        '      "revenue": {"label": "...", "helper": "..."},',
        '      "total_assets": {"label": "...", "helper": "..."}',
        "    },",
        '    "reportTypeLabels": {"pnl": "...", "bilan": "...", "cash_flow": "..."},',
        (
            '    "reportTypeTitleLabels": '
            '{"pnl": "...", "bilan": "...", "cash_flow": "..."},'
        ),
        (
            '    "sourceModeValues": {"bank_statement_transactions": "...", '
            '"cash_basis": "...", "ledger_account_balances": "..."},'
        ),
        '    "templateValues": {"abrege": "...", "base": "...", "direct": "..."},',
        (
            '    "verificationStatusValues": {"fail": "...", "pass": "...", '
            '"pending": "...", "warn": "..."}'
        ),
        "  }",
        "}",
    )
)


@dataclass(frozen=True, slots=True)
class MainChatLanguageResolution:
    """主聊天报表分支的语言解析结果。

    可类比 Java 里的不可变 DTO：确定性规则或大模型只产出语言与 UI 文案建议，
    不携带金额、状态、日期等业务事实，避免语言兜底路径污染正式报表结果。
    """

    response_language: MainChatLanguage
    report_content_language: str
    source: MainChatLanguageResolutionSource
    report_content_copy: Mapping[str, object] | None = None
    provider_error_code: str | None = None
    provider_response_id: str | None = None


def resolve_main_chat_response_language(user_message: str | None) -> MainChatLanguage:
    """按用户本轮提问主语言决定聊天外层回复语言。

    这里刻意不把“英文版报表 / Chinese version”等显式产物语言要求当成外层
    回复语言。比如中文用户说“我要英文版财务报表”，外层说明仍应使用中文，
    只有报表卡片或导出内容切到英文。
    """

    text = (user_message or "").strip()
    if not text:
        return "en"
    return "zh" if _CHINESE_CHARACTER_RE.search(text) else "en"


def resolve_main_chat_report_content_language(user_message: str | None) -> MainChatLanguage:
    """决定报表结果卡片/导出语境应使用的语言。

    显式语言要求优先级最高，并采用“最后一次指令胜出”的规则，便于用户在同一句
    话里修正自己，例如“先中文，不，给我英文版报表”。没有显式要求时，报表内容
    跟随本轮提问主语言。
    """

    text = (user_message or "").strip()
    if not text:
        return "en"

    latest_english = _find_last_directive_index(text, _EXPLICIT_ENGLISH_PATTERNS)
    latest_chinese = _find_last_directive_index(text, _EXPLICIT_CHINESE_PATTERNS)
    if latest_english >= 0 or latest_chinese >= 0:
        return "en" if latest_english > latest_chinese else "zh"
    return resolve_main_chat_response_language(text)


def resolve_main_chat_language_for_report(
    user_message: str | None,
) -> MainChatLanguageResolution:
    """解析本轮报表聊天的外层回复语言、报表内容语言和可选 UI 文案。

    解析顺序是“确定性代码 -> 已接入 Main Agent 大模型 -> 旧逻辑兜底”：
    1. 中英文和显式“英文版/中文版”继续由本地规则直接处理，避免常规路径产生
       网络调用和模型不确定性；
    2. 当文本主语言无法稳定识别，或出现“法文版 / Spanish version”等当前字典未覆盖
       的产物语言诉求时，才调用已有 Main Agent provider，请模型只返回 JSON 语言路由；
    3. provider 缺配置、超时或返回异常时回到上一轮规则，保证主聊天仍可用。
    """

    text = (user_message or "").strip()
    deterministic = _resolve_deterministic_language(text)
    if deterministic is not None:
        return deterministic

    llm_resolution, provider_error_code = _resolve_language_with_llm(text)
    if llm_resolution is not None:
        return llm_resolution

    return MainChatLanguageResolution(
        response_language=resolve_main_chat_response_language(text),
        report_content_language=resolve_main_chat_report_content_language(text),
        source="fallback",
        provider_error_code=provider_error_code,
    )


def _resolve_deterministic_language(text: str) -> MainChatLanguageResolution | None:
    if not text:
        return MainChatLanguageResolution(
            response_language="en",
            report_content_language="en",
            source="deterministic",
        )

    explicit_report_language = _resolve_explicit_report_language(text)
    response_language = _resolve_deterministic_response_language(text)
    if _may_need_model_for_unsupported_language(text, explicit_report_language):
        return None
    if response_language is None:
        return None

    return MainChatLanguageResolution(
        response_language=response_language,
        report_content_language=explicit_report_language or response_language,
        source="deterministic",
    )


def _resolve_explicit_report_language(text: str) -> MainChatLanguage | None:
    latest_english = _find_last_directive_index(text, _EXPLICIT_ENGLISH_PATTERNS)
    latest_chinese = _find_last_directive_index(text, _EXPLICIT_CHINESE_PATTERNS)
    if latest_english >= 0 or latest_chinese >= 0:
        return "en" if latest_english > latest_chinese else "zh"
    return None


def _resolve_deterministic_response_language(text: str) -> MainChatLanguage | None:
    if _CHINESE_CHARACTER_RE.search(text):
        return "zh"
    if _looks_like_english(text):
        return "en"
    return None


def _may_need_model_for_unsupported_language(
    text: str,
    explicit_report_language: MainChatLanguage | None,
) -> bool:
    if explicit_report_language is not None:
        return False
    return any(pattern.search(text) for pattern in _UNSUPPORTED_LANGUAGE_DIRECTIVE_PATTERNS)


def _looks_like_english(text: str) -> bool:
    words = [match.group(0).lower() for match in _LATIN_WORD_RE.finditer(text)]
    if not words:
        return False
    signal_count = sum(1 for word in words if word in _ENGLISH_SIGNAL_WORDS)
    if signal_count >= 2:
        return True
    # “report 2026-05”这类极短输入虽然只有一个关键词，但在报表分支里足够稳定。
    return signal_count == 1 and len(words) <= 2


def _resolve_language_with_llm(
    text: str,
) -> tuple[MainChatLanguageResolution | None, str | None]:
    """调用现有 Main Agent provider 作为语言兜底。

    这里不新接第三方模型，也不新增独立 key；配置与普通 Main Chat 一样来自
    `KEEYA_AGENT_*`。模型输出会被 JSON 解析和字段白名单过滤，产品关键 UI 只允许
    以短 copy 字典形式进入 preview。
    """

    # 中文注释：provider 适配层会加载技能注册表；这里必须懒加载，避免常规中英文
    # 确定性路径在模块导入阶段触发 provider <-> skills 的循环依赖。
    from keeya_api.application.copilot_chat_provider import (
        CopilotChatProviderError,
        build_copilot_chat_provider_from_config,
        get_copilot_chat_provider_config_error,
    )

    config = load_copilot_chat_provider_config()
    provider_error_code = get_copilot_chat_provider_config_error(config)
    if provider_error_code is not None:
        return None, provider_error_code

    provider = build_copilot_chat_provider_from_config(config)
    if provider is None:
        return None, "main_chat_language_provider_unavailable"

    try:
        reply = provider.generate_reply(
            model=config.model,
            system_prompt=_LANGUAGE_FALLBACK_SYSTEM_PROMPT,
            user_prompt=_language_fallback_user_prompt(text),
            tools=[],
            tool_executor=None,
        )
    except CopilotChatProviderError as exc:
        return None, exc.code

    payload = _load_json_object(reply.text)
    if payload is None:
        return None, "main_chat_language_provider_response_invalid"

    response_language = _normalized_response_language(payload.get("response_language"))
    if response_language is None:
        return None, "main_chat_language_provider_response_invalid"
    report_content_language = _normalized_report_content_language(
        payload.get("report_content_language"),
        default=response_language,
    )
    if report_content_language is None:
        return None, "main_chat_language_provider_response_invalid"

    report_content_copy = None
    if report_content_language not in SUPPORTED_MAIN_CHAT_REPORT_I18N_LANGUAGES:
        report_content_copy = _sanitize_report_content_copy(payload.get("report_content_copy"))

    return (
        MainChatLanguageResolution(
            response_language=response_language,
            report_content_language=report_content_language,
            source="llm",
            report_content_copy=report_content_copy,
            provider_response_id=reply.response_id,
        ),
        None,
    )


def _language_fallback_user_prompt(text: str) -> str:
    return (
        "Classify the latest user message for Main Chat report generation. "
        "Return only the JSON object described by the system prompt.\n"
        f"Latest user message:\n{text or '<empty>'}"
    )


def _load_json_object(raw_text: str) -> dict[str, object] | None:
    try:
        value = json.loads(raw_text)
    except ValueError:
        match = re.search(r"\{.*\}", raw_text, re.DOTALL)
        if match is None:
            return None
        try:
            value = json.loads(match.group(0))
        except ValueError:
            return None
    return dict(value) if isinstance(value, Mapping) else None


def _normalized_response_language(value: object) -> MainChatLanguage | None:
    text = _normalized_language_code(value)
    if text == "zh":
        return "zh"
    if text == "en":
        return "en"
    return None


def _normalized_report_content_language(value: object, *, default: MainChatLanguage) -> str | None:
    text = _normalized_language_code(value)
    if text is None:
        return default
    return text if _LANGUAGE_CODE_RE.fullmatch(text) else None


def _normalized_language_code(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower().replace("_", "-")
    if normalized in {"english", "en-us", "en-gb"}:
        return "en"
    if normalized in {"chinese", "zh-cn", "zh-hans", "zh-hant"}:
        return "zh"
    return normalized or None


def _sanitize_report_content_copy(value: object) -> Mapping[str, object] | None:
    if not isinstance(value, Mapping):
        return None
    sanitized = _sanitize_copy_mapping(value, depth=4)
    _drop_incomplete_long_copy_fields(sanitized)
    return sanitized or None


def _sanitize_copy_mapping(value: Mapping[object, object], *, depth: int) -> dict[str, object]:
    if depth <= 0:
        return {}
    sanitized: dict[str, object] = {}
    for raw_key, raw_item in value.items():
        if not isinstance(raw_key, str):
            continue
        key = raw_key.strip()
        if not key:
            continue
        if isinstance(raw_item, str):
            item = raw_item.strip()
            if item:
                sanitized[key] = item[:500]
            continue
        if isinstance(raw_item, Mapping):
            nested = _sanitize_copy_mapping(raw_item, depth=depth - 1)
            if nested:
                sanitized[key] = nested
    return sanitized


def _drop_incomplete_long_copy_fields(value: dict[str, object]) -> None:
    """丢弃模型过度摘要的长风险文案。

    warning/disclaimer 是产品关键风险说明，不是普通按钮标签。模型如果只返回几个词，
    说明已经把风险语义压没了；这里直接移除该字段，让前端回到完整的代码兜底文案，
    而不是展示一个看似本地化但含义不足的提示。
    """

    for key, min_length in _LONG_COPY_MIN_LENGTHS.items():
        item = value.get(key)
        if isinstance(item, str) and len(item.strip()) < min_length:
            value.pop(key, None)


def _find_last_directive_index(
    text: str,
    patterns: tuple[re.Pattern[str], ...],
) -> int:
    latest_index = -1
    for pattern in patterns:
        for match in pattern.finditer(text):
            latest_index = max(latest_index, match.start())
    return latest_index
