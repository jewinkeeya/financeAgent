from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from keeya_skills.ingestion.bank_statement_parser import ParseOutput

PipelineStatus = Literal["parsed", "needs_human_review"]
TextSource = Literal["pdf_text_layer", "ocr_fallback"]

SCANNED_PDF_VISUAL_FALLBACK = "SCANNED_PDF_VISUAL_FALLBACK"
SCANNED_PDF_VISUAL_EMPTY = "SCANNED_PDF_VISUAL_EMPTY"
SCANNED_PDF_NO_TABLE = "SCANNED_PDF_NO_TABLE"


@dataclass(frozen=True, slots=True)
class BankStatementPipelineOutcome:
    status: PipelineStatus
    parse_output: ParseOutput | None
    reason: str | None = None
    text_source: TextSource | None = None
    ocr_metadata: Mapping[str, object] | None = None
    warnings: tuple[Mapping[str, object], ...] = ()


def parsed_bank_statement_outcome(
    *,
    parse_output: ParseOutput,
    text_source: TextSource,
    ocr_metadata: Mapping[str, object] | None = None,
    warnings: Sequence[Mapping[str, object]] = (),
) -> BankStatementPipelineOutcome:
    # 该 outcome 只描述 skill 内部“已获得可解析文本并完成 parser”的执行状态。
    # 它不代表银行流水已经通过 checker、人工确认或可进入 PRD09 下游，避免把 OCR/raw
    # extraction 误标成业务可信结果。
    return BankStatementPipelineOutcome(
        status="parsed",
        parse_output=parse_output,
        text_source=text_source,
        ocr_metadata=dict(ocr_metadata) if ocr_metadata is not None else None,
        warnings=tuple(dict(warning) for warning in warnings),
    )


def needs_human_review_outcome(
    *,
    reason: str,
    warnings: Sequence[Mapping[str, object]] = (),
) -> BankStatementPipelineOutcome:
    # `needs_human_review` 是 skills 层局部 outcome，不新增 domain enum、
    # 不写任务状态机，也不暗示已经完成失败持久化；调用方仍需在允许范围内映射人工处理。
    return BankStatementPipelineOutcome(
        status="needs_human_review",
        parse_output=None,
        reason=reason,
        warnings=tuple(dict(warning) for warning in warnings),
    )


def scanned_pdf_visual_fallback_outcome(
    *,
    parse_output: ParseOutput,
    ocr_metadata: Mapping[str, object] | None = None,
    warnings: Sequence[Mapping[str, object]] = (),
) -> BankStatementPipelineOutcome:
    # 中文注释：该 outcome 表示扫描 PDF 已经通过视觉兜底形成 raw extraction，
    # 但可信边界仍在后续 parser/checker/确认链路；这里不表达 confirmed_value
    # 或 PRD09 可消费事实。
    metadata: dict[str, object] = {"reason_code": SCANNED_PDF_VISUAL_FALLBACK}
    if ocr_metadata is not None:
        metadata.update(dict(ocr_metadata))
    return parsed_bank_statement_outcome(
        parse_output=parse_output,
        text_source="ocr_fallback",
        ocr_metadata=metadata,
        warnings=warnings,
    )


def scanned_pdf_visual_empty_outcome(
    *,
    warnings: Sequence[Mapping[str, object]] = (),
) -> BankStatementPipelineOutcome:
    # 中文注释：视觉 provider 完成但没有可用文字/行级表格时，必须 fail closed，
    # 不继续猜测银行流水格式，也不退回 invoice OCR 链路。
    return needs_human_review_outcome(
        reason=SCANNED_PDF_VISUAL_EMPTY,
        warnings=warnings,
    )


def scanned_pdf_no_table_outcome(
    *,
    warnings: Sequence[Mapping[str, object]] = (),
) -> BankStatementPipelineOutcome:
    # 中文注释：provider 返回了非空内容但没有交易表结构时，保留独立 reason，
    # 让调用方能区分“抽空”和“看到了内容但不是可解析流水表”。
    return needs_human_review_outcome(
        reason=SCANNED_PDF_NO_TABLE,
        warnings=warnings,
    )
