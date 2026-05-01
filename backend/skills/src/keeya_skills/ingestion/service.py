from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import cast

from keeya_skills.context import SkillContext
from keeya_skills.ingestion import invoice_ocr_provider
from keeya_skills.ingestion.invoice_document_type_matrix import (
    classify_document_type,
    has_non_voucher_document_evidence,
)
from keeya_skills.ingestion.invoice_ocr_checker import (
    run_invoice_ocr_checker,
    write_invoice_ocr_memory_topics,
)
from keeya_skills.ingestion.invoice_service_confirmation import (
    _build_confirmation_message,
    _confirmed_fields,
    _resolve_confirmation_status,
    _resolve_override_by,
    _resolve_override_reason,
)
from keeya_skills.ingestion.invoice_service_provider_trace import (
    _provider_injectable_raw_values,
    _provider_language_hints,
    _provider_mime_type,
    _provider_prompt_ref,
    _provider_prompt_version,
    _provider_source_file_path,
    _provider_trace,
    _skipped_provider_trace,
)
from keeya_skills.ingestion.invoice_service_values import (
    INVOICE_VALUE_KEYS,
    MAPPING_SOURCE_KEYS,
    TEXT_SOURCE_KEYS,
    _backfill_raw_values,
    _build_checker_inputs,
    _build_raw_invoice_values,
    _build_raw_invoice_values_with_evidence,
    _has_material_invoice_value,
    _mapping_arg,
    _merge_invoice_values,
    _missing_core_fields,
    _normalize_invoice_value_overrides,
    _normalize_invoice_values,
    _normalize_legal_risk_flags,
    _RawInvoiceValuesResult,
    _resolve_amount_triangle_ok,
    _resolve_source_file_id,
    _string_arg,
)
from keeya_skills.ingestion.invoice_xlsx_extractor import (
    EXCEL_PARSE_FAIL,
    INVOICE_XLSX_AMBIGUOUS_LAYOUT,
    INVOICE_XLSX_NO_INVOICE_FIELDS,
    extract_invoice_fields_from_xlsx,
    is_invoice_excel_mime_type,
)

SKILL_NAME = "ingestion"
OCR_CHECKER_NAME = "invoice_parse_checker"

AUTO_CONFIRM_DECISION = "auto_confirm"
REQUIRES_REVIEW_DECISION = "requires_review"
HARD_FAIL_DECISION = "hard_fail"

PASS_STATUS = "PASS"
WARN_STATUS = "WARN"
FAIL_STATUS = "FAIL"
_CHECKER_DOCUMENT_EVIDENCE_KEYS = (
    "document_type",
    "document_kind",
    "document_title",
    "document_text",
    "ocr_text",
    "ocr_raw_text",
    "text_content",
    "title",
)
_CHECKER_TEXT_EVIDENCE_KEYS = (
    "document_title",
    "document_text",
    "ocr_text",
    "ocr_raw_text",
    "text_content",
    "title",
)
_DOCUMENT_KIND_EVIDENCE_KEYS = ("document_type", "document_kind")
_PROVIDER_NON_CORE_FALLBACK_THRESHOLD = 2
_PROVIDER_NORMALIZED_GUARD_KEYS = frozenset(
    {
        "invoice_date",
        "due_date",
        "amount_ht",
        "tva_rate",
        "tva_amount",
        "amount_ttc",
        "currency",
        "document_kind",
        "line_items",
    }
)
_EXCEL_PARSER_FAILURE_REASON_CODES = frozenset(
    {
        EXCEL_PARSE_FAIL,
        INVOICE_XLSX_NO_INVOICE_FIELDS,
        INVOICE_XLSX_AMBIGUOUS_LAYOUT,
    }
)

__all__ = [
    "INVOICE_VALUE_KEYS",
    "MAPPING_SOURCE_KEYS",
    "TEXT_SOURCE_KEYS",
    "build_confirm_parsed_fields_payload",
    "build_invoice_checker_decision",
    "build_parse_invoice_payload",
    "build_placeholder_message",
    "build_placeholder_payload",
]


def build_placeholder_message(function_name: str) -> str:
    return (
        f"{function_name} is scaffolded in the {SKILL_NAME} skill and must be "
        "implemented with deterministic parsing and persistence logic."
    )


