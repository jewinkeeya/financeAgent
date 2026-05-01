from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Final, Literal

from keeya_skills.ingestion.invoice_document_type_matrix import (
    classify_document_type,
    has_non_voucher_document_evidence,
)
from keeya_skills.ingestion.invoice_legal_element_validator import (
    AMOUNT_INCONSISTENCY_FAIL,
    LEGAL_ELEMENT_RISK,
    NON_VOUCHER_DOCUMENT,
    LegalElementResult,
    RuleResult,
    validate_legal_elements,
)

InvoiceOcrCheckerStatus = Literal["PASS", "WARN", "FAIL"]
InvoiceCheckerReasonSeverity = Literal["FAIL", "WARN"]
InvoiceCheckerReasonCategory = Literal[
    "core_fields",
    "amount",
    "legal",
    "provider_failure",
]
InvoiceCheckerSuggestedActionKey = Literal[
    "resubmit",
    "manual_review",
    "contact_finance",
    "wait_provider",
]

CHECKER_NAME: Final[str] = "invoice_parse_checker"
OCR_CORE_FIELDS_INSUFFICIENT: Final[str] = "OCR_CORE_FIELDS_INSUFFICIENT"
OCR_CORE_FIELD_PARTIAL_MISSING: Final[str] = "OCR_CORE_FIELD_PARTIAL_MISSING"
FILE_CORRUPTED: Final[str] = "FILE_CORRUPTED"
PROVIDER_QUOTA_EXCEEDED: Final[str] = "PROVIDER_QUOTA_EXCEEDED"
PROVIDER_EMPTY_RESPONSE: Final[str] = "PROVIDER_EMPTY_RESPONSE"
PROVIDER_TIMEOUT: Final[str] = "PROVIDER_TIMEOUT"
PROVIDER_NETWORK_ERROR: Final[str] = "PROVIDER_NETWORK_ERROR"
_LEGAL_RULE_NAMES: Final[tuple[str, ...]] = (
    "document_type",
    "invoice_number",
    "tva_rate",
)
_DOCUMENT_TYPE_EVIDENCE_KEYS: Final[tuple[str, ...]] = ("document_type", "document_kind")
_IGNORED_SUPPLIER_LEGAL_RISK_FLAGS: Final[frozenset[str]] = frozenset(
    {
        "siret_missing",
        "siret_invalid_format",
        "siret_siren_only",
        "siren_missing",
        "siren_invalid_format",
        "siren_only",
        "supplier_identifier_missing",
        "supplier_identifier_invalid",
        "supplier_tva_missing",
        "supplier_tva_invalid",
        "supplier_vat_missing",
        "supplier_vat_invalid",
        "tva_no_missing",
        "tva_no_invalid",
        "vat_no_missing",
        "vat_no_invalid",
    }
)
_INVOICE_MEMORY_TOPICS: Final[frozenset[str]] = frozenset(
    {"ocr.vendor_alias", "ocr.invoice_layout"}
)
# 中文注释：reason_codes 的顺序会写入 job_check_results.reason_code，
# 并成为 Main Chat/Pending 展示的主原因。这里按 PRD 08 在 checker 源头排序，
# 确保 NON_VOUCHER_DOCUMENT 不会被派生的核心字段缺失盖过。
_REASON_CODE_PRIORITY: Final[tuple[str, ...]] = (
    FILE_CORRUPTED,
    "UNSUPPORTED_FORMAT",
    "SCANNED_PDF_DETECTED",
    NON_VOUCHER_DOCUMENT,
    "DUPLICATE_DETECTED",
    AMOUNT_INCONSISTENCY_FAIL,
    "AMOUNT_TRIANGLE_MISMATCH",
    OCR_CORE_FIELDS_INSUFFICIENT,
    OCR_CORE_FIELD_PARTIAL_MISSING,
    LEGAL_ELEMENT_RISK,
    "TVA_RATE_OUT_OF_RANGE",
    "UPSTREAM_TIMEOUT",
    "UPSTREAM_RETRY_EXHAUSTED",
)
_REASON_CODE_RANK: Final[dict[str, int]] = {
    reason_code: index for index, reason_code in enumerate(_REASON_CODE_PRIORITY)
}


