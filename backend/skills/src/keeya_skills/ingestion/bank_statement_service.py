from __future__ import annotations

import base64
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from keeya_skills.context import SkillContext
from keeya_skills.ingestion.bank_statement_checker import (
    build_checker_result,
    write_bank_statement_memory_topics,
)
from keeya_skills.ingestion.bank_statement_excel_text_extractor import (
    extract_bank_statement_excel_text,
)
from keeya_skills.ingestion.bank_statement_parser import parse_bank_statement_text
from keeya_skills.ingestion.bank_statement_pdf_text_extractor import SCANNED_PDF_DETECTED
from keeya_skills.ingestion.bank_statement_visual_pdf_fallback import (
    SCANNED_PDF_NO_TABLE,
    SCANNED_PDF_VISUAL_EMPTY,
    SCANNED_PDF_VISUAL_FALLBACK,
    BankStatementVisualPdfProvider,
    run_bank_statement_visual_pdf_fallback,
)
from keeya_skills.result import SkillResult

SCANNED_PDF_UNRECOGNIZED = "SCANNED_PDF_UNRECOGNIZED"


@dataclass(frozen=True, slots=True)
class ResolvedSourceFile:
    source_file_id: str
    file_text: str | None
    file_bytes: bytes | None
    file_name: str | None
    mime_type: str | None
    resolver: str
    detected_format: str

    def snapshot(self) -> dict[str, object]:
        return {
            "source_file_id": self.source_file_id,
            "resolver": self.resolver,
            "detected_format": self.detected_format,
            "file_name": self.file_name,
            "mime_type": self.mime_type,
        }


def run_parse_bank_statement(
    context: SkillContext,
    arguments: Mapping[str, object],
) -> SkillResult:
    resolved = resolve_source_file(context=context, arguments=arguments)
    effective_file_text = resolved.file_text or ""
    precheck_reason_codes = _precheck_reason_codes(resolved)
    parser_detected_format = resolved.detected_format
    excel_extraction_payload: dict[str, object] | None = None
    ocr_fallback_payload: dict[str, object] | None = None
    ocr_fallback_used = False

    if resolved.detected_format == "xlsx":
        excel_extraction = extract_bank_statement_excel_text(
            resolved.file_bytes,
            source_filename=resolved.file_name,
            mime_type=resolved.mime_type,
        )
        excel_extraction_payload = dict(excel_extraction.trace)
        if excel_extraction.reason_code is not None:
            # 中文注释：Excel 文件虽然已通过 source_file 白名单进入银行流水任务，
            # 但 workbook/sheet/header 读取失败仍只能作为 parser/checker 的受控
            # FAIL 收口，不能回退成 CSV 文本猜测或写入部分交易。
            effective_file_text = ""
            precheck_reason_codes = [excel_extraction.reason_code]
        else:
            effective_file_text = excel_extraction.file_text
            precheck_reason_codes = []

    if precheck_reason_codes == [SCANNED_PDF_DETECTED]:
        visual_fallback_result = run_bank_statement_visual_pdf_fallback(
            pdf_bytes=resolved.file_bytes,
            source_file_id=resolved.source_file_id,
            file_name=resolved.file_name,
            provider=_visual_pdf_provider_arg(arguments),
        )
        ocr_fallback_payload = visual_fallback_result.snapshot()
        if visual_fallback_result.csv_like_text is not None:
            # 中文注释：扫描 PDF 的视觉 provider 只负责把可见表格转成 CSV-like
            # raw extraction；成功后必须切回既有 CSV parser/mapping/checker，
            # 不能在 OCR 阶段生成 confirmed_value 或跳过银行流水 checker。
            effective_file_text = visual_fallback_result.csv_like_text
            parser_detected_format = "csv"
            precheck_reason_codes = []
            ocr_fallback_used = True
        else:
            effective_file_text = ""
            precheck_reason_codes = [
                visual_fallback_result.reason_code or SCANNED_PDF_VISUAL_FALLBACK
            ]

    parse_output = parse_bank_statement_text(
        detected_format=parser_detected_format,
        file_text=effective_file_text,
        source_file_id=resolved.source_file_id,
    )
    if ocr_fallback_used and not parse_output.normalized_rows:
        # 中文注释：视觉 OCR 成功只说明 provider 看到了内容；若转换后的
        # CSV-like 文本没有任何行能进入 parser/checker，必须以专属 no-table
        # reason 收口，避免退化成普通 CSV 空交易错误。
        precheck_reason_codes = [SCANNED_PDF_NO_TABLE]
    checker = build_checker_result(
        normalized_rows=parse_output.normalized_rows,
        precheck_reason_codes=precheck_reason_codes,
    )
    duplicate_candidates = _build_duplicate_candidates(parse_output.normalized_rows)
    transactions = [dict(row.normalized_value) for row in parse_output.normalized_rows]
    statement_context = _build_statement_context(
        detected_format=resolved.detected_format,
        file_text=effective_file_text,
        normalized_rows=parse_output.normalized_rows,
        warnings=checker.reason_codes,
    )
    checker_payload = checker.snapshot()
    _apply_required_action_overrides(checker_payload)
    checker_payload["duplicate_candidates"] = duplicate_candidates
    memory_writeback_diagnostics = write_bank_statement_memory_topics(
        company_id=context.company_id,
        checker_status=str(checker_payload["verification_status"]),
        memory_writeback=_mapping_arg(arguments, "memory_writeback"),
    )

    status = "failed" if "MISSING_SOURCE_CONTENT" in precheck_reason_codes else "succeeded"
    payload: dict[str, object] = {
        "message": checker_payload["checker_message"],
        "source_file": resolved.snapshot(),
        "raw_rows": [row.snapshot() for row in parse_output.raw_rows],
        "normalized_rows": [row.snapshot() for row in parse_output.normalized_rows],
        "transactions": transactions,
        "checker": checker_payload,
        "duplicate_candidates": duplicate_candidates,
        "context": statement_context,
    }
    # 中文注释：银行流水解析成功只说明当前文件结构可用，不代表该格式可长期复用。
    # 因此只有显式 approved/verifier-approved 的 `memory_writeback` 才会产生 topic 写回诊断。
    if memory_writeback_diagnostics:
        payload["memory_writeback"] = list(memory_writeback_diagnostics)
    if ocr_fallback_payload is not None:
        payload["ocr_fallback"] = ocr_fallback_payload
    if excel_extraction_payload is not None:
        payload["excel_extraction"] = excel_extraction_payload

    return SkillResult(
        skill="ingestion",
        action="parse_bank_statement",
        status=status,
        payload=payload,
    )