def build_placeholder_payload(
    function_name: str,
    context: SkillContext,
    arguments: Mapping[str, object],
) -> dict[str, object]:
    return {
        "message": build_placeholder_message(function_name),
        "context": context.snapshot(),
        "requested_arguments": dict(arguments),
    }


def build_parse_invoice_payload(
    context: SkillContext,
    arguments: Mapping[str, object],
) -> dict[str, object]:
    source_file_id = _resolve_source_file_id(arguments, context)
    raw_values_result = _build_raw_invoice_values_with_evidence(arguments)
    raw_values = raw_values_result.raw_values
    normalized_value_overrides = _mapping_arg(arguments, "normalized_values")
    excel_extraction = None
    if _should_parse_invoice_excel(arguments, context):
        excel_extraction = extract_invoice_fields_from_xlsx(
            _excel_source_file_bytes(arguments, context),
            source_filename=_excel_source_filename(arguments, context),
            mime_type=_provider_mime_type(arguments, context),
        )
        # 中文注释：结构化 Excel parser 只把单元格候选值写入 raw_values。
        # 即使命中完整发票字段，也不能在 parse 阶段生成 confirmed_values；
        # 后续可信晋升仍必须经过同一 normalization/checker/runtime 路径。
        if _has_material_invoice_value(excel_extraction.raw_values):
            raw_values.update(excel_extraction.raw_values)
    normalized_values = _normalize_invoice_values(raw_values)
    if normalized_value_overrides is not None:
        normalized_values.update(_normalize_invoice_value_overrides(normalized_value_overrides))
        _backfill_raw_values(raw_values, normalized_value_overrides)
    _reconcile_deterministic_document_kind(
        normalized_values=normalized_values,
        raw_values=raw_values,
        arguments=arguments,
        normalized_value_overrides=normalized_value_overrides,
    )
    if excel_extraction is not None:
        provider_trace = _annotated_provider_trace(
            excel_extraction.trace,
            provider_call_status="skipped",
            skip_reason="deterministic_xlsx_parse",
            deterministic_parse_source="deterministic_xlsx_parse",
        )
    else:
        provider_trace = _annotated_provider_trace(
            _skipped_provider_trace(arguments, context),
            provider_call_status="skipped",
            skip_reason=_provider_skip_reason(
                arguments=arguments,
                context=context,
                raw_values=raw_values,
                normalized_value_overrides=normalized_value_overrides,
            ),
            deterministic_parse_source=_deterministic_parse_source(
                arguments=arguments,
                context=context,
                raw_values=raw_values,
                normalized_value_overrides=normalized_value_overrides,
            ),
        )
    if excel_extraction is None and _should_call_invoice_ocr_provider(
        arguments=arguments,
        context=context,
        raw_values=raw_values,
        normalized_values=normalized_values,
        normalized_value_overrides=normalized_value_overrides,
    ):
        # 中文注释：视觉 provider 是“补识别”通道，不是覆盖确定性解析的第二裁判。
        # 这里允许它在核心字段缺失或多个可补 WARN 缺口时介入，但 provider 结果
        # 仍然只作为 raw 候选进入 normalization/checker，不能写入 confirmed_values。
        provider_result = invoice_ocr_provider.extract_invoice_fields(
            source_file_path=_provider_source_file_path(arguments, context),
            mime_type=_provider_mime_type(arguments, context),
            language_hints=_provider_language_hints(arguments, context),
            prompt_ref=_provider_prompt_ref(arguments, context),
            prompt_version=_provider_prompt_version(arguments, context),
        )
        provider_raw_values = _provider_injectable_raw_values(provider_result.raw_values)
        provider_trace = _annotated_provider_trace(
            _provider_trace(provider_result, provider_raw_values),
            provider_call_status=_provider_call_status(provider_result),
            skip_reason=None,
            deterministic_parse_source=None,
        )
        provider_missing_values = _provider_missing_candidate_values(
            provider_raw_values=provider_raw_values,
            raw_values=raw_values,
            normalized_values=normalized_values,
        )
        if provider_result.error_code is None and _has_material_invoice_value(
            provider_missing_values
        ):
            provider_evidence = _merge_invoice_values(raw_values, provider_missing_values)
            if provider_evidence is not None:
                raw_values_result = _RawInvoiceValuesResult(
                    raw_values=raw_values,
                    multipage_evidence=provider_evidence,
                )
            normalized_values = _normalize_invoice_values(raw_values)
            if normalized_value_overrides is not None:
                normalized_values.update(_normalize_invoice_value_overrides(normalized_value_overrides))
                _backfill_raw_values(raw_values, normalized_value_overrides)
            _reconcile_deterministic_document_kind(
                normalized_values=normalized_values,
                raw_values=raw_values,
                arguments=arguments,
                normalized_value_overrides=normalized_value_overrides,
            )

    # 中文注释：parse 阶段只能产出 OCR 候选值。即使调用参数夹带
    # confirmed_values，也必须保持空对象；自动确认由后端 runtime 在 checker PASS
    # 后从 normalized_values deterministic promotion 生成。
    confirmed_values: dict[str, object] = {}
    missing_core_fields = _missing_core_fields(normalized_values)
    legal_risk_flags = _normalize_legal_risk_flags(arguments.get("legal_risk_flags"))
    amount_triangle_ok = _resolve_amount_triangle_ok(
        explicit_value=arguments.get("amount_triangle_ok"),
        normalized_values=normalized_values,
    )
    document_kind = _string_arg(normalized_values, "document_kind")
    checker = build_invoice_checker_decision(
        normalized_values,
        legal_risk_flags=legal_risk_flags,
        amount_triangle_ok=amount_triangle_ok,
        document_kind=document_kind,
        document_evidence=_checker_document_evidence(
            arguments=arguments,
            raw_values=raw_values,
            normalized_values=normalized_values,
        ),
    )
    checker = _with_excel_parser_failure_reason(
        checker,
        reason_code=excel_extraction.reason_code if excel_extraction is not None else None,
    )
    if raw_values_result.multipage_evidence is not None:
        checker["multipage_evidence"] = raw_values_result.multipage_evidence
    follow_up_action = cast(str | None, checker["required_action_type"])
    memory_writeback_diagnostics = write_invoice_ocr_memory_topics(
        company_id=context.company_id,
        checker_status=cast(str, checker["verification_status"]),
        memory_writeback=_mapping_arg(arguments, "memory_writeback"),
    )
    payload: dict[str, object] = {
        "message": _build_parse_message(
            verification_status=cast(str, checker["verification_status"]),
            follow_up_action=follow_up_action,
        ),
        "source_file_id": source_file_id,
        "raw_values": raw_values,
        "normalized_values": normalized_values,
        "normalization_summary": {
            "normalized_fields": sorted(
                key
                for key, value in normalized_values.items()
                if value is not None and value != [] and value != {}
            ),
            "missing_core_fields": missing_core_fields,
            "document_kind": normalized_values["document_kind"],
        },
        "checker_inputs": _build_checker_inputs(
            normalized_values=normalized_values,
            source_file_id=source_file_id,
            legal_risk_flags=legal_risk_flags,
            missing_core_fields=missing_core_fields,
            amount_triangle_ok=amount_triangle_ok,
        ),
        "confirmed_values": confirmed_values,
        "checker": checker,
        "ocr_provider_trace": provider_trace,
        # 中文注释：保留单数 `ocr_provider_trace` 给既有调用方，同时新增列表形态
        # 让 provider failure 能作为一条独立 trace 明确落地。该列表只承载
        # provider 诊断，不改变 raw/normalized/confirmed 三层值可信边界。
        "provider_traces": [provider_trace],
    }
    # 中文注释：parse 阶段只透传显式 approved 的 memory_writeback 诊断。
    # 单纯 OCR PASS/WARN 不会自动沉淀长期 topic，避免违反 PRD 的“不可推断即写入”。
    if memory_writeback_diagnostics:
        payload["memory_writeback"] = list(memory_writeback_diagnostics)
    return _json_safe_payload(payload)