@dataclass(frozen=True, slots=True)
class InvoiceCheckerReasonCodeMeta:
    reason_code: str
    severity: InvoiceCheckerReasonSeverity
    category: InvoiceCheckerReasonCategory
    suggested_action_key: InvoiceCheckerSuggestedActionKey
    i18n_key: str

    def snapshot(self) -> dict[str, str]:
        return {
            "reason_code": self.reason_code,
            "severity": self.severity,
            "category": self.category,
            "suggested_action_key": self.suggested_action_key,
            "i18n_key": self.i18n_key,
        }


def _reason_meta(
    reason_code: str,
    *,
    severity: InvoiceCheckerReasonSeverity,
    category: InvoiceCheckerReasonCategory,
    suggested_action_key: InvoiceCheckerSuggestedActionKey,
) -> InvoiceCheckerReasonCodeMeta:
    """注册 checker reason_code 的展示 metadata，不改变 checker 判定规则。"""

    return InvoiceCheckerReasonCodeMeta(
        reason_code=reason_code,
        severity=severity,
        category=category,
        suggested_action_key=suggested_action_key,
        i18n_key=f"invoice_checker_reason.reasons.{reason_code}.display_text",
    )


# 中文注释：这里是 UI reason 文案的 metadata 注册表，不参与 `_aggregate_reason_codes`
# 或任何 PASS/WARN/FAIL 判定。前半段按 `_REASON_CODE_PRIORITY` 同序登记 checker
# 既有输出码；末尾只补 20260426-01 已注册的 provider failure 输出码，避免前端
# 收到 provider 失败时退回 Pending 或直接展示原始 reason_code。
_INVOICE_CHECKER_REASON_CODE_METADATA: Final[tuple[InvoiceCheckerReasonCodeMeta, ...]] = (
    _reason_meta(
        FILE_CORRUPTED,
        severity="FAIL",
        category="legal",
        suggested_action_key="resubmit",
    ),
    _reason_meta(
        "UNSUPPORTED_FORMAT",
        severity="FAIL",
        category="legal",
        suggested_action_key="resubmit",
    ),
    _reason_meta(
        "SCANNED_PDF_DETECTED",
        severity="FAIL",
        category="legal",
        suggested_action_key="resubmit",
    ),
    _reason_meta(
        NON_VOUCHER_DOCUMENT,
        severity="FAIL",
        category="legal",
        suggested_action_key="contact_finance",
    ),
    _reason_meta(
        "DUPLICATE_DETECTED",
        severity="WARN",
        category="legal",
        suggested_action_key="manual_review",
    ),
    _reason_meta(
        AMOUNT_INCONSISTENCY_FAIL,
        severity="FAIL",
        category="amount",
        suggested_action_key="manual_review",
    ),
    _reason_meta(
        "AMOUNT_TRIANGLE_MISMATCH",
        severity="FAIL",
        category="amount",
        suggested_action_key="manual_review",
    ),
    _reason_meta(
        OCR_CORE_FIELDS_INSUFFICIENT,
        severity="FAIL",
        category="core_fields",
        suggested_action_key="resubmit",
    ),
    _reason_meta(
        OCR_CORE_FIELD_PARTIAL_MISSING,
        severity="FAIL",
        category="core_fields",
        suggested_action_key="resubmit",
    ),
    _reason_meta(
        LEGAL_ELEMENT_RISK,
        severity="WARN",
        category="legal",
        suggested_action_key="contact_finance",
    ),
    _reason_meta(
        "TVA_RATE_OUT_OF_RANGE",
        severity="WARN",
        category="legal",
        suggested_action_key="contact_finance",
    ),
    _reason_meta(
        "UPSTREAM_TIMEOUT",
        severity="FAIL",
        category="provider_failure",
        suggested_action_key="wait_provider",
    ),
    _reason_meta(
        "UPSTREAM_RETRY_EXHAUSTED",
        severity="FAIL",
        category="provider_failure",
        suggested_action_key="wait_provider",
    ),
    _reason_meta(
        PROVIDER_QUOTA_EXCEEDED,
        severity="FAIL",
        category="provider_failure",
        suggested_action_key="wait_provider",
    ),
    _reason_meta(
        PROVIDER_EMPTY_RESPONSE,
        severity="FAIL",
        category="provider_failure",
        suggested_action_key="wait_provider",
    ),
    _reason_meta(
        PROVIDER_TIMEOUT,
        severity="FAIL",
        category="provider_failure",
        suggested_action_key="wait_provider",
    ),
    _reason_meta(
        PROVIDER_NETWORK_ERROR,
        severity="FAIL",
        category="provider_failure",
        suggested_action_key="wait_provider",
    ),
)