def resolve_source_file(
    *,
    context: SkillContext,
    arguments: Mapping[str, object],
) -> ResolvedSourceFile:
    source_file_id = _first_str(arguments.get("source_file_id"), arguments.get("file_id"))
    metadata_source = context.metadata.get("source_file")
    metadata_mapping = metadata_source if isinstance(metadata_source, Mapping) else None

    resolved_source_file_id = (
        source_file_id or _mapping_str(metadata_mapping, "source_file_id") or "unknown"
    )

    file_text = _first_str(arguments.get("file_text"))
    if file_text is not None:
        resolver = "arguments.file_text"
    else:
        file_text = _mapping_str(metadata_mapping, "file_text")
        resolver = "context.metadata.source_file" if file_text is not None else "missing"

    file_bytes = _bytes_arg(arguments.get("file_bytes"))
    if file_bytes is None:
        file_bytes_base64 = _first_str(
            arguments.get("file_bytes_base64"),
            _mapping_str(metadata_mapping, "file_bytes_base64"),
        )
        file_bytes = _decode_base64_bytes(file_bytes_base64)

    file_name = _first_str(arguments.get("file_name")) or _mapping_str(
        metadata_mapping,
        "file_name",
    )
    mime_type = _first_str(arguments.get("mime_type")) or _mapping_str(
        metadata_mapping,
        "mime_type",
    )

    return ResolvedSourceFile(
        source_file_id=resolved_source_file_id,
        file_text=file_text,
        file_bytes=file_bytes,
        file_name=file_name,
        mime_type=mime_type,
        resolver=resolver,
        detected_format=_detect_format(
            file_name=file_name,
            mime_type=mime_type,
            file_text=file_text,
        ),
    )


def _precheck_reason_codes(resolved: ResolvedSourceFile) -> list[str]:
    if resolved.file_text is None or resolved.file_text.strip() == "":
        return ["MISSING_SOURCE_CONTENT"]
    if resolved.detected_format == "unknown":
        return ["UNSUPPORTED_FORMAT"]
    if resolved.detected_format == "pdf":
        stripped = resolved.file_text.strip()
        if (
            stripped.startswith("%PDF")
            or stripped.startswith(SCANNED_PDF_DETECTED)
            or len(stripped) < 50
        ):
            # 中文注释：PDF 进入 service 时必须已经由 API/dispatch helper 提取 text layer。
            # 旧 `%PDF` sentinel、显式 fail-closed 标记或过短文本会先触发
            # 银行流水 OCR provider fallback；fallback 输出仍只作为 raw extraction。
            return [SCANNED_PDF_DETECTED]
    return []


