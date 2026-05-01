from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

INVOICE_LIVE_SMOKE_PATH = Path(
    "output/verification/invoice-live-smoke-summary.json"
)
BANK_LIVE_SMOKE_PATH = Path(
    "output/verification/bank-live-smoke-summary.json"
)

INVOICE_PROMPT_REF = "backend/prompts/tasks/ingestion/parse_invoice_document.md"
BANK_PROMPT_REF = "backend/prompts/tasks/ingestion/parse_bank_statement.md"


def build_live_smoke_evidence(
    *,
    invoice_path: Path = INVOICE_LIVE_SMOKE_PATH,
    bank_path: Path = BANK_LIVE_SMOKE_PATH,
) -> dict[str, dict[str, object]]:
    """
    中文注释：公开版不携带内部 verification 文档；本 reader 只读取调用方显式
    传入或本地 output 下生成的 smoke JSON，并归一化为 release gate 可消费的
    机器证据。它不读取 markdown、不信任人工文案，也不把 fake/skip 证据包装成
    live 发布证据。
    """

    invoice_summary = normalize_live_smoke_summary(
        chain="invoice",
        path=invoice_path,
        prompt_ref=INVOICE_PROMPT_REF,
    )
    return {
        "invoice": invoice_summary,
        "ocr": normalize_live_smoke_summary(
            chain="ocr",
            path=invoice_path,
            prompt_ref=INVOICE_PROMPT_REF,
        ),
        "bank_statement": normalize_live_smoke_summary(
            chain="bank_statement",
            path=bank_path,
            prompt_ref=BANK_PROMPT_REF,
        ),
    }