def _json_safe_payload(payload: Mapping[str, object]) -> dict[str, object]:
    """把 skill 输出收敛成 worker 可直接写入 JSON 元数据的结构。"""

    return cast(dict[str, object], _json_safe_value(payload))


def _json_safe_value(value: object) -> object:
    # 中文注释：Excel 单元格库会把日期单元格解析为 Python date/datetime。
    # 内部 normalization/checker 可以吃这些对象，但 worker 会把完整 skill payload
    # 写入 JSON 结果元数据；因此只在对外 payload 边界递归转 ISO 字符串，避免改变
    # 上游字段抽取和 checker 判断口径。
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {
            str(item_key): _json_safe_value(item_value)
            for item_key, item_value in value.items()
        }
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [_json_safe_value(item) for item in value]
    return value


def build_confirm_parsed_fields_payload(
    context: SkillContext,
    arguments: Mapping[str, object],
) -> dict[str, object]:
    source_file_id = _resolve_source_file_id(arguments, context)
    raw_values = _build_raw_invoice_values(arguments)
    normalized_values = _normalize_invoice_values(raw_values)
    normalized_value_overrides = _mapping_arg(arguments, "normalized_values")
    if normalized_value_overrides is not None:
        normalized_values.update(_normalize_invoice_value_overrides(normalized_value_overrides))

    confirmed_fields = _confirmed_fields(arguments)
    confirmed_values = _normalize_invoice_value_overrides(confirmed_fields)
    effective_values = dict(normalized_values)
    effective_values.update(confirmed_values)
    _reconcile_deterministic_document_kind(
        normalized_values=effective_values,
        raw_values=raw_values,
        arguments=arguments,
        normalized_value_overrides=normalized_value_overrides,
    )

    legal_risk_flags = _normalize_legal_risk_flags(arguments.get("legal_risk_flags"))
    amount_triangle_ok = _resolve_amount_triangle_ok(
        explicit_value=arguments.get("amount_triangle_ok"),
        normalized_values=effective_values,
    )
    document_kind = _string_arg(effective_values, "document_kind")
    checker = build_invoice_checker_decision(
        effective_values,
        legal_risk_flags=legal_risk_flags,
        amount_triangle_ok=amount_triangle_ok,
        document_kind=document_kind,
        document_evidence=_checker_document_evidence(
            arguments=arguments,
            raw_values=raw_values,
            normalized_values=effective_values,
        ),
    )
    verification_status = cast(str, checker["verification_status"])
    follow_up_action = cast(str | None, checker["required_action_type"])
    confirmation_status = _resolve_confirmation_status(
        arguments=arguments,
        confirmed_values=confirmed_values,
        verification_status=verification_status,
    )
    override_by = _resolve_override_by(arguments, context)
    override_reason = _resolve_override_reason(arguments)
    override_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    memory_writeback_diagnostics = write_invoice_ocr_memory_topics(
        company_id=context.company_id,
        checker_status=verification_status,
        memory_writeback=_mapping_arg(arguments, "memory_writeback"),
    )

    payload: dict[str, object] = {
        "message": _build_confirmation_message(
            confirmation_status=confirmation_status,
            verification_status=verification_status,
        ),
        "source_file_id": source_file_id,
        "confirmation_status": confirmation_status,
        "confirmed_fields": confirmed_fields,
        "confirmed_values": confirmed_values,
        "override_by": override_by,
        "override_at": override_at,
        "override_reason": override_reason,
        "verification_status": verification_status,
        "follow_up_action": follow_up_action,
        "checker": checker,
    }
    # 中文注释：字段确认只确认当前凭证值，不自动代表“以后沿用”。
    # 只有调用方显式传入 approved memory_writeback 时，才会写供应商别名或版式记忆。
    if memory_writeback_diagnostics:
        payload["memory_writeback"] = list(memory_writeback_diagnostics)
    return payload


