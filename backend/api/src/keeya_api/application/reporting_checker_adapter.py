"""Reporting verifier/checker adapter.

该适配层把 report finalize / export exposure 的 verifier 门禁集中到一个小模块，
让 `reporting.py` 可以继续作为 facade 暴露旧的 monkeypatch 入口，同时避免把
同步 verifier 细节散落在生成和读取服务中。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from fastapi import HTTPException, status

from keeya_api.application.verifier import sync_gate as verifier_sync_gate
from keeya_api.application.verifier.sync_gate import SyncVerifierGateDecision
from keeya_domain import VerificationStatus


def evaluate_report_verifier_gate(
    *,
    operation: str,
    prompt_id: str,
    reason_codes: Sequence[str],
    runtime_context: Mapping[str, object],
    verdict: VerificationStatus = VerificationStatus.PASS,
    block_on_warn: bool = False,
) -> SyncVerifierGateDecision:
    """执行 reporting 模块同步 verifier 门禁。"""

    if operation == "report_finalize":
        return verifier_sync_gate.evaluate(
            entry_point="report_finalize",
            module_hint="reporting",
            operation="generate_report",
            prompt_id=prompt_id,
            reason_codes=tuple(reason_codes),
            runtime_context=dict(runtime_context),
            verdict=verdict,
            block_on_warn=block_on_warn,
        )
    return verifier_sync_gate.evaluate_sync_verifier_gate(
        module_hint="reporting",
        operation=operation,
        prompt_id=prompt_id,
        reason_codes=tuple(reason_codes),
        runtime_context=dict(runtime_context),
        verdict=verdict,
        block_on_warn=block_on_warn,
    )


def raise_if_report_gate_blocked(
    *,
    reason_code: str,
    gate: SyncVerifierGateDecision,
) -> None:
    """把 verifier 阻断结果映射为稳定 HTTP 409 detail。"""

    if gate.allow_write:
        return
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=verifier_sync_gate.build_verifier_gate_block_detail(reason_code, gate),
    )