def list_invoice_checker_reason_codes() -> tuple[InvoiceCheckerReasonCodeMeta, ...]:
    """暴露 checker/provider reason_code 的只读展示 metadata。"""

    return _INVOICE_CHECKER_REASON_CODE_METADATA


@dataclass(frozen=True, slots=True)
class InvoiceOcrRuleResult:
    name: str
    status: InvoiceOcrCheckerStatus
    reason_codes: tuple[str, ...] = ()
    details: str | None = None

    def snapshot(self) -> dict[str, object]:
        return {
            "name": self.name,
            "status": self.status,
            "reason_codes": list(self.reason_codes),
            "details": self.details,
        }


@dataclass(frozen=True, slots=True)
class InvoiceOcrCheckerResult:
    status: InvoiceOcrCheckerStatus
    reason_codes: tuple[str, ...]
    rule_results: tuple[InvoiceOcrRuleResult, ...]
    multipage_evidence: Mapping[str, object] | None = None

    def snapshot(self) -> dict[str, object]:
        primary_reason = self.reason_codes[0] if self.reason_codes else None
        snapshot: dict[str, object] = {
            "checker_name": CHECKER_NAME,
            "status": self.status,
            "reason_codes": list(self.reason_codes),
            "required_action_type": _required_action_type_for_result(
                self.status,
                self.reason_codes,
            ),
            "failure_type": (
                None if primary_reason is None else _failure_type_for_reason(primary_reason)
            ),
            "summary": _summary_for_status(self.status, self.reason_codes),
            "details": {
                "rule_results": [rule.snapshot() for rule in self.rule_results],
            },
        }
        # 跨页 evidence 只解释 checker 输入来自哪些页，不参与 PASS/WARN/FAIL
        # 聚合，也不能写进 raw/normalized/confirmed 三层值，避免前端展示信息反向污染业务真相源。
        if self.multipage_evidence is not None:
            snapshot["multipage_evidence"] = dict(self.multipage_evidence)
        return snapshot


def run_invoice_ocr_checker(
    ocr_json: Mapping[str, object],
    *,
    file_usable: bool = True,
    company_id: str | None = None,
    memory_writeback: Mapping[str, object] | None = None,
    memory_root: Path | None = None,
    multipage_evidence: Mapping[str, object] | None = None,
    legal_risk_flags: Sequence[str] | None = None,
    amount_triangle_ok: bool | None = None,
) -> InvoiceOcrCheckerResult:
    document_type = classify_document_type(ocr_json)
    legal_result = validate_legal_elements(ocr_json)
    rule_results = (
        _core_fields_rule(ocr_json),
        _amount_triangle_rule(legal_result, amount_triangle_ok),
        _legal_elements_rule(
            legal_result,
            document_type,
            ocr_json,
            legal_risk_flags=legal_risk_flags,
        ),
        _file_usability_rule(file_usable),
    )
    result = InvoiceOcrCheckerResult(
        status=_aggregate_status(rule_results),
        reason_codes=_aggregate_reason_codes(rule_results),
        rule_results=rule_results,
        multipage_evidence=multipage_evidence,
    )
    if company_id is not None:
        write_invoice_ocr_memory_topics(
            company_id=company_id,
            checker_status=result.status,
            memory_writeback=memory_writeback,
            memory_root=memory_root,
        )
    return result


def write_invoice_ocr_memory_topics(
    *,
    company_id: str,
    checker_status: str,
    memory_writeback: Mapping[str, object] | None,
    memory_root: Path | None = None,
) -> tuple[dict[str, object], ...]:
    """在 invoice checker 非 FAIL 后写回 approved memory topics。

    本 helper 是 invoice 写回的唯一窄入口。它只转交显式
    `memory_writeback` mapping，不从 OCR raw/normalized 字段推断长期记忆；
    store 或文件系统失败只返回诊断，不改变 checker 的 PASS/WARN/FAIL 结论。
    """

    scoped_writeback = _filter_memory_writeback_topics(
        memory_writeback,
        allowed_topics=_INVOICE_MEMORY_TOPICS,
    )
    if checker_status == "FAIL":
        return _skipped_memory_writeback(scoped_writeback, reason="checker_fail")
    if not scoped_writeback:
        return ()
    try:
        from keeya_api.infra.memory_writeback_store import write_approved_memory_topics
    except Exception as exc:  # pragma: no cover - 仅保护独立 skills 打包环境
        return (
            {
                "topic": "invoice_memory_writeback",
                "status": "failed",
                "reason": f"memory_writeback_import_failed:{exc}",
                "path": None,
                "signature_hash": None,
                "index_updated": False,
                "elapsed_ms": 0.0,
            },
        )

    try:
        return tuple(
            result.snapshot()
            for result in write_approved_memory_topics(
                company_id,
                scoped_writeback,
                memory_root=memory_root,
            )
        )
    except Exception as exc:
        return (
            {
                "topic": "invoice_memory_writeback",
                "status": "failed",
                "reason": str(exc),
                "path": None,
                "signature_hash": None,
                "index_updated": False,
                "elapsed_ms": 0.0,
            },
        )