def build_invoice_checker_decision(
    normalized_values: Mapping[str, object],
    *,
    legal_risk_flags: Sequence[str] | None,
    amount_triangle_ok: bool | None,
    document_kind: str | None,
    document_evidence: Mapping[str, object] | None = None,
) -> dict[str, object]:
    checker_input = dict(normalized_values)
    if document_evidence is not None:
        # 中文注释：checker 需要看到 OCR 文本里的“转账证明/提现截图”等证据，
        # 但这些证据不能进入 confirmed_values 或改写 normalized schema。这里仅在
        # checker_input 旁路补齐 document evidence，保持业务真相源边界不变。
        _merge_checker_document_evidence(checker_input, document_evidence)
    if document_kind is not None:
        checker_input["document_kind"] = document_kind
    checker_result = run_invoice_ocr_checker(
        checker_input,
        legal_risk_flags=legal_risk_flags,
        amount_triangle_ok=amount_triangle_ok,
    )
    snapshot = checker_result.snapshot()
    verification_status = str(snapshot["status"])
    return {
        "checker_name": str(snapshot["checker_name"]),
        "decision": _decision_for_checker_status(verification_status),
        "verification_status": verification_status,
        "reason_codes": list(cast(list[str], snapshot["reason_codes"])),
        "required_action_type": snapshot["required_action_type"],
        "failure_type": snapshot["failure_type"],
        "checker_message": snapshot["summary"],
    }


