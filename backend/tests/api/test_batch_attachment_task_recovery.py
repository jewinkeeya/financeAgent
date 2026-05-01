from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from keeya_domain import TaskState, VerificationStatus

FIXTURE_DIR = Path(__file__).parents[1] / "fixtures/jobs/batch_attachment_recovery"


@dataclass(frozen=True, slots=True)
class _Snapshot:
    source_file_id: str
    job_id: str
    task_state: TaskState
    verification_status: VerificationStatus
    required_action_type: str | None
    error_code: str | None


def _load_fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8"))


def _parse_datetime(value: object) -> object:
    if isinstance(value, str) and value.startswith("2026-"):
        return datetime.fromisoformat(value)
    return value


def _normalize_row(row: dict[str, Any]) -> dict[str, Any]:
    return {key: _parse_datetime(value) for key, value in row.items()}


def _patch_snapshots(monkeypatch: pytest.MonkeyPatch, payload: dict[str, Any]) -> None:
    from keeya_api.infra.batch_attachment_task import recovery

    snapshots = {
        source_file_id: _Snapshot(
            source_file_id=source_file_id,
            job_id=str(snapshot["job_id"]),
            task_state=TaskState(str(snapshot["task_state"])),
            verification_status=VerificationStatus(str(snapshot["verification_status"])),
            required_action_type=(
                str(snapshot["required_action_type"])
                if snapshot.get("required_action_type") is not None
                else None
            ),
            error_code=(
                str(snapshot["error_code"]) if snapshot.get("error_code") is not None else None
            ),
        )
        for source_file_id, snapshot in payload.get("snapshots", {}).items()
    }

    def load_snapshot(*, company_id: str, source_file_id: str) -> _Snapshot | None:
        assert company_id == payload["job"]["company_id"]
        return snapshots.get(source_file_id)

    monkeypatch.setattr(recovery, "load_ocr_job_snapshot", load_snapshot)


@pytest.mark.parametrize(
    "fixture_name",
    [
        "queued_pickup.json",
        "running_active_lease.json",
        "running_expired_requeue.json",
        "converged_partial_success.json",
        "requires_user_action_leave.json",
        "running_expired_retry_exhausted.json",
    ],
)
def test_batch_attachment_recovery_fixtures_map_to_expected_branch(
    fixture_name: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    每条 fixture 都守护一个 `recover_job` 到 batch runtime 的恢复分支映射。
    这些断言先锁定 adapter 纯逻辑，避免 worker pickup 继续依赖
    `lease IS NULL or <= now` 的裸分支，也避免把全失败或未完成 manifest
    错误收敛成 succeeded。
    """
    from keeya_api.infra.batch_attachment_task.recovery import (
        build_batch_attachment_job_recovery_input,
        resolve_batch_attachment_recovery_branch,
    )

    payload = _load_fixture(fixture_name)
    _patch_snapshots(monkeypatch, payload)
    job_row = _normalize_row(payload["job"])
    item_rows = [_normalize_row(row) for row in payload["items"]]
    now = datetime.fromisoformat(payload["now"])

    recovery_input = build_batch_attachment_job_recovery_input(job_row, item_rows, now=now)
    decision = resolve_batch_attachment_recovery_branch(job_row, item_rows, now=now)

    assert recovery_input.business_result_written is payload[
        "expected_business_result_written"
    ]
    assert decision.recovery_input == recovery_input
    assert decision.recovery_outcome.decision == payload["expected_recovery_decision"]
    assert decision.branch == payload["expected_branch"]
    assert decision.recovery_outcome.kept_job_id == payload["job"]["id"]
    assert decision.recovery_outcome.kept_job_version == payload["job"]["job_version"]
    assert decision.recovery_outcome.kept_dedupe_key == payload["job"]["dedupe_key"]


def test_batch_attachment_recovery_blocks_converge_when_child_snapshot_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    manifest 只有 completed-looking item 还不足以证明 batch 结果已写入。
    缺少 child OCR snapshot 且没有 manifest item 级结构化错误时，恢复必须
    保守地拒绝 `converge_succeeded`，否则会把未收口文件静默标成成功批次。
    """
    from keeya_api.infra.batch_attachment_task.recovery import (
        build_batch_attachment_job_recovery_input,
        resolve_batch_attachment_recovery_branch,
    )

    payload = _load_fixture("converged_partial_success.json")
    payload["snapshots"] = {}
    payload["items"][1]["last_error"] = None
    _patch_snapshots(monkeypatch, payload)
    job_row = _normalize_row(payload["job"])
    item_rows = [_normalize_row(row) for row in payload["items"]]
    now = datetime.fromisoformat(payload["now"])

    recovery_input = build_batch_attachment_job_recovery_input(job_row, item_rows, now=now)
    decision = resolve_batch_attachment_recovery_branch(job_row, item_rows, now=now)

    assert recovery_input.business_result_written is False
    assert decision.recovery_outcome.decision != "converge_succeeded"
    assert decision.branch != "finalize"


def test_batch_attachment_recovery_treats_running_item_with_stale_error_as_processing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    retry/restart 现场可能留下上一轮 `last_error`，但 manifest item 仍是
    running/queued 时，业务结果尚未完整落盘。这里锁住 adapter 的保守边界，
    防止把“已有一条成功 + 另一条仍运行但残留错误”误收敛为 partial success。
    """
    from keeya_api.infra.batch_attachment_task.recovery import (
        build_batch_attachment_job_recovery_input,
        resolve_batch_attachment_recovery_branch,
    )

    payload = _load_fixture("converged_partial_success.json")
    payload["items"][1]["task_state"] = "running"
    payload["items"][1]["lease_expires_at"] = payload["now"]
    _patch_snapshots(monkeypatch, payload)
    job_row = _normalize_row(payload["job"])
    item_rows = [_normalize_row(row) for row in payload["items"]]
    now = datetime.fromisoformat(payload["now"])

    recovery_input = build_batch_attachment_job_recovery_input(job_row, item_rows, now=now)
    decision = resolve_batch_attachment_recovery_branch(job_row, item_rows, now=now)

    assert recovery_input.business_result_written is False
    assert decision.recovery_outcome.decision != "converge_succeeded"
    assert decision.branch != "finalize"


def test_batch_attachment_recovery_blocks_converge_for_all_failed_manifest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    全失败批次仍受 retry budget / manual 兜底控制，不能因为所有 manifest item
    都是终态就走 `converge_succeeded`。这守住 PRD 08 的逐文件失败可见性和
    PRD 04 的 retry budget 边界。
    """
    from keeya_api.infra.batch_attachment_task.recovery import (
        build_batch_attachment_job_recovery_input,
        resolve_batch_attachment_recovery_branch,
    )

    payload = _load_fixture("converged_partial_success.json")
    payload["snapshots"] = {}
    payload["items"][0]["task_state"] = "failed"
    payload["items"][0]["last_error"] = json.dumps(
        {
            "error_code": "OCR_RESULT_FAILED",
            "failure_reason": "failed",
            "next_action": "retry_batch",
        },
        separators=(",", ":"),
    )
    _patch_snapshots(monkeypatch, payload)
    job_row = _normalize_row(payload["job"])
    item_rows = [_normalize_row(row) for row in payload["items"]]
    now = datetime.fromisoformat(payload["now"])

    recovery_input = build_batch_attachment_job_recovery_input(job_row, item_rows, now=now)
    decision = resolve_batch_attachment_recovery_branch(job_row, item_rows, now=now)

    assert recovery_input.business_result_written is False
    assert decision.recovery_outcome.decision != "converge_succeeded"
    assert decision.branch != "finalize"