def _detect_format(*, file_name: str | None, mime_type: str | None, file_text: str | None) -> str:
    lowered_name = (file_name or "").lower()
    lowered_mime_type = (mime_type or "").lower()
    preview = (file_text or "").lstrip()
    mime_without_parameters = lowered_mime_type.split(";", maxsplit=1)[0].strip()

    if lowered_name.endswith(".pdf") or "pdf" in lowered_mime_type or preview.startswith("%PDF"):
        return "pdf"
    if _is_unsupported_text_wrapper(
        lowered_name=lowered_name,
        mime_without_parameters=mime_without_parameters,
    ):
        # 中文注释：QIF/TSV/TXT/text/plain 均不是 PRD08 银行流水主链成功入口。
        # 即使内容里有逗号、制表符或 OFX 片段，也先收口为 unknown，再由 checker
        # 给出 UNSUPPORTED_FORMAT，避免绕过上传/格式白名单。
        return "unknown"
    if lowered_name.endswith((".xls", ".xlsx")) or mime_without_parameters in {
        "application/vnd.ms-excel",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    }:
        return "xlsx"
    if lowered_name.endswith(".ofx") or "ofx" in lowered_mime_type:
        return "ofx"
    if lowered_name.endswith(".csv") or mime_without_parameters in {"text/csv", "application/csv"}:
        return "csv"
    upper_preview = preview.upper()
    if (
        upper_preview.startswith("OFXHEADER")
        or upper_preview.startswith("<?OFX")
        or "<STMTTRN>" in upper_preview
    ):
        return "ofx"
    if file_text is not None and any(separator in file_text for separator in (",", ";", "\t")):
        return "csv"
    return "unknown"


def _is_unsupported_text_wrapper(
    *,
    lowered_name: str,
    mime_without_parameters: str,
) -> bool:
    return lowered_name.endswith((".qif", ".tsv", ".txt")) or mime_without_parameters in {
        "application/qif",
        "application/x-qif",
        "text/qif",
        "text/plain",
        "text/tab-separated-values",
    }


def _build_statement_context(
    *,
    detected_format: str,
    file_text: str,
    normalized_rows: tuple[object, ...],
    warnings: tuple[str, ...],
) -> dict[str, object]:
    transaction_dates = sorted(
        str(value)
        for row in normalized_rows
        for value in [getattr(row, "normalized_value", {}).get("transaction_date")]
        if isinstance(value, str) and value != ""
    )
    opening_balance = _extract_opening_balance(file_text)
    closing_balance = _resolve_closing_balance(
        normalized_rows=normalized_rows,
        opening_balance=opening_balance,
    )
    return {
        "source_format": detected_format,
        "statement_period_start": transaction_dates[0] if transaction_dates else None,
        "statement_period_end": transaction_dates[-1] if transaction_dates else None,
        "transaction_count": len(normalized_rows),
        "opening_balance": opening_balance,
        "closing_balance": closing_balance,
        "warnings": list(warnings),
    }


def _apply_required_action_overrides(checker_payload: dict[str, object]) -> None:
    # 中文注释：银行流水 checker 本体仍保持“只做结构判断、不决定最终动作”的边界，
    # 但当前任务要求 skill 至少把“明确无效结果”显式标成 `mark_invalid`，
    # 让 store/worker/application 三层都能看到同一份 authoritative signal。
    verification_status = str(checker_payload.get("verification_status") or "FAIL")
    failure_type = str(checker_payload.get("failure_type") or "")
    raw_reason_codes = checker_payload.get("reason_codes", [])
    reason_code_values = (
        raw_reason_codes
        if isinstance(raw_reason_codes, Sequence) and not isinstance(raw_reason_codes, str)
        else []
    )
    reason_codes = {
        str(reason_code)
        for reason_code in reason_code_values
        if isinstance(reason_code, str)
    }
    if verification_status != "FAIL":
        checker_payload["required_action_type"] = None
        return

    if reason_codes & {
        SCANNED_PDF_VISUAL_FALLBACK,
        SCANNED_PDF_VISUAL_EMPTY,
        SCANNED_PDF_NO_TABLE,
    }:
        # 中文注释：三类视觉 fallback 失败都表示扫描 PDF 本轮无法形成可用流水
        # 输入；动作层面应沿用“标记无效/替换文件”的 fail-closed 语义，但 reason
        # code 保留更细粒度的 provider empty/no-table/fallback 诊断。
        checker_payload["required_action_type"] = "mark_invalid"
        return

    if failure_type in {"file_quality", "input_not_supported"}:
        checker_payload["required_action_type"] = "mark_invalid"
        return

    checker_payload["required_action_type"] = None