def _checker_document_evidence(
    *,
    arguments: Mapping[str, object],
    raw_values: Mapping[str, object],
    normalized_values: Mapping[str, object],
) -> dict[str, object]:
    evidence: dict[str, object] = {}
    for source in _checker_document_evidence_sources(
        arguments=arguments,
        raw_values=raw_values,
        normalized_values=normalized_values,
    ):
        _merge_checker_document_evidence(evidence, source)
    _prefer_formal_candidate_document_kind(
        evidence=evidence,
        normalized_values=normalized_values,
    )
    return evidence


def _with_excel_parser_failure_reason(
    checker: dict[str, object],
    *,
    reason_code: str | None,
) -> dict[str, object]:
    if reason_code is None or reason_code not in _EXCEL_PARSER_FAILURE_REASON_CODES:
        return checker

    # 中文注释：Excel 结构化解析失败是文件进入链路前的主失败事实。
    # 既有 checker 仍保留核心字段/法务等派生诊断，但 worker/UI 持久化只能读取
    # checker.reason_codes，因此这里把 Excel 专属码提升为主 reason_code。
    reason_codes = _prepend_reason_code(reason_code, checker.get("reason_codes"))
    resolved_checker = dict(checker)
    resolved_checker["decision"] = HARD_FAIL_DECISION
    resolved_checker["verification_status"] = FAIL_STATUS
    resolved_checker["reason_codes"] = reason_codes
    resolved_checker["required_action_type"] = "upload_missing_file"
    resolved_checker["failure_type"] = "file_quality"
    resolved_checker["checker_message"] = (
        "invoice OCR checker failed validation: " + ", ".join(reason_codes)
    )
    return resolved_checker


def _prepend_reason_code(
    reason_code: str,
    existing_reason_codes: object,
) -> list[str]:
    resolved = [reason_code]
    if not isinstance(existing_reason_codes, Sequence) or isinstance(
        existing_reason_codes,
        str,
    ):
        return resolved
    for existing_reason_code in existing_reason_codes:
        normalized_reason_code = str(existing_reason_code)
        if normalized_reason_code and normalized_reason_code not in resolved:
            resolved.append(normalized_reason_code)
    return resolved


def _should_parse_invoice_excel(arguments: Mapping[str, object], context: SkillContext) -> bool:
    return is_invoice_excel_mime_type(_provider_mime_type(arguments, context))


def _excel_source_file_bytes(arguments: Mapping[str, object], context: SkillContext) -> bytes:
    source_file_path = _provider_source_file_path(arguments, context)
    if source_file_path is None:
        return b""
    try:
        return Path(source_file_path).read_bytes()
    except OSError:
        # 中文注释：Excel 是结构化输入路径，文件缺失或不可读必须按
        # `EXCEL_PARSE_FAIL` 收口，不能因为本地读取失败转而调用视觉 provider。
        return b""


def _excel_source_filename(arguments: Mapping[str, object], context: SkillContext) -> str | None:
    source_file_path = _provider_source_file_path(arguments, context)
    if source_file_path is None:
        return None
    return Path(source_file_path).name