def _skipped_memory_writeback(
    memory_writeback: Mapping[str, object] | None,
    *,
    reason: str,
) -> tuple[dict[str, object], ...]:
    """为显式写回请求提供 no-op 诊断，不把 FAIL 静默吞掉。"""

    if not memory_writeback:
        return ()
    return tuple(
        {
            "topic": str(topic),
            "status": "skipped",
            "reason": reason,
            "path": None,
            "signature_hash": None,
            "index_updated": False,
            "elapsed_ms": 0.0,
        }
        for topic in memory_writeback
    )


def _filter_memory_writeback_topics(
    memory_writeback: Mapping[str, object] | None,
    *,
    allowed_topics: frozenset[str],
) -> dict[str, object]:
    """只保留当前 checker 所属的 memory topic，避免跨业务写回。"""

    if not memory_writeback:
        return {}
    return {
        str(topic): entry
        for topic, entry in memory_writeback.items()
        if str(topic) in allowed_topics
    }


def _core_fields_rule(ocr_json: Mapping[str, object]) -> InvoiceOcrRuleResult:
    missing_fields: list[str] = []

    # 中文注释：PRD08 已将 supplier_name 调整为可空候选字段。
    # checker 的硬核心只保留“发票日期 + TTC 金额”，避免供应商名不可见时阻断凭证。
    invoice_date = _normalized_text(ocr_json.get("invoice_date"))
    if invoice_date is None:
        missing_fields.append("invoice_date")

    amount_ttc = _non_zero_decimal(ocr_json.get("amount_ttc"))
    if amount_ttc is None:
        missing_fields.append("amount_ttc")

    if not missing_fields:
        return InvoiceOcrRuleResult("core_fields", "PASS")

    reason_code = (
        OCR_CORE_FIELD_PARTIAL_MISSING
        if len(missing_fields) == 1
        else OCR_CORE_FIELDS_INSUFFICIENT
    )
    return InvoiceOcrRuleResult(
        "core_fields",
        "FAIL",
        (reason_code,),
        f"missing_or_invalid={','.join(missing_fields)}",
    )


def _amount_triangle_rule(
    legal_result: LegalElementResult,
    amount_triangle_ok: bool | None,
) -> InvoiceOcrRuleResult:
    if amount_triangle_ok is False:
        # 中文注释：金额三角已经从硬约束降级为非阻断诊断。
        # 即使 service 显式传入 False，也不能再输出 AMOUNT_INCONSISTENCY_FAIL。
        return InvoiceOcrRuleResult(
            "amount_triangle",
            "PASS",
            (),
            "amount_triangle_ok=False",
        )
    legal_rule = next(
        rule for rule in legal_result.rule_results if rule.rule_name == "amount_triangle"
    )
    return InvoiceOcrRuleResult(
        "amount_triangle",
        legal_rule.status,
        legal_rule.reason_codes,
        legal_rule.details,
    )


def _legal_elements_rule(
    legal_result: LegalElementResult,
    document_type: str,
    ocr_json: Mapping[str, object],
    *,
    legal_risk_flags: Sequence[str] | None,
) -> InvoiceOcrRuleResult:
    selected_rules = _selected_legal_rules(legal_result, document_type, ocr_json)
    if _normalized_legal_risk_flags(legal_risk_flags):
        # 中文注释：prompt/service 传入的细分 legal_risk_flags 只作为解释细节；
        # 对外 reason code 统一收敛为 PRD 08 的 LEGAL_ELEMENT_RISK。
        selected_rules = (
            *selected_rules,
            RuleResult(
                "external_legal_risk_flags",
                "WARN",
                (LEGAL_ELEMENT_RISK,),
                "flags=" + ",".join(_normalized_legal_risk_flags(legal_risk_flags)),
            ),
        )
    status = _aggregate_status_from_legal_rules(selected_rules)
    reason_codes = _aggregate_reason_codes_from_legal_rules(selected_rules)
    details = _legal_elements_details(selected_rules, document_type)
    return InvoiceOcrRuleResult(
        "legal_elements",
        status,
        reason_codes,
        details,
    )


