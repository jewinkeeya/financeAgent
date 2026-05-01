from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from keeya_skills.ingestion.bank_statement_parser import NormalizedRow

_BANK_MEMORY_TOPICS: Final[frozenset[str]] = frozenset({"bank.format_signature"})
_NON_TERMINAL_PRECHECK_REASON_REWRITES: Final[Mapping[str, str]] = {
    "SCANNED_PDF_DETECTED": "SCANNED_PDF_UNRECOGNIZED",
}


@dataclass(frozen=True, slots=True)
class RuleResult:
    name: str
    status: str
    summary: str

    def snapshot(self) -> dict[str, object]:
        return {
            "name": self.name,
            "status": self.status,
            "summary": self.summary,
        }


@dataclass(frozen=True, slots=True)
class CheckerResult:
    verification_status: str
    reason_codes: tuple[str, ...]
    required_action_type: str | None
    failure_type: str | None
    checker_message: str
    rule_results: tuple[RuleResult, ...]
    reason_message: str | None = None

    def snapshot(self) -> dict[str, object]:
        return {
            "checker_name": "bank_statement_parse_checker",
            "verification_status": self.verification_status,
            "reason_codes": list(self.reason_codes),
            "required_action_type": self.required_action_type,
            "failure_type": self.failure_type,
            "checker_message": self.checker_message,
            "reason_message": self.reason_message,
            "details": {
                "rule_results": [rule.snapshot() for rule in self.rule_results],
            },
        }


def build_checker_result(
    *,
    normalized_rows: Sequence[NormalizedRow],
    precheck_reason_codes: Sequence[str],
    company_id: str | None = None,
    memory_writeback: Mapping[str, object] | None = None,
    memory_root: Path | None = None,
) -> CheckerResult:
    terminal_precheck_reason_codes = _terminal_precheck_reason_codes(precheck_reason_codes)
    if terminal_precheck_reason_codes:
        first_reason = terminal_precheck_reason_codes[0]
        precheck_results = (
            RuleResult(
                name="precheck",
                status="FAIL",
                summary=f"precheck failed: {first_reason}",
            ),
        )
        result = CheckerResult(
            verification_status="FAIL",
            reason_codes=terminal_precheck_reason_codes,
            required_action_type=None,
            failure_type=_failure_type_for_reason(first_reason),
            checker_message=_summary_for_status(
                "FAIL",
                terminal_precheck_reason_codes,
                len(normalized_rows),
            ),
            rule_results=precheck_results,
        )
        if company_id is not None:
            write_bank_statement_memory_topics(
                company_id=company_id,
                checker_status=result.verification_status,
                memory_writeback=memory_writeback,
                memory_root=memory_root,
            )
        return result

    rule_results: list[RuleResult] = []
    reason_codes: list[str] = []
    reason_message: str | None = None
    has_fail = False
    has_warn = False

    total_rows = len(normalized_rows)
    if total_rows == 0:
        reason_codes.append("NO_TRANSACTIONS_FOUND")
        rule_results.append(
            RuleResult(
                name="transaction_count",
                status="FAIL",
                summary="no transactions were extracted",
            )
        )
        has_fail = True
    else:
        rule_results.append(
            RuleResult(
                name="transaction_count",
                status="PASS",
                summary=f"extracted {total_rows} transaction rows",
            )
        )

    if total_rows > 0:
        date_present_count = sum(
            1
            for row in normalized_rows
            if row.normalized_value.get("transaction_date") is not None
        )
        date_status, date_reason, date_summary = _completeness_status(
            present_count=date_present_count,
            total_count=total_rows,
            warn_reason="DATE_COMPLETENESS_WARN",
            fail_reason="DATE_COMPLETENESS_FAIL",
            label="date completeness",
        )
        if date_reason == "DATE_COMPLETENESS_FAIL":
            date_reason = _date_completeness_fail_reason(normalized_rows)
            reason_message = _date_completeness_reason_message(
                normalized_rows=normalized_rows,
                reason_code=date_reason,
                present_count=date_present_count,
                total_count=total_rows,
            )
            date_summary = reason_message
        rule_results.append(
            RuleResult(
                name="date_completeness",
                status=date_status,
                summary=date_summary,
            )
        )
        if date_reason is not None:
            reason_codes.append(date_reason)
            has_fail = has_fail or date_status == "FAIL"
            has_warn = has_warn or date_status == "WARN"

        amount_present_count = sum(
            1 for row in normalized_rows if row.normalized_value.get("amount") is not None
        )
        amount_status, amount_reason, amount_summary = _completeness_status(
            present_count=amount_present_count,
            total_count=total_rows,
            warn_reason="AMOUNT_COMPLETENESS_WARN",
            fail_reason="AMOUNT_COMPLETENESS_FAIL",
            label="amount completeness",
        )
        rule_results.append(
            RuleResult(name="amount_completeness", status=amount_status, summary=amount_summary)
        )
        if amount_reason is not None:
            reason_codes.append(amount_reason)
            has_fail = has_fail or amount_status == "FAIL"
            has_warn = has_warn or amount_status == "WARN"

        non_null_amounts = [
            amount
            for row in normalized_rows
            for amount in [row.normalized_value.get("amount")]
            if isinstance(amount, float | int)
        ]
        if non_null_amounts and all(float(amount) == 0.0 for amount in non_null_amounts):
            reason_codes.append("ALL_ZERO_AMOUNTS")
            rule_results.append(
                RuleResult(
                    name="abnormal_amount_values",
                    status="FAIL",
                    summary="all extracted amounts are zero",
                )
            )
            has_fail = True
        else:
            rule_results.append(
                RuleResult(
                    name="abnormal_amount_values",
                    status="PASS" if non_null_amounts else "skipped",
                    summary="amount values include non-zero transactions"
                    if non_null_amounts
                    else "skipped because no numeric amounts were extracted",
                )
            )

        balance_status = _balance_continuity_status(normalized_rows)
        rule_results.append(
            RuleResult(
                name="balance_continuity",
                status=balance_status,
                summary={
                    "PASS": "running balances are consistent",
                    "WARN": "running balances do not reconcile with transaction amounts",
                    "skipped": "skipped because balances are unavailable",
                }[balance_status],
            )
        )
        if balance_status == "WARN":
            reason_codes.append("balance_check:l1_continuity_mismatch")
            has_warn = True

    rule_results.append(
        RuleResult(
            name="summary_consistency",
            status="skipped",
            summary="skipped because statement summary rows were not provided in v1",
        )
    )

    status = "FAIL" if has_fail else "WARN" if has_warn else "PASS"
    result = CheckerResult(
        verification_status=status,
        reason_codes=tuple(reason_codes),
        required_action_type=None,
        failure_type=_failure_type_for_status(status, reason_codes),
        checker_message=_summary_for_status(status, reason_codes, total_rows),
        rule_results=tuple(rule_results),
        reason_message=reason_message,
    )
    if company_id is not None:
        write_bank_statement_memory_topics(
            company_id=company_id,
            checker_status=result.verification_status,
            memory_writeback=memory_writeback,
            memory_root=memory_root,
        )
    return result