def _prefer_formal_candidate_document_kind(
    *,
    evidence: dict[str, object],
    normalized_values: Mapping[str, object],
) -> None:
    if has_non_voucher_document_evidence(evidence):
        return
    current_type = classify_document_type(evidence)
    if current_type != "other":
        return
    candidate_kind = _string_arg(normalized_values, "document_kind")
    if candidate_kind is None:
        return
    candidate_type = classify_document_type({"document_kind": candidate_kind})
    if candidate_type not in {"facture", "receipt"}:
        return
    # 中文注释：显式 `other/unknown` 是弱类型证据，不是强非凭证证据。
    # 当 deterministic/provider 已把 normalized document_kind 补成正式发票或小票时，
    # checker evidence 必须允许正式候选覆盖弱类型，否则 Gemini 补类型后仍会被
    # 旧 `document_type=other` 卡在 LEGAL_ELEMENT_RISK。
    evidence["document_type"] = candidate_type
    evidence["document_kind"] = candidate_kind


def _should_call_invoice_ocr_provider(
    *,
    arguments: Mapping[str, object],
    context: SkillContext,
    raw_values: Mapping[str, object],
    normalized_values: Mapping[str, object],
    normalized_value_overrides: Mapping[str, object] | None,
) -> bool:
    if _has_material_invoice_value(normalized_value_overrides or {}):
        return False
    if _has_strong_non_voucher_document_evidence(
        arguments=arguments,
        raw_values=raw_values,
        normalized_values=normalized_values,
    ):
        return False
    if _missing_core_fields(normalized_values):
        # 中文注释：PRD08 把 invoice_date 和 amount_ttc 作为凭证 OCR 核心字段。
        # 只要核心字段不完整，即使 PDF 文本层已经抽到金额、标题或 parsing_notes，
        # 也应该给 Gemini/provider 一次补识别机会；provider 失败后仍按原 checker 收口。
        return True
    return (
        _provider_recoverable_non_core_gap_count(normalized_values)
        >= _PROVIDER_NON_CORE_FALLBACK_THRESHOLD
    )


def _has_strong_non_voucher_document_evidence(
    *,
    arguments: Mapping[str, object],
    raw_values: Mapping[str, object],
    normalized_values: Mapping[str, object],
) -> bool:
    # 中文注释：devis/proforma/CB slip/转账证明等强非正式凭证证据是业务分类结论，
    # 不是 OCR 置信度问题。继续调用 Gemini 补发票字段会把“非凭证”误导成
    # “缺字段待确认”，因此这里在 provider 之前短路。
    return has_non_voucher_document_evidence(
        _checker_document_evidence(
            arguments=arguments,
            raw_values=raw_values,
            normalized_values=normalized_values,
        )
    )


def _provider_recoverable_non_core_gap_count(
    normalized_values: Mapping[str, object],
) -> int:
    gap_count = 0
    if _is_empty_invoice_candidate(normalized_values.get("invoice_number")):
        gap_count += 1

    document_kind = _string_arg(normalized_values, "document_kind")
    if document_kind == "other":
        # 中文注释：没有任何 document_kind 证据时，checker 会按历史兼容口径
        # 只保留 invoice_number 这类真正 WARN；不能把“完全没看见类型”额外
        # 算作第二个缺字段。只有显式 other/unknown 这类弱类型证据才值得
        # 和缺编号一起触发 provider 复核。
        gap_count += 1

    return gap_count


def _provider_missing_candidate_values(
    *,
    provider_raw_values: Mapping[str, object],
    raw_values: Mapping[str, object],
    normalized_values: Mapping[str, object],
) -> dict[str, object]:
    missing_values: dict[str, object] = {}
    for provider_key, value in provider_raw_values.items():
        target_key = "document_kind" if provider_key == "document_type" else provider_key
        if _is_empty_invoice_candidate(value):
            continue
        if not _provider_candidate_field_is_missing(
            target_key=target_key,
            raw_values=raw_values,
            normalized_values=normalized_values,
        ):
            continue
        # 中文注释：provider 只补当前为空的候选字段。这样 PDF 文本层已解析出的
        # 金额、日期、编号不会被模型结果覆盖；模型返回的额外字段仍要经 normalize
        # 和 checker 验证，不能绕过三层值可信边界。
        missing_values[target_key] = value
    return missing_values