def _build_duplicate_candidates(normalized_rows: tuple[object, ...]) -> list[dict[str, object]]:
    row_groups: dict[tuple[str, ...], list[int]] = {}
    snapshots: list[dict[str, object]] = []
    for index, row in enumerate(normalized_rows):
        normalized_value = getattr(row, "normalized_value", {})
        if not isinstance(normalized_value, Mapping):
            continue
        snapshot = {str(key): value for key, value in normalized_value.items()}
        snapshots.append(snapshot)
        fingerprint = (
            str(snapshot.get("transaction_date")),
            str(snapshot.get("amount")),
            str(snapshot.get("currency")),
            str(snapshot.get("counterparty")),
            str(snapshot.get("description")),
            str(snapshot.get("reference")),
            str(snapshot.get("original_currency_amount")),
        )
        row_groups.setdefault(fingerprint, []).append(index)

    duplicate_candidates: list[dict[str, object]] = []
    for indexes in row_groups.values():
        if len(indexes) < 2:
            continue
        first_row = snapshots[indexes[0]]
        # 中文注释：这里的 `duplicate_candidates` 只是把“同一份文件内明显重复的行”
        # 暴露给上层做 deterministic 处理，不直接下结论为 `resolve_duplicate`，
        # 以免和 store 的跨文件精确匹配预检形成两套动作来源。
        duplicate_candidates.append(
            {
                "evidence_type": "intra_file_exact_duplicate",
                "duplicate_count": len(indexes),
                "row_indexes": indexes,
                "matched_row_fingerprints": [first_row],
            }
        )
    return duplicate_candidates


def _extract_opening_balance(file_text: str) -> float | None:
    match = re.search(
        r"opening balance\s+(?P<amount>[+-]?\d+(?:[.,]\d{1,2})?)",
        file_text,
        re.IGNORECASE,
    )
    if match is None:
        return None
    return _parse_amount(match.group("amount"))


def _resolve_closing_balance(
    *,
    normalized_rows: tuple[object, ...],
    opening_balance: float | None,
) -> float | None:
    for row in reversed(normalized_rows):
        balance = getattr(row, "normalized_value", {}).get("balance")
        if isinstance(balance, float | int):
            return round(float(balance), 2)

    if opening_balance is None:
        return None

    amounts: list[float] = []
    for row in normalized_rows:
        amount = getattr(row, "normalized_value", {}).get("amount")
        if not isinstance(amount, float | int):
            return None
        amounts.append(float(amount))
    return round(opening_balance + sum(amounts), 2)


def _parse_amount(value: str | None) -> float | None:
    if value is None:
        return None
    compact = value.replace("\u00a0", " ").replace(" ", "")
    compact = compact.replace("EUR", "").replace("€", "")
    if not compact:
        return None

    if "," in compact and "." in compact:
        if compact.rfind(",") > compact.rfind("."):
            compact = compact.replace(".", "").replace(",", ".")
        else:
            compact = compact.replace(",", "")
    elif compact.count(",") == 1 and compact.count(".") == 0:
        compact = compact.replace(",", ".")
    else:
        compact = compact.replace(",", "")

    try:
        return float(compact)
    except ValueError:
        return None


def _mapping_str(mapping: Mapping[str, object] | None, key: str) -> str | None:
    if mapping is None:
        return None
    value = mapping.get(key)
    return value if isinstance(value, str) and value != "" else None


def _mapping_arg(arguments: Mapping[str, object], key: str) -> Mapping[str, object] | None:
    value = arguments.get(key)
    return value if isinstance(value, Mapping) else None


def _visual_pdf_provider_arg(
    arguments: Mapping[str, object],
) -> BankStatementVisualPdfProvider | None:
    value = arguments.get("_visual_pdf_provider")
    if value is None:
        return None
    # 中文注释：该窄口只用于单元测试或内部运行时注入 fake visual provider，
    # 生产 JSON 参数无法携带可调用对象；若误传普通对象则继续使用默认 provider，
    # 避免外部输入控制 OCR 执行路径。
    extractor = getattr(value, "extract_bank_statement_pdf", None)
    if callable(extractor):
        return value  # type: ignore[return-value]
    return None


def _bytes_arg(value: object) -> bytes | None:
    return value if isinstance(value, bytes) and value else None


def _decode_base64_bytes(value: str | None) -> bytes | None:
    if value is None:
        return None
    try:
        decoded = base64.b64decode(value.encode("ascii"), validate=True)
    except (ValueError, UnicodeEncodeError):
        return None
    return decoded or None


def _first_str(*values: object) -> str | None:
    for value in values:
        if isinstance(value, str) and value != "":
            return value
    return None