def _selected_legal_rules(
    legal_result: LegalElementResult,
    document_type: str,
    ocr_json: Mapping[str, object],
) -> tuple[RuleResult, ...]:
    selected = tuple(
        rule for rule in legal_result.rule_results if rule.rule_name in _LEGAL_RULE_NAMES
    )
    document_type_rule = next(
        (rule for rule in selected if rule.rule_name == "document_type"),
        None,
    )
    if (
        document_type_rule is not None
        and document_type_rule.status == "FAIL"
        and NON_VOUCHER_DOCUMENT in document_type_rule.reason_codes
    ):
        if document_type == "other" and not has_non_voucher_document_evidence(ocr_json):
            if not _has_explicit_document_type_evidence(ocr_json):
                # 中文注释：历史确认流程可能没有 document_type/document_kind，
                # 这种“缺证据”不能因为 classify 默认 other 而阻断人工确认回写；
                # 只有显式传入 unknown/other 才降级为人工复核。
                return tuple(rule for rule in selected if rule.rule_name != "document_type")
            # 中文注释：`other` 只有在命中报价/订单/提现/转账等明确 marker 时，
            # 才能升级为非正式凭证；普通 unknown/other 不能 PASS 自动确认，只能降级为
            # LEGAL_ELEMENT_RISK 交给人工确认，避免未知类型进入正式凭证下游。
            return (
                RuleResult(
                    "document_type",
                    "WARN",
                    (LEGAL_ELEMENT_RISK,),
                    "document_type=other_without_explicit_non_voucher_marker",
                ),
                *tuple(rule for rule in selected if rule.rule_name != "document_type"),
            )
        # 中文注释：明确识别为 Devis/Bon de commande/转账证明等非正式凭证时，非凭证结论
        # 已经足够决定 FAIL/mark_invalid；不再混入 SIRET/TVA/编号 WARN 噪音。
        return (document_type_rule,)
    return selected


def _file_usability_rule(file_usable: bool) -> InvoiceOcrRuleResult:
    if file_usable:
        return InvoiceOcrRuleResult("file_usability", "PASS")
    return InvoiceOcrRuleResult(
        "file_usability",
        "FAIL",
        (FILE_CORRUPTED,),
        "file_usable=False",
    )


def _aggregate_status(
    rule_results: tuple[InvoiceOcrRuleResult, ...],
) -> InvoiceOcrCheckerStatus:
    if any(rule.status == "FAIL" for rule in rule_results):
        return "FAIL"
    if any(rule.status == "WARN" for rule in rule_results):
        return "WARN"
    return "PASS"


def _aggregate_reason_codes(
    rule_results: tuple[InvoiceOcrRuleResult, ...],
) -> tuple[str, ...]:
    deduped: list[str] = []
    for rule in rule_results:
        for reason_code in rule.reason_codes:
            if reason_code not in deduped:
                deduped.append(reason_code)
    return _sort_reason_codes_by_priority(deduped)


def _aggregate_status_from_legal_rules(
    rule_results: tuple[RuleResult, ...],
) -> InvoiceOcrCheckerStatus:
    if any(rule.status == "FAIL" for rule in rule_results):
        return "FAIL"
    if any(rule.status == "WARN" for rule in rule_results):
        return "WARN"
    return "PASS"


def _aggregate_reason_codes_from_legal_rules(
    rule_results: tuple[RuleResult, ...],
) -> tuple[str, ...]:
    deduped: list[str] = []
    for rule in rule_results:
        for reason_code in rule.reason_codes:
            if reason_code not in deduped:
                deduped.append(reason_code)
    return _sort_reason_codes_by_priority(deduped)


def _legal_elements_details(
    rule_results: tuple[RuleResult, ...],
    document_type: str,
) -> str | None:
    if all(rule.status == "PASS" for rule in rule_results):
        return f"document_type={document_type}"

    parts: list[str] = []
    for rule in rule_results:
        if rule.status == "PASS":
            continue
        if rule.details is None:
            parts.append(f"{rule.rule_name}:{rule.status}")
        else:
            parts.append(f"{rule.rule_name}:{rule.status}:{rule.details}")
    return "; ".join(parts) if parts else None


