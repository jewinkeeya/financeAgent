"""OCR Prompt L10 memory summary layer.

本模块只负责把企业级 memory recall 结果压缩成 Prompt 可消费的摘要文本。
它不写入 memory、不改变 recall API，也不把历史记忆提升为业务可信事实。
"""

from __future__ import annotations

import queue
import re
import threading
from collections.abc import Mapping
from dataclasses import dataclass

from keeya_api.memory.config import load_memory_settings
from keeya_api.memory.l10_summary import build_module_l10_summary
from keeya_api.memory.recall import TopicRecallHit, recall_topics
from keeya_api.memory.scope import MemoryScope, build_company_maintenance_scope

_MAX_RECALL_HITS_PER_TOPIC = 8
_RECALL_TIMEOUT_SECONDS = 0.2
_EMPTY_MEMORY_PLACEHOLDER = "无历史记忆"
_DEFAULT_TEMPLATE = """## Vendor 别名记忆
{{vendor_alias_memory}}

## 最近发票布局
{{invoice_layout_memory}}
"""

_EMAIL_RE = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
_IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b", re.IGNORECASE)
_LONG_NUMBER_RE = re.compile(r"\b\d{8,}\b")
_RAW_TRANSACTION_RE = re.compile(
    r"\braw_transactions?\s*[:=]\s*(?:\[[^\n;]*\]|\{[^\n;]*\}|[^\n;]*)",
    re.IGNORECASE,
)
_RAW_FIELD_RE = re.compile(
    r"\b(transaction_id|account_number|card_number)\s*[:=]\s*[^,\s;]+",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class _MemorySummaryPayload:
    vendor_alias_hits: tuple[TopicRecallHit, ...]
    invoice_layout_hits: tuple[TopicRecallHit, ...]


_RecallThreadResult = tuple[_MemorySummaryPayload | None, Exception | None]


def build_l10_correction_memory_summary(
    memory_payload: Mapping[str, object] | None,
    *,
    max_chars: int,
) -> str | None:
    """Build a sanitized non-OCR L10 correction summary."""

    # 非 OCR L10 只消费上游短时记忆提供的 correction_memory_summary。
    # 本函数不读取 memory 文件、不做 recall，也不把摘要提升为业务真相源；
    # 它只做二次脱敏、原始数据过滤和长度上限裁剪。
    if not memory_payload:
        return None
    module_hint = memory_payload.get("module_hint")
    if isinstance(module_hint, str) and module_hint.strip():
        module_summary = build_module_l10_summary(
            module_hint=module_hint,
            memory_payload=memory_payload,
            max_chars=max_chars,
        )
        if module_summary:
            return module_summary

    raw_summary = memory_payload.get("correction_memory_summary")
    if not isinstance(raw_summary, str):
        return None

    sanitized_summary = _sanitize_correction_memory_summary(raw_summary)
    if not sanitized_summary:
        return None
    return _clip_single_line(sanitized_summary, limit=max_chars)


def build_memory_summary_layer(
    company_id: str,
    task_kind: str,
    *,
    template: str | None = None,
) -> str:
    """构建 OCR L10 记忆摘要层。

    Args:
        company_id: 当前请求所属企业。记忆只按企业 scope 读取，禁止跨企业注入。
        task_kind: 当前 OCR prompt 或任务类型，用于让既有 recall runtime 做相关性筛选。
        template: manifest 声明的 L10 fragment 模板；缺失时回退到内置保守模板。

    Returns:
        已脱敏、可直接放入 `<l10_memory_summary>` 的 Markdown 摘要。
    """

    # OCR prompt build 是用户请求的同步路径，memory recall 只能作为增强
    # 信号。这里用 200ms deadline 包住现有 recall runtime；超时或异常都返回空摘要，
    # 避免历史记忆系统拖垮 OCR prompt 构建或改变业务执行结果。
    payload = _recall_with_deadline(company_id=company_id, task_kind=task_kind)
    selected_template = template.strip() if template and template.strip() else _DEFAULT_TEMPLATE
    return (
        selected_template.replace(
            "{{vendor_alias_memory}}",
            _format_topic_hits(payload.vendor_alias_hits),
        )
        .replace(
            "{{invoice_layout_memory}}",
            _format_topic_hits(payload.invoice_layout_hits),
        )
        .strip()
    )


def _recall_with_deadline(*, company_id: str, task_kind: str) -> _MemorySummaryPayload:
    result_queue: queue.Queue[_RecallThreadResult] = queue.Queue(maxsize=1)

    def _target() -> None:
        try:
            result_queue.put((_recall_company_memory(company_id, task_kind), None))
        except Exception as exc:  # noqa: BLE001 - L10 必须对 recall runtime 失败降级
            result_queue.put((None, exc))

    # 使用 daemon thread 是为了让 timeout 测试和线上慢 IO 都能快速返回。
    # 主线程不等待迟到的 recall 结果，因为 L10 只是提示词提示，不是业务真相源。
    worker = threading.Thread(target=_target, name="ocr-l10-memory-recall", daemon=True)
    worker.start()
    worker.join(_RECALL_TIMEOUT_SECONDS)
    if worker.is_alive():
        return _empty_payload()

    try:
        payload, error = result_queue.get_nowait()
    except queue.Empty:
        return _empty_payload()
    if error is not None or payload is None:
        return _empty_payload()
    return payload


def _recall_company_memory(company_id: str, task_kind: str) -> _MemorySummaryPayload:
    settings = load_memory_settings()
    if not settings.enabled or not settings.recall_enabled:
        return _empty_payload()

    scope = build_company_maintenance_scope(company_id, root=settings.root)
    return _MemorySummaryPayload(
        vendor_alias_hits=_recall_hits_for_topic(
            scope,
            topic_type="vendor_alias",
            task_kind=task_kind,
        ),
        invoice_layout_hits=_recall_hits_for_topic(
            scope,
            topic_type="invoice_layout",
            task_kind=task_kind,
        ),
    )


def _recall_hits_for_topic(
    scope: MemoryScope,
    *,
    topic_type: str,
    task_kind: str,
) -> tuple[TopicRecallHit, ...]:
    # 不新增 recall API；通过 topic 目录/slug/description/tag 中已有的
    # `vendor_alias` / `invoice_layout` 信号让现有 recall runtime 完成筛选，再在
    # 本层按 topic_type 做一次保守过滤，确保不会把其它记忆类型混进 OCR L10。
    hits = recall_topics(
        scope,
        query=f"{topic_type} {task_kind}",
        already_surfaced=set(),
        top_k=_MAX_RECALL_HITS_PER_TOPIC,
    )
    return tuple(hit for hit in hits if hit.topic_type == topic_type)[
        :_MAX_RECALL_HITS_PER_TOPIC
    ]


def _format_topic_hits(hits: tuple[TopicRecallHit, ...]) -> str:
    if not hits:
        return _EMPTY_MEMORY_PLACEHOLDER

    lines: list[str] = []
    for index, hit in enumerate(hits, start=1):
        description = _clip_single_line(_redact_sensitive_text(hit.description), limit=220)
        excerpt = _clip_single_line(_redact_sensitive_text(hit.excerpt), limit=480)
        updated_at = hit.updated_at or "unknown"
        lines.append(f"{index}. {description}")
        lines.append(
            f"   - topic={hit.slug}; updated_at={updated_at}; score={hit.score}"
        )
        if excerpt:
            lines.append(f"   - 摘要: {excerpt}")
    return "\n".join(lines)


def _redact_sensitive_text(value: str) -> str:
    # L10 只需要可复用的别名/版式线索，不需要邮件、IBAN 或长编号。
    # 先处理 IBAN，再处理长数字，避免把同一个账号拆成多个不同占位符。
    redacted = _EMAIL_RE.sub("[redacted-email]", value)
    redacted = _IBAN_RE.sub("[redacted-iban]", redacted)
    return _LONG_NUMBER_RE.sub("[redacted-number]", redacted)


def _sanitize_correction_memory_summary(value: str) -> str:
    # correction summary 来自短时记忆的压缩输出，但 prompt 注入前仍做
    # 最小化处理：逐行丢弃显式原始交易字段，再统一脱敏邮箱、IBAN 与长编号。
    safe_lines: list[str] = []
    for line in value.splitlines() or [value]:
        normalized_line = " ".join(line.split()).strip()
        if not normalized_line:
            continue
        without_raw_payload = _RAW_TRANSACTION_RE.sub(
            "[redacted-raw-transaction]",
            normalized_line,
        )
        without_raw_fields = _RAW_FIELD_RE.sub(
            "[redacted-raw-field]",
            without_raw_payload,
        )
        safe_lines.append(_redact_sensitive_text(without_raw_fields))
    return " ".join(safe_lines).strip()


def _clip_single_line(value: str, *, limit: int) -> str:
    normalized = " ".join(line.strip() for line in value.splitlines() if line.strip())
    if len(normalized) <= limit:
        return normalized
    if limit <= 3:
        return "." * limit
    return normalized[: limit - 3].rstrip() + "..."


def _empty_payload() -> _MemorySummaryPayload:
    return _MemorySummaryPayload(vendor_alias_hits=(), invoice_layout_hits=())