def _terminal_precheck_reason_codes(reason_codes: Sequence[str]) -> tuple[str, ...]:
    # 中文注释：SCANNED_PDF_DETECTED 只是“进入银行流水 OCR fallback”的路由信号，
    # 不是 checker 终态失败原因。若旧调用方或旁路 precheck 把它传到 checker，
    # 这里统一收敛为“OCR 兜底后仍无法识别”，避免用户看到“检测到扫描件即失败”。
    return tuple(
        _NON_TERMINAL_PRECHECK_REASON_REWRITES.get(str(reason_code), str(reason_code))
        for reason_code in reason_codes
    )


def write_bank_statement_memory_topics(
    *,
    company_id: str,
    checker_status: str,
    memory_writeback: Mapping[str, object] | None,
    memory_root: Path | None = None,
) -> tuple[dict[str, object], ...]:
    """在银行流水 checker 非 FAIL 后写回 approved bank format topic。

    银行解析成功本身不等于可沉淀长期格式记忆。这里仅转交显式
    approved/verifier-approved 的 `memory_writeback` mapping；FAIL 或缺 approval
    都不写，store 异常也只形成诊断，不改变解析结果。
    """

    scoped_writeback = _filter_memory_writeback_topics(
        memory_writeback,
        allowed_topics=_BANK_MEMORY_TOPICS,
    )
    if checker_status == "FAIL":
        return _skipped_memory_writeback(scoped_writeback, reason="checker_fail")
    if not scoped_writeback:
        return ()
    try:
        # 中文注释：memory writeback 的持久化实现归属 API 包；skills 包可以独立
        # 运行 checker，因此这里保持运行时导入，并只对该跨包未标注类型边界做
        # 局部 mypy 忽略，不扩大到整个文件。
        from keeya_api.infra.memory_writeback_store import (  # type: ignore[import-untyped]
            write_approved_memory_topics,
        )
    except Exception as exc:  # pragma: no cover - 仅保护独立 skills 打包环境
        return (
            {
                "topic": "bank_memory_writeback",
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
                "topic": "bank_memory_writeback",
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


def _completeness_status(
    *,
    present_count: int,
    total_count: int,
    warn_reason: str,
    fail_reason: str,
    label: str,
) -> tuple[str, str | None, str]:
    if total_count == 0:
        return ("FAIL", fail_reason, f"{label} is 0/0")

    ratio = present_count / total_count
    summary = f"{label} is {present_count}/{total_count} ({ratio:.0%})"
    if ratio < 0.80:
        return ("FAIL", fail_reason, summary)
    if ratio < 0.95:
        return ("WARN", warn_reason, summary)
    return ("PASS", None, summary)


def _date_completeness_fail_reason(normalized_rows: Sequence[NormalizedRow]) -> str:
    issues = {
        str(diagnostic.get("date_issue"))
        for row in normalized_rows
        for diagnostic in [row.parser_diagnostics]
        if diagnostic
    }
    if "started_date_only" in issues:
        return "DATE_COMPLETENESS_FAIL_STARTED_DATE_ONLY"
    if "empty_column" in issues:
        return "DATE_COMPLETENESS_FAIL_EMPTY_COLUMN"
    if "unknown_column" in issues:
        return "DATE_COMPLETENESS_FAIL_UNKNOWN_COLUMN"
    return "DATE_COMPLETENESS_FAIL"


def _date_completeness_reason_message(
    *,
    normalized_rows: Sequence[NormalizedRow],
    reason_code: str,
    present_count: int,
    total_count: int,
) -> str:
    detected_columns = _detected_date_columns(normalized_rows)
    columns_text = " / ".join(detected_columns) if detected_columns else "unknown"
    base = (
        f"Detected date columns {columns_text}, but only "
        f"{present_count}/{total_count} rows have valid dates."
    )
    if reason_code == "DATE_COMPLETENESS_FAIL_STARTED_DATE_ONLY":
        return (
            f"{base} Suspected Started Date without a usable Completed Date; "
            "prefer Completed Date for booked transaction dates."
        )
    if reason_code == "DATE_COMPLETENESS_FAIL_EMPTY_COLUMN":
        return f"{base} The mapped date column is empty for too many rows."
    if reason_code == "DATE_COMPLETENESS_FAIL_UNKNOWN_COLUMN":
        return f"{base} The date column mapping is unknown for this CSV format."
    return base


def _detected_date_columns(normalized_rows: Sequence[NormalizedRow]) -> tuple[str, ...]:
    detected: list[str] = []
    for row in normalized_rows:
        raw_columns = row.parser_diagnostics.get("date_columns_detected")
        if not isinstance(raw_columns, Sequence) or isinstance(raw_columns, str):
            continue
        for column in raw_columns:
            column_name = str(column)
            if column_name and column_name not in detected:
                detected.append(column_name)
    return tuple(detected)


def _balance_continuity_status(normalized_rows: Sequence[NormalizedRow]) -> str:
    balance_pairs = []
    for previous, current in zip(normalized_rows, normalized_rows[1:], strict=False):
        previous_balance = previous.normalized_value.get("balance")
        current_balance = current.normalized_value.get("balance")
        current_amount = current.normalized_value.get("amount")
        if not isinstance(previous_balance, float | int):
            continue
        if not isinstance(current_balance, float | int):
            continue
        if not isinstance(current_amount, float | int):
            continue
        balance_pairs.append(
            (
                float(previous_balance),
                float(current_balance),
                float(current_amount),
            )
        )

    if not balance_pairs:
        return "skipped"

    for previous_balance, current_balance, current_amount in balance_pairs:
        delta = round(current_balance - previous_balance, 2)
        if abs(delta - current_amount) > 0.01:
            return "WARN"
    return "PASS"


def _failure_type_for_reason(reason_code: str) -> str:
    if reason_code == "UNSUPPORTED_FORMAT":
        return "input_not_supported"
    if reason_code == "SCANNED_PDF_UNRECOGNIZED":
        return "file_quality"
    if reason_code in {"NO_TRANSACTIONS_FOUND", "ALL_ZERO_AMOUNTS"}:
        return "structure_error"
    if reason_code.startswith("DATE_COMPLETENESS_FAIL") or reason_code in {
        "AMOUNT_COMPLETENESS_FAIL",
    }:
        return "validation_error"
    if reason_code in {
        "DATE_COMPLETENESS_WARN",
        "AMOUNT_COMPLETENESS_WARN",
        "SUMMARY_MISMATCH_WARN",
    }:
        return "review_required"
    if reason_code == "balance_check:l1_continuity_mismatch":
        return "balance_warning"
    return "input_error"


def _failure_type_for_status(status: str, reason_codes: Sequence[str]) -> str | None:
    if status == "PASS":
        return None
    primary_reason = reason_codes[0] if reason_codes else None
    if primary_reason is None:
        return "input_error" if status == "FAIL" else "review_required"
    return _failure_type_for_reason(primary_reason)


def _summary_for_status(status: str, reason_codes: Sequence[str], row_count: int) -> str:
    if status == "PASS":
        return f"parsed {row_count} transaction rows with no checker warnings"
    if status == "WARN":
        joined = ", ".join(reason_codes)
        return f"parsed {row_count} transaction rows with review warnings: {joined}"
    joined = ", ".join(reason_codes)
    return f"bank statement parsing failed checker validation: {joined}"