def _provider_candidate_field_is_missing(
    *,
    target_key: str,
    raw_values: Mapping[str, object],
    normalized_values: Mapping[str, object],
) -> bool:
    if target_key == "document_kind":
        current_kind = _string_arg(normalized_values, "document_kind")
        return current_kind is None or current_kind == "other"
    if target_key in _PROVIDER_NORMALIZED_GUARD_KEYS:
        return _is_empty_invoice_candidate(normalized_values.get(target_key))
    return _is_empty_invoice_candidate(raw_values.get(target_key)) and _is_empty_invoice_candidate(
        normalized_values.get(target_key)
    )


def _is_empty_invoice_candidate(value: object) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    return value == [] or value == {}


def _reconcile_deterministic_document_kind(
    *,
    normalized_values: dict[str, object],
    raw_values: Mapping[str, object],
    arguments: Mapping[str, object],
    normalized_value_overrides: Mapping[str, object] | None,
) -> None:
    if _has_explicit_document_kind_evidence(arguments, normalized_value_overrides):
        return
    if raw_values.get("parsing_notes") != "deterministic_ocr_text_parse":
        return
    if _string_arg(normalized_values, "document_kind") != "devis":
        return
    text_document_type = classify_document_type(_checker_text_document_evidence(arguments))
    if text_document_type in {"facture", "receipt"}:
        # 中文注释：旧 deterministic 文本抽取会把法语货币字段 `Devise EUR`
        # 误读成 `devis`。这里只纠正该抽取器产生的 document_kind，不覆盖显式
        # normalized override 或 provider 给出的类型，避免正式发票被误分到 mark_invalid。
        normalized_values["document_kind"] = text_document_type


def _checker_text_document_evidence(arguments: Mapping[str, object]) -> dict[str, object]:
    evidence: dict[str, object] = {}
    sources: list[Mapping[str, object]] = [arguments]
    for key in MAPPING_SOURCE_KEYS:
        value = arguments.get(key)
        if isinstance(value, Mapping):
            sources.append(value)
    for source in sources:
        for key in _CHECKER_TEXT_EVIDENCE_KEYS:
            value = source.get(key)
            if _is_empty_checker_document_evidence(value):
                continue
            evidence.setdefault(key, value)
    return evidence


def _has_explicit_document_kind_evidence(
    arguments: Mapping[str, object],
    normalized_value_overrides: Mapping[str, object] | None,
) -> bool:
    if normalized_value_overrides is not None:
        for key in _DOCUMENT_KIND_EVIDENCE_KEYS:
            if _string_arg(normalized_value_overrides, key) is not None:
                return True
    for source in _explicit_document_kind_sources(arguments):
        for key in _DOCUMENT_KIND_EVIDENCE_KEYS:
            if _string_arg(source, key) is not None:
                return True
    return False


def _explicit_document_kind_sources(
    arguments: Mapping[str, object],
) -> tuple[Mapping[str, object], ...]:
    sources: list[Mapping[str, object]] = [arguments]
    for key in MAPPING_SOURCE_KEYS:
        value = arguments.get(key)
        if isinstance(value, Mapping):
            sources.append(value)
    return tuple(sources)


def _checker_document_evidence_sources(
    *,
    arguments: Mapping[str, object],
    raw_values: Mapping[str, object],
    normalized_values: Mapping[str, object],
) -> tuple[Mapping[str, object], ...]:
    sources: list[Mapping[str, object]] = [arguments]
    for key in MAPPING_SOURCE_KEYS:
        value = arguments.get(key)
        if isinstance(value, Mapping):
            sources.append(value)
    sources.extend([raw_values, normalized_values])
    return tuple(sources)


def _merge_checker_document_evidence(
    destination: dict[str, object],
    source: Mapping[str, object],
) -> None:
    for key in _CHECKER_DOCUMENT_EVIDENCE_KEYS:
        value = source.get(key)
        if _is_empty_checker_document_evidence(value):
            continue
        if key in destination and not _is_empty_checker_document_evidence(destination[key]):
            continue
        destination[key] = value


def _is_empty_checker_document_evidence(value: object) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    return value == [] or value == {}


def _decision_for_checker_status(status: str) -> str:
    if status == FAIL_STATUS:
        return HARD_FAIL_DECISION
    if status == WARN_STATUS:
        return REQUIRES_REVIEW_DECISION
    return AUTO_CONFIRM_DECISION


