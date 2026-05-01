from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import cast
from uuid import uuid4

from keeya_api.application.benchmark_eval import resolve_benchmark_eval_output_root

_SAFE_IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.+-]*$")
DEFAULT_BENCHMARK_BASELINE_VERSION = "stable"


def resolve_baseline_root() -> Path:
    # baseline 是离线 benchmark artifact，不是业务数据库真相。
    # 默认复用 benchmark output root 下的 baselines 目录，既能跟随测试环境隔离，
    # 也避免为版本快照引入 migration 或新的正式结果表。
    configured_root = os.getenv("KEEYA_BENCHMARK_BASELINE_ROOT")
    if configured_root:
        return Path(configured_root).expanduser().resolve()
    return (resolve_benchmark_eval_output_root() / "baselines").resolve()


def resolve_baseline_path(
    suite: str,
    version_tag: str,
    *,
    baseline_root: Path | None = None,
) -> Path:
    # suite/version_tag 来自 benchmark 调用上下文，最终会参与路径拼接。
    # 这里先做白名单校验，禁止路径分隔符、`..` 或空值穿透到文件系统层。
    safe_suite = _safe_identifier(suite)
    safe_version = _safe_identifier(version_tag)
    root = (baseline_root or resolve_baseline_root()).expanduser().resolve()
    return root / safe_suite / f"{safe_version}.json"


def save_baseline(
    suite: str,
    version_tag: str,
    results_json: Mapping[str, object],
    *,
    baseline_root: Path | None = None,
) -> dict[str, object]:
    # 快照 envelope 保留少量治理元数据，但 comparison 读取的真实
    # benchmark 结果始终放在 `results_json`，避免后续把保存时间等元数据误当指标。
    snapshot: dict[str, object] = {
        "suite": _safe_identifier(suite),
        "version_tag": _safe_identifier(version_tag),
        "saved_at": _utc_now_isoformat(),
        "sample_ids": extract_sample_ids(results_json),
        "results_json": _json_compatible_mapping(results_json),
    }
    path = resolve_baseline_path(suite, version_tag, baseline_root=baseline_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temporary_path.write_text(
            json.dumps(snapshot, ensure_ascii=True, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        temporary_path.replace(path)
    except Exception:
        if temporary_path.exists():
            temporary_path.unlink()
        raise
    return snapshot


def load_baseline(
    suite: str,
    version_tag: str,
    *,
    baseline_root: Path | None = None,
) -> dict[str, object] | None:
    # 无 baseline 是首次运行的正常状态，返回 None 交由 comparison
    # 决定是否初始化；但一旦文件存在，JSON 解析错误应直接暴露为损坏快照。
    path = resolve_baseline_path(suite, version_tag, baseline_root=baseline_root)
    if not path.exists():
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"benchmark baseline snapshot must be a JSON object: {path}")
    return cast(dict[str, object], payload)


def extract_sample_ids(payload: Mapping[str, object]) -> list[str]:
    # 不同 suite runner 的 JSON schema 不完全一致，因此 sample_id
    # 抽取走递归公共字段，而不是绑定某一个 runner 的 `samples` 路径。
    sample_ids: list[str] = []
    seen: set[str] = set()
    _collect_sample_ids(payload, sample_ids=sample_ids, seen=seen)
    return sample_ids


def _collect_sample_ids(
    value: object,
    *,
    sample_ids: list[str],
    seen: set[str],
) -> None:
    if isinstance(value, Mapping):
        raw_sample_id = value.get("sample_id")
        if isinstance(raw_sample_id, str) and raw_sample_id and raw_sample_id not in seen:
            seen.add(raw_sample_id)
            sample_ids.append(raw_sample_id)
        for nested_value in value.values():
            _collect_sample_ids(nested_value, sample_ids=sample_ids, seen=seen)
        return
    if isinstance(value, list):
        for item in value:
            _collect_sample_ids(item, sample_ids=sample_ids, seen=seen)


def _safe_identifier(value: str) -> str:
    normalized = value.strip()
    if (
        not normalized
        or normalized in {".", ".."}
        or "/" in normalized
        or "\\" in normalized
        or _SAFE_IDENTIFIER_PATTERN.fullmatch(normalized) is None
    ):
        raise ValueError(f"unsafe benchmark baseline identifier: {value!r}")
    return normalized


def _json_compatible_mapping(value: Mapping[str, object]) -> dict[str, object]:
    # 通过一次 json round-trip 收窄为可持久化 payload，避免 Path、
    # datetime 等运行时对象被悄悄塞进 baseline，后续 load 时又无法稳定复现。
    encoded = json.dumps(value, ensure_ascii=True, sort_keys=True)
    decoded = json.loads(encoded)
    if not isinstance(decoded, dict):
        raise ValueError("benchmark baseline results_json must encode to a JSON object")
    return cast(dict[str, object], decoded)


def _utc_now_isoformat() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
