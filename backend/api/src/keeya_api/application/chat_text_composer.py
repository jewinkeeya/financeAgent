"""把任务 preview 与 L6 摘要组合成主聊天可展示文本。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation
from typing import Final

MAX_CHAT_TEXT_LENGTH: Final = 800
SAFE_PLACEHOLDER: Final = "—"
TRUNCATION_SUFFIX: Final = "…完整字段请在任务详情查看"
IN_PROGRESS_TEXT: Final = "正在解析中，可稍后查看任务状态"

_PASS_WARN_STATUSES: Final = frozenset({"PASS", "WARN"})
_FAIL_STATUSES: Final = frozenset({"FAIL"})
_BANNED_TEXTS: Final = (
    "已" + "完成",
    "已" + "生成",
    "已" + "识别成功",
)
_BANNED_REPLACEMENTS: Final = {
    _BANNED_TEXTS[0]: "进入 task 输出阶段",
    _BANNED_TEXTS[1]: "产出待复核内容",
    _BANNED_TEXTS[2]: "解析结果待复核",
}
_FAIL_REASON_MESSAGES: Final = {
    "AMOUNT_INCONSISTENCY_FAIL": "金额一致性校验未通过",
    "AMOUNT_TRIANGLE_MISMATCH": "金额一致性校验未通过",
    "NO_TRANSACTIONS_FOUND": "没有可用交易行",
    "UNSUPPORTED_FORMAT": "文件格式暂不支持",
    "SCANNED_PDF_DETECTED": "扫描件质量或格式不满足解析要求",
    "SCANNED_PDF_UNRECOGNIZED": "扫描件经 OCR 兜底后仍无法识别",
    "FILE_CORRUPTED": "文件损坏或内容为空",
    "NON_VOUCHER_DOCUMENT": "这个文件不像可用的正式凭证",
    "OCR_CORE_FIELD_PARTIAL_MISSING": "核心字段缺失",
    "OCR_CORE_FIELDS_INSUFFICIENT": "核心字段不足",
    "UPSTREAM_TIMEOUT": "上游解析超时",
    "UPSTREAM_RETRY_EXHAUSTED": "上游解析重试耗尽",
    "STATEMENT_LAYOUT_UNRECOGNIZED": "银行流水版式无法识别",
    "preview_record_unavailable": "结果记录暂不可用",
    "preview_unavailable": "结果预览暂不可用",
}
# 中文注释：Main Chat 只展示 renderer/checker 已收口的原因，不重新判定业务事实。
# 这里的排序用于兼容旧 preview 或测试里同时出现多个 reason 的场景，确保非正式凭证
# 不会被派生的核心字段缺失文案盖过；checker 源头仍是主排序来源。
_VISIBLE_FAILURE_REASON_PRIORITY: Final[tuple[str, ...]] = (
    "FILE_CORRUPTED",
    "UNSUPPORTED_FORMAT",
    "SCANNED_PDF_DETECTED",
    "SCANNED_PDF_UNRECOGNIZED",
    "NON_VOUCHER_DOCUMENT",
    "DUPLICATE_DETECTED",
    "AMOUNT_INCONSISTENCY_FAIL",
    "AMOUNT_TRIANGLE_MISMATCH",
    "OCR_CORE_FIELDS_INSUFFICIENT",
    "OCR_CORE_FIELD_PARTIAL_MISSING",
    "LEGAL_ELEMENT_RISK",
    "TVA_RATE_OUT_OF_RANGE",
    "UPSTREAM_TIMEOUT",
    "UPSTREAM_RETRY_EXHAUSTED",
    "NO_TRANSACTIONS_FOUND",
    "STATEMENT_LAYOUT_UNRECOGNIZED",
)
_VISIBLE_FAILURE_REASON_RANK: Final[dict[str, int]] = {
    reason_code: index for index, reason_code in enumerate(_VISIBLE_FAILURE_REASON_PRIORITY)
}


def compose(
    reply_kind: str,
    preview: Mapping[str, object],
    l6_template_payload: object,
    locale: str = "fr_FR",
) -> str:
    """生成 `TEXT_MESSAGE_CONTENT` 使用的最终聊天文本。

    本函数只消费 renderer 已给出的 `preview.payload` 与 L6 已渲染摘要，
    不重新计算供应商、金额、日期、期间或行数。FAIL 分支强制不输出业务字段；
    PASS/WARN 分支只把已存在字段做安全展示，缺值统一降级为占位符，避免聊天层
    因半成品 preview 抛错或把候选值误写成正式财务结论。
    """

    _ = locale
    status = _text(preview.get("status")).lower()
    verification_status = _text(preview.get("verification_status")).upper()

    if status == "in_progress" or verification_status in {"", "PENDING"}:
        return IN_PROGRESS_TEXT
    if (
        status in {"failed", "access_denied", "unavailable"}
        or verification_status in _FAIL_STATUSES
    ):
        return _cap_text(_failure_text(preview))
    if verification_status not in _PASS_WARN_STATUSES:
        return IN_PROGRESS_TEXT

    lines = _success_lines(
        reply_kind,
        preview,
        _l6_text(l6_template_payload),
        verification_status=verification_status,
    )
    if verification_status == "WARN":
        lines.extend(
            ["", _warnings_heading(reply_kind, preview), *_issue_lines(preview.get("warnings"))]
        )
    return _cap_text("\n".join(lines))


def _success_lines(
    reply_kind: str,
    preview: Mapping[str, object],
    l6_text: str | None,
    *,
    verification_status: str,
) -> list[str]:
    """按任务类型选择字段块；字段值只做展示归一，不做业务推导。"""

    is_bank = _is_bank_preview(reply_kind, preview)
    is_invoice = _is_invoice_preview(reply_kind, preview)
    if is_invoice and verification_status == "PASS":
        lines = ["OCR 解析字段"]
        l6_text = _scrub_invoice_pass_l6_text(l6_text)
    elif is_bank:
        lines = ["银行流水摘要"]
    else:
        lines = ["task 输出（待复核）"]
    if l6_text is not None:
        lines.extend(["", l6_text])
    if is_bank:
        # 中文注释：银行流水摘要是直接给最终用户看的主聊天文案，不继续暴露
        # `period_start`/`total_debit` 这类内部 key，也不要求用户理解 preview 概念。
        # 这里仍只消费 renderer 已给出的字段，不自行派生新的财务事实。
        lines.extend(["", "识别摘要："])
        lines.extend(_bank_summary_lines(preview))
    else:
        lines.extend(["", "preview:"])
        lines.extend(_field_lines(_field_specs(reply_kind, preview), preview))
    return lines


def _warnings_heading(reply_kind: str, preview: Mapping[str, object]) -> str:
    return "风险提示：" if _is_bank_preview(reply_kind, preview) else "warnings:"


def _field_specs(
    reply_kind: str,
    preview: Mapping[str, object],
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    normalized_kind = reply_kind.strip().lower()
    if "bank" in normalized_kind or "period_start" in preview or "total_debit" in preview:
        return (
            ("period_start", ("period_start",)),
            ("period_end", ("period_end",)),
            ("row_count", ("row_count",)),
            ("total_debit", ("total_debit",)),
            ("total_credit", ("total_credit",)),
        )
    return (
        ("vendor", ("vendor", "vendor_name", "supplier_name")),
        ("invoice_date", ("invoice_date",)),
        ("amount_ht", ("amount_ht",)),
        ("amount_tva", ("amount_tva", "tva_amount", "amount_vat")),
        ("amount_ttc", ("amount_ttc", "invoice_amount")),
    )


def _field_lines(
    specs: tuple[tuple[str, tuple[str, ...]], ...],
    preview: Mapping[str, object],
) -> list[str]:
    return [
        f"- {label}: {_first_preview_value(preview, keys, label=label)}" for label, keys in specs
    ]


def _first_preview_value(
    preview: Mapping[str, object],
    keys: tuple[str, ...],
    *,
    label: str,
) -> str:
    for key in keys:
        value = preview.get(key)
        rendered = _render_preview_value(label=label, value=value, preview=preview)
        if rendered != SAFE_PLACEHOLDER:
            return rendered
    return SAFE_PLACEHOLDER


def _render_preview_value(
    *,
    label: str,
    value: object,
    preview: Mapping[str, object],
) -> str:
    if label == "amount_ttc":
        return _display_amount_ttc(value, preview)
    if label in {"total_debit", "total_credit"}:
        return _display_major_amount(value)
    return _display_value(value)


def _bank_summary_lines(preview: Mapping[str, object]) -> list[str]:
    return [
        f"- 期间：{_bank_period_text(preview)}",
        f"- 交易笔数：{_first_preview_value(preview, ('row_count',), label='row_count')}",
        f"- 支出合计：{_first_preview_value(preview, ('total_debit',), label='total_debit')}",
        f"- 收入合计：{_first_preview_value(preview, ('total_credit',), label='total_credit')}",
    ]


def _bank_period_text(preview: Mapping[str, object]) -> str:
    # 中文注释：银行流水期间在主聊天里应合并成一个自然语言字段，避免把开始/结束
    # 时间拆成两个底层 key 暴露给用户。若只有单侧日期，保持保守展示，不反推区间。
    period_start = _first_preview_value(preview, ("period_start",), label="period_start")
    period_end = _first_preview_value(preview, ("period_end",), label="period_end")
    if period_start != SAFE_PLACEHOLDER and period_end != SAFE_PLACEHOLDER:
        return f"{period_start} 至 {period_end}"
    if period_start != SAFE_PLACEHOLDER:
        return period_start
    if period_end != SAFE_PLACEHOLDER:
        return period_end
    return SAFE_PLACEHOLDER


def _failure_text(preview: Mapping[str, object]) -> str:
    reason_code = _failure_reason_code(preview)
    reason_text = _FAIL_REASON_MESSAGES.get(reason_code, "解析校验未通过")
    if _verifier_live_disabled(preview):
        return "Verifier live 模式未启用，已降级为 fake，不写入真实交易"
    work_item_id = _work_item_id(preview)
    if work_item_id is not None:
        return (
            f"{reason_text}{_reason_suffix(reason_code)}。\n"
            f"已登记到 Pending（work_item_id={work_item_id}）；请前往 Pending 处理后重试\n"
            "未生成业务结果"
        )
    if reason_code == "NON_VOUCHER_DOCUMENT":
        return (
            f"{reason_text}（{reason_code}）。\n"
            "未生成正式业务结果；复核服务不可用，"
            "请联系管理员或稍后重试。"
        )
    if reason_code:
        return (
            f"{reason_text}（{reason_code}）。\n"
            "解析完成但复核服务不可用 / checker FAIL，未写入交易；请联系管理员或稍后重试\n"
            "未生成业务结果"
        )
    return (
        f"{reason_text}。\n"
        "解析完成但复核服务不可用 / checker FAIL，未写入交易；请联系管理员或稍后重试\n"
        "未生成业务结果"
    )


def _reason_suffix(reason_code: str) -> str:
    return f"（{reason_code}）" if reason_code else ""


def _work_item_id(preview: Mapping[str, object]) -> str | None:
    # AI 编辑注释：聊天层只能消费 worker/Task Inbox 已持久化后的 work_item_id。
    # 不允许根据失败原因自行承诺 Pending，否则会再次出现“文案指向 Pending、
    # Inbox 没有 durable work_item”的分叉。
    for key in ("work_item_id", "pending_work_item_id"):
        value = preview.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _verifier_live_disabled(preview: Mapping[str, object]) -> bool:
    value = preview.get("verifier_live_disabled")
    if isinstance(value, bool):
        return value
    provider_mode = preview.get("verifier_provider_mode")
    return isinstance(provider_mode, str) and provider_mode.strip().casefold() == "fake"


def _failure_reason_code(preview: Mapping[str, object]) -> str:
    reason_codes = _failure_reason_codes(preview)
    if not reason_codes:
        return ""
    return _sort_failure_reason_codes(reason_codes)[0]


def _failure_reason_codes(preview: Mapping[str, object]) -> list[str]:
    reason_codes: list[str] = []
    for key in ("primary_reason_code", "reason_code"):
        reason_code = _text(preview.get(key)).strip()
        if reason_code and reason_code not in reason_codes:
            reason_codes.append(reason_code)
    reasons = preview.get("failure_reasons")
    if not isinstance(reasons, Sequence) or isinstance(reasons, (str, bytes, bytearray)):
        return reason_codes
    for item in reasons:
        if not isinstance(item, Mapping):
            continue
        code = _text(item.get("code")).strip()
        if code and code not in reason_codes:
            reason_codes.append(code)
    return reason_codes


def _sort_failure_reason_codes(reason_codes: Sequence[str]) -> list[str]:
    return [
        reason_code
        for _, reason_code in sorted(
            enumerate(reason_codes),
            key=lambda item: (
                _VISIBLE_FAILURE_REASON_RANK.get(
                    item[1],
                    len(_VISIBLE_FAILURE_REASON_RANK),
                ),
                item[0],
            ),
        )
    ]


def _issue_lines(value: object) -> list[str]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        return [f"- {SAFE_PLACEHOLDER}"]

    lines: list[str] = []
    for item in value:
        if isinstance(item, Mapping):
            code = _display_value(item.get("code"))
            message = _display_value(item.get("msg"))
            if code == SAFE_PLACEHOLDER and message == SAFE_PLACEHOLDER:
                continue
            if code == SAFE_PLACEHOLDER:
                lines.append(f"- {message}")
            elif message == SAFE_PLACEHOLDER or message == code:
                lines.append(f"- {code}")
            else:
                lines.append(f"- {code}: {message}")
            continue
        text = _display_value(item)
        if text != SAFE_PLACEHOLDER:
            lines.append(f"- {text}")
    return lines or [f"- {SAFE_PLACEHOLDER}"]


def _l6_text(value: object) -> str | None:
    if isinstance(value, str):
        text = _scrub_banned_text(value.strip())
        return text or None
    if not isinstance(value, Mapping):
        return None
    for key in ("text", "summary_text", "content", "body", "message"):
        raw_value = value.get(key)
        if isinstance(raw_value, str) and raw_value.strip():
            return _scrub_banned_text(raw_value.strip())
    return None


def _is_invoice_preview(reply_kind: str, preview: Mapping[str, object]) -> bool:
    normalized_kind = reply_kind.strip().lower()
    return "ocr" in normalized_kind and not (
        "bank" in normalized_kind or "period_start" in preview or "total_debit" in preview
    )


def _is_bank_preview(reply_kind: str, preview: Mapping[str, object]) -> bool:
    normalized_kind = reply_kind.strip().lower()
    return "bank" in normalized_kind or "period_start" in preview or "total_debit" in preview


def _scrub_invoice_pass_l6_text(text: str | None) -> str | None:
    if text is None:
        return None
    # 中文注释：历史 L6 PASS 模板会把自动确认结果继续说成“待复核 / 仍需 checker /
    # Pending 继续处理”。OCR PASS 无 work_item 时这些词会和审批卡主动作冲突，
    # 所以只在 invoice PASS 展示路径收敛为“已识别证据但未提交/未入 PRD09”。
    replacements = {
        "待复核": "可作为已识别证据展示",
        "仍需 checker / 人工复核": "不代表已提交审批或进入 PRD09",
        "仍需 checker": "不代表已提交审批或进入 PRD09",
        "人工复核": "核实",
        "若系统已登记 work_item，请从 Pending 继续处理。": "",
        "若系统已登记 work_item，请从 Pending 继续处理": "",
        "Pending": "任务详情",
    }
    scrubbed = text
    for source, target in replacements.items():
        scrubbed = scrubbed.replace(source, target)
    scrubbed = " ".join(scrubbed.split())
    return scrubbed or None


def _display_amount_ttc(value: object, preview: Mapping[str, object]) -> str:
    amount_text = _display_major_amount(value)
    if amount_text == SAFE_PLACEHOLDER:
        return SAFE_PLACEHOLDER
    currency = _currency_text(preview)
    if currency is None:
        return amount_text
    return f"{amount_text} {currency}"


def _display_major_amount(value: object) -> str:
    decimal_value = _decimal_value(value)
    if decimal_value is not None:
        return str(decimal_value.quantize(Decimal("0.01")))
    return _display_value(value)


def _currency_text(preview: Mapping[str, object]) -> str | None:
    currency = _display_value(preview.get("currency"))
    return None if currency == SAFE_PLACEHOLDER else currency


def _decimal_value(value: object) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float, Decimal)):
        return Decimal(str(value))
    text = str(value).strip()
    if not text:
        return None
    normalized = (
        text.replace("\u202f", "")
        .replace("\xa0", "")
        .replace(" ", "")
        .replace("€", "")
        .replace("EUR", "")
        .replace("eur", "")
        .replace(",", ".")
    )
    try:
        return Decimal(normalized)
    except (InvalidOperation, ValueError):
        return None


def _display_value(value: object) -> str:
    text = _text(value).strip()
    if not text:
        return SAFE_PLACEHOLDER
    return _scrub_banned_text(text)


def _text(value: object) -> str:
    if value is None:
        return ""
    return str(value)


def _cap_text(text: str) -> str:
    scrubbed = _scrub_banned_text(text)
    if len(scrubbed) <= MAX_CHAT_TEXT_LENGTH:
        return scrubbed
    allowed_prefix_length = MAX_CHAT_TEXT_LENGTH - len(TRUNCATION_SUFFIX)
    return f"{scrubbed[:allowed_prefix_length].rstrip()}{TRUNCATION_SUFFIX}"


def _scrub_banned_text(text: str) -> str:
    scrubbed = text
    for banned_text, replacement in _BANNED_REPLACEMENTS.items():
        scrubbed = scrubbed.replace(banned_text, replacement)
    return scrubbed