def _normalized_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _sort_reason_codes_by_priority(reason_codes: Sequence[str]) -> tuple[str, ...]:
    return tuple(
        reason_code
        for _, reason_code in sorted(
            enumerate(reason_codes),
            key=lambda item: (
                _REASON_CODE_RANK.get(item[1], len(_REASON_CODE_RANK)),
                item[0],
            ),
        )
    )


def _has_explicit_document_type_evidence(ocr_json: Mapping[str, object]) -> bool:
    return any(_normalized_text(ocr_json.get(key)) for key in _DOCUMENT_TYPE_EVIDENCE_KEYS)


def _normalized_legal_risk_flags(flags: Sequence[str] | None) -> tuple[str, ...]:
    if not flags:
        return ()
    # 中文注释：历史 prompt/fixture 会把 SIRET/SIREN 或供应商 TVA 缺失写成
    # legal_risk_flags。PRD08 已把这些字段降为可选元数据；这里在 checker 源头过滤，
    # 避免旧兼容字段重新把凭证推进 LEGAL_ELEMENT_RISK 人工确认。
    normalized_flags: list[str] = []
    for flag in flags:
        text = str(flag).strip()
        if not text:
            continue
        if _is_ignored_supplier_legal_risk_flag(text):
            continue
        normalized_flags.append(text)
    return tuple(normalized_flags)


def _is_ignored_supplier_legal_risk_flag(flag: str) -> bool:
    normalized = flag.lower().replace("-", "_").removeprefix("legal_risk:")
    return normalized in _IGNORED_SUPPLIER_LEGAL_RISK_FLAGS


def _non_zero_decimal(value: object) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    # 中文注释：credit note / `Kredīt - RĒĶINS` 的显式总额可以是负数。
    # 核心字段规则只判断 OCR 是否抽到了可解析的非零金额；金额正负的业务含义
    # 继续交给确认链路和下游审批/对账规则，不在“字段缺失”层误杀。
    return amount if amount != 0 else None


def _required_action_type_for_result(
    status: InvoiceOcrCheckerStatus,
    reason_codes: tuple[str, ...],
) -> str | None:
    if status == "WARN":
        return "confirm_fields"
    if status == "FAIL":
        # 中文注释：FAIL 的处理动作必须跟随排序后的主因，而不是任意次级 reason。
        # 例如文件损坏同时带非正式 marker 时，主因是 FILE_CORRUPTED，应提示补传/重传。
        primary_reason = reason_codes[0] if reason_codes else None
        if primary_reason == NON_VOUCHER_DOCUMENT:
            return "mark_invalid"
        return "upload_missing_file"
    return None


def _failure_type_for_reason(reason_code: str) -> str | None:
    if reason_code == NON_VOUCHER_DOCUMENT:
        return "non_formal_document"
    if reason_code == AMOUNT_INCONSISTENCY_FAIL:
        return "amount_triangle_mismatch"
    if reason_code in {OCR_CORE_FIELDS_INSUFFICIENT, OCR_CORE_FIELD_PARTIAL_MISSING}:
        return "core_field_missing"
    if reason_code == FILE_CORRUPTED:
        return "file_quality"
    if reason_code in {LEGAL_ELEMENT_RISK, "TVA_RATE_OUT_OF_RANGE"}:
        return "legal_field_review_required"
    return None


def _summary_for_status(
    status: InvoiceOcrCheckerStatus,
    reason_codes: tuple[str, ...],
) -> str:
    if status == "PASS":
        return "invoice OCR checker passed validation"

    joined_reasons = ", ".join(reason_codes) if reason_codes else "unknown_reason"
    if status == "WARN":
        return f"invoice OCR checker requires review: {joined_reasons}"
    return f"invoice OCR checker failed validation: {joined_reasons}"


__all__ = [
    "CHECKER_NAME",
    "FILE_CORRUPTED",
    "InvoiceCheckerReasonCodeMeta",
    "InvoiceOcrCheckerResult",
    "InvoiceOcrCheckerStatus",
    "InvoiceOcrRuleResult",
    "OCR_CORE_FIELDS_INSUFFICIENT",
    "OCR_CORE_FIELD_PARTIAL_MISSING",
    "list_invoice_checker_reason_codes",
    "run_invoice_ocr_checker",
    "write_invoice_ocr_memory_topics",
]
