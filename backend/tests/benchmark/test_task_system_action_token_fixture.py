from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping
from pathlib import Path

FIXTURE_PATH = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "task_system_action_token"
    / "lifecycle_matrix.json"
)
JOB_TYPES = ("approval", "reconciliation", "reporting")
TOKEN_STATES = (
    "issued",
    "consumed",
    "expired",
    "superseded",
    "revoked",
    "replayed",
    "lock_lost",
    "wrong_actor_rejected",
)
REQUIRED_FIELDS = frozenset({"sample_id", "job_type", "token_state", "actor", "tenant_id"})
FAILURE_FIELDS = frozenset({"failure_type", "reason_code", "blocks_release"})


def test_task_system_action_token_benchmark_fixture_covers_full_matrix() -> None:
    """任务系统 action_token benchmark fixture 必须覆盖 8 状态 x 3 job_type。"""

    samples = _load_samples(FIXTURE_PATH)

    assert len(samples) >= 24
    assert {
        (str(sample["job_type"]), str(sample["token_state"])) for sample in samples
    } == {(job_type, token_state) for job_type in JOB_TYPES for token_state in TOKEN_STATES}
    assert Counter(str(sample["token_state"]) for sample in samples) == {
        token_state: 3 for token_state in TOKEN_STATES
    }


def test_task_system_action_token_benchmark_failure_metadata_is_release_blocking() -> None:
    """失败样本必须带 job/token/actor/tenant 定位字段，且明确阻断发布。"""

    samples = _load_samples(FIXTURE_PATH)
    failures = [sample for sample in samples if sample.get("expected_http_status") != 200]

    assert failures
    for sample in failures:
        assert REQUIRED_FIELDS.issubset(sample)
        assert FAILURE_FIELDS.issubset(sample)
        assert sample["blocks_release"] is True
        assert str(sample["reason_code"]).strip()


def test_task_system_action_token_benchmark_fixture_empty_list_fails(tmp_path: Path) -> None:
    """空 fixture 不能被 benchmark gate 误判为 pass。"""

    empty_fixture = tmp_path / "empty.json"
    empty_fixture.write_text('{"samples": []}', encoding="utf-8")

    try:
        _load_samples(empty_fixture)
    except AssertionError as exc:
        assert "fixture samples must not be empty" in str(exc)
    else:
        raise AssertionError("empty task-system action-token fixture unexpectedly passed")


def _load_samples(path: Path) -> list[Mapping[str, object]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(payload, Mapping)
    raw_samples = payload.get("samples")
    assert isinstance(raw_samples, list)
    assert raw_samples, "fixture samples must not be empty"
    samples: list[Mapping[str, object]] = []
    for raw_sample in raw_samples:
        assert isinstance(raw_sample, Mapping)
        assert REQUIRED_FIELDS.issubset(raw_sample)
        samples.append(raw_sample)
    return samples