def normalize_live_smoke_summary(
    *,
    chain: str,
    path: Path,
    prompt_ref: str,
) -> dict[str, object]:
    resolved_path = _resolve_input_path(path)
    if not resolved_path.exists():
        return _blocked_summary(
            path=path,
            mode="",
            reason_code="live_smoke_summary_missing",
        )
    try:
        payload = json.loads(resolved_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return _blocked_summary(
            path=path,
            mode="",
            reason_code="live_smoke_summary_malformed",
        )
    if not isinstance(payload, Mapping):
        return _blocked_summary(
            path=path,
            mode="",
            reason_code="live_smoke_summary_malformed",
        )

    fixtures = payload.get("fixtures")
    if not isinstance(fixtures, Sequence) or isinstance(fixtures, (str, bytes)):
        return _blocked_summary(
            path=path,
            mode=_string(payload.get("mode")),
            reason_code="live_smoke_summary_empty",
        )

    fixture_rows = [row for row in fixtures if isinstance(row, Mapping)]
    if not fixture_rows:
        return _blocked_summary(
            path=path,
            mode=_string(payload.get("mode")),
            reason_code="live_smoke_summary_empty",
        )

    mode = _resolve_mode(payload, fixture_rows)
    pass_count = 0
    fail_samples: list[dict[str, object]] = []
    samples: list[dict[str, object]] = []
    reason_codes: list[str] = []
    for row in fixture_rows:
        normalized_sample = _normalized_sample(
            chain=chain,
            row=row,
            prompt_ref=prompt_ref,
            payload_mode=mode,
        )
        samples.append(normalized_sample)
        if _sample_required_field_missing(row):
            _append_reason(reason_codes, "live_smoke_sample_required_field_missing")
        passed = _row_passed(chain=chain, row=row)
        if passed:
            pass_count += 1
            continue
        reason_code = _first_reason_code(row) or "live_smoke_sample_failed"
        _append_reason(reason_codes, reason_code)
        fail_samples.append(
            {
                "sample_id": _sample_id(chain=chain, row=row),
                "sample_hash": _string(row.get("sample_hash")),
                "tenant_id": _tenant_id(row),
                "module_hint": (
                    "ocr.invoice" if chain in {"invoice", "ocr"} else "ocr.bank_statement"
                ),
                "reason_code": reason_code,
                "provider_mode": _provider_mode(row, payload_mode=mode),
                "prompt_ref": _string(row.get("prompt_ref")) or prompt_ref,
            }
        )

    sample_count = len(fixture_rows)
    return {
        "artifact_path": str(path),
        "mode": mode,
        "pass_rate": pass_count / sample_count,
        "sample_count": sample_count,
        "samples": samples,
        "fail_samples": fail_samples,
        "reason_codes": reason_codes,
    }


def _resolve_input_path(path: Path) -> Path:
    if path.is_absolute() or path.exists():
        return path
    # AI 编辑注释：worker tests 常以 `backend/` 作为 cwd 运行；归档证据路径
    # 仍按仓库根目录记录。这里只做只读路径解析，不改变 artifact_path 的兼容输出。
    repo_root_candidate = Path(__file__).resolve().parents[5] / path
    if repo_root_candidate.exists():
        return repo_root_candidate
    return path


def _blocked_summary(*, path: Path, mode: str, reason_code: str) -> dict[str, object]:
    return {
        "artifact_path": str(path),
        "mode": mode,
        "pass_rate": 0.0,
        "sample_count": 0,
        "samples": [],
        "fail_samples": [],
        "reason_codes": [reason_code],
    }


def _resolve_mode(
    payload: Mapping[str, object],
    fixture_rows: Sequence[Mapping[str, object]],
) -> str:
    payload_mode = _string(payload.get("mode"))
    if payload_mode:
        return payload_mode.lower()
    row_modes = {
        _string(row.get("mode")).lower()
        for row in fixture_rows
        if _string(row.get("mode"))
    }
    if len(row_modes) == 1:
        return next(iter(row_modes))
    return ""


def _row_passed(*, chain: str, row: Mapping[str, object]) -> bool:
    if chain in {"invoice", "ocr"}:
        return _string(row.get("status")).lower() == "succeeded" and not _string(
            row.get("reason_code")
        )
    status = _string(row.get("verification_status")).upper()
    return status in {"PASS", "WARN"} and _int_value(row.get("transaction_count")) > 0


def _first_reason_code(row: Mapping[str, object]) -> str:
    direct = _string(row.get("reason_code"))
    if direct and direct.lower() != "none":
        return direct
    reason_codes = row.get("reason_codes")
    if isinstance(reason_codes, Sequence) and not isinstance(reason_codes, (str, bytes)):
        for code in reason_codes:
            normalized = _string(code)
            if normalized:
                return normalized
    return ""


def _sample_id(*, chain: str, row: Mapping[str, object]) -> str:
    if chain in {"invoice", "ocr"}:
        return _string(row.get("fixture")) or "invoice-live-smoke-sample"
    return (
        _string(row.get("source_file_id"))
        or _string(row.get("fixture"))
        or "bank-live-smoke-sample"
    )


def _normalized_sample(
    *,
    chain: str,
    row: Mapping[str, object],
    prompt_ref: str,
    payload_mode: str,
) -> dict[str, object]:
    verdict = _verdict(chain=chain, row=row)
    return {
        "sample_id": _sample_id(chain=chain, row=row),
        "sample_hash": _string(row.get("sample_hash")),
        "tenant_id": _tenant_id(row),
        "latency_ms": _optional_int(row.get("latency_ms")) or 0,
        "reason_code": _first_reason_code(row),
        "verdict": verdict,
        "business_result_generated": _business_result_generated(row, verdict=verdict),
        "job_id": _job_id(chain=chain, row=row),
        "provider_mode": _provider_mode(row, payload_mode=payload_mode),
        "prompt_ref": _string(row.get("prompt_ref")) or prompt_ref,
    }


def _sample_required_field_missing(row: Mapping[str, object]) -> bool:
    return (
        not _string(row.get("sample_hash"))
        or not _tenant_id(row)
        or _optional_int(row.get("latency_ms")) is None
        or not _string(row.get("verdict"))
    )


def _business_result_generated(row: Mapping[str, object], *, verdict: str) -> bool:
    explicit = row.get("business_result_generated")
    if isinstance(explicit, bool):
        return explicit
    return verdict in {"PASS", "WARN"}


def _job_id(*, chain: str, row: Mapping[str, object]) -> str:
    explicit = _string(row.get("job_id"))
    if explicit:
        return explicit
    return f"live-smoke:{chain}:{_sample_id(chain=chain, row=row)}"


def _tenant_id(row: Mapping[str, object]) -> str:
    return _string(row.get("tenant_id")) or _string(row.get("company_id"))


def _provider_mode(row: Mapping[str, object], *, payload_mode: str) -> str:
    return (
        _string(row.get("provider_mode")).lower()
        or _string(row.get("mode")).lower()
        or payload_mode
    )


def _verdict(*, chain: str, row: Mapping[str, object]) -> str:
    explicit = _string(row.get("verdict")).upper()
    if explicit:
        return explicit
    return "PASS" if _row_passed(chain=chain, row=row) else "FAIL"


def _append_reason(reason_codes: list[str], reason_code: str) -> None:
    if reason_code and reason_code not in reason_codes:
        reason_codes.append(reason_code)


def _int_value(value: object) -> int:
    normalized = _optional_int(value)
    if normalized is None:
        return 0
    return normalized


def _optional_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _string(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()