def _annotated_provider_trace(
    trace: Mapping[str, object],
    *,
    provider_call_status: str,
    skip_reason: str | None,
    deterministic_parse_source: str | None,
) -> dict[str, object]:
    # 中文注释：ocr_provider_trace 是排查“到底有没有调用视觉 OCR”的轻量审计口径。
    # provider 原始 trace 只表达 attempted/error_code，不足以区分“电子 PDF 文本层已命中，
    # 因此主动跳过视觉 provider”和“provider 未配置”。这里补充调用状态，不改变
    # raw/normalized/confirmed 三层值，也不接触任务状态、work_item 或下游入流语义。
    annotated = dict(trace)
    annotated["provider_call_status"] = provider_call_status
    annotated["skip_reason"] = skip_reason
    annotated["deterministic_parse_source"] = deterministic_parse_source
    return annotated


def _provider_call_status(provider_result: object) -> str:
    trace = getattr(provider_result, "trace", None)
    attempted = getattr(trace, "attempted", None)
    if isinstance(attempted, bool):
        return "attempted" if attempted else "disabled"
    error_code = getattr(provider_result, "error_code", None)
    return "disabled" if error_code == "provider_disabled" else "attempted"


def _provider_skip_reason(
    *,
    arguments: Mapping[str, object],
    context: SkillContext,
    raw_values: Mapping[str, object],
    normalized_value_overrides: Mapping[str, object] | None,
) -> str | None:
    if _has_material_invoice_value(raw_values):
        if _has_pdf_text_layer_parse(arguments, context):
            return "deterministic_pdf_text_layer_parse_hit"
        return "deterministic_invoice_values_present"
    if _has_material_invoice_value(normalized_value_overrides or {}):
        return "normalized_values_supplied"
    return None


def _deterministic_parse_source(
    *,
    arguments: Mapping[str, object],
    context: SkillContext,
    raw_values: Mapping[str, object],
    normalized_value_overrides: Mapping[str, object] | None,
) -> str | None:
    if _has_pdf_text_layer_parse(arguments, context):
        return "pdf_text_layer"
    if _has_text_argument(arguments):
        return "ocr_text"
    if _has_material_invoice_value(raw_values):
        return "input_values"
    if _has_material_invoice_value(normalized_value_overrides or {}):
        return "normalized_values"
    return None


def _has_pdf_text_layer_parse(arguments: Mapping[str, object], context: SkillContext) -> bool:
    if not _has_text_argument(arguments):
        return False
    preprocessing = _preprocessing_metadata(arguments, context)
    if preprocessing is None or preprocessing.get("pdf_text_usable") is not True:
        return False
    format_values = {
        str(preprocessing.get("original_format") or "").strip().casefold(),
        str(preprocessing.get("output_format") or "").strip().casefold(),
        str(preprocessing.get("source_mime_type") or "").strip().casefold(),
    }
    return "pdf" in format_values or "application/pdf" in format_values


def _preprocessing_metadata(
    arguments: Mapping[str, object],
    context: SkillContext,
) -> Mapping[str, object] | None:
    for metadata_key in ("ocr_preprocessing", "preprocessing_metadata"):
        metadata = _mapping_arg(arguments, metadata_key) or _mapping_arg(
            context.metadata,
            metadata_key,
        )
        if metadata is not None:
            return metadata
    return None


def _has_text_argument(arguments: Mapping[str, object]) -> bool:
    for key in TEXT_SOURCE_KEYS:
        value = arguments.get(key)
        if isinstance(value, str) and value.strip():
            return True
    ocr_lines = arguments.get("ocr_lines")
    if isinstance(ocr_lines, Sequence) and not isinstance(ocr_lines, (str, bytes)):
        return any(str(item).strip() for item in ocr_lines)
    return False


def _build_parse_message(
    *,
    verification_status: str,
    follow_up_action: str | None,
) -> str:
    if follow_up_action is None:
        return f"OCR parsing completed with {verification_status} verification_status."
    return (
        f"OCR parsing completed with {verification_status} verification_status; "
        f"follow_up_action={follow_up_action}."
    )
