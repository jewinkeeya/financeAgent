from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import JSON, Column, DateTime, MetaData, String, Table, create_engine

from keeya_api.application.benchmark_eval import aggregate_ira_score
from keeya_api.infra.database import reset_engine_cache
from migrations.schema import metadata

NOW = datetime.now(UTC).replace(microsecond=0)
TEST_METADATA = MetaData()
telemetry = Table(
    "telemetry",
    TEST_METADATA,
    Column("id", String(64), primary_key=True),
    Column("company_id", String(64), nullable=False),
    Column("event_type", String(64), nullable=False),
    Column("occurred_at", DateTime(timezone=True), nullable=False),
    Column("metadata", JSON(), nullable=False),
)


def test_ira_aggregation_counts_only_gold_labeled_intent_events(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """IRA 只从带 gold_label 的 intent telemetry 计算。

    无 gold_label 的线上观测事件不能进入分母，跨公司、窗口外和其它 event_type
    也必须被排除，避免把下载或 prompt 成本事件混进 intent 准确率。
    """

    _seed_ira_db(tmp_path, monkeypatch)

    score = aggregate_ira_score(company_id="company_demo", window_days=7)

    assert score == pytest.approx(2 / 3)


def test_ira_aggregation_returns_zero_without_gold_labeled_events(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """空分母返回 0.0，不能伪造成 1.0 或抛出除零异常。

    该 helper 只提供观测聚合，不是 release gate；没有标注样本时应稳定降级。
    """

    _seed_ira_db(tmp_path, monkeypatch, include_gold=False)

    assert aggregate_ira_score(company_id="company_demo", window_days=7) == 0.0


def _seed_ira_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    include_gold: bool = True,
) -> None:
    database_url = f"sqlite:///{tmp_path / 'benchmark_ira.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    telemetry.create(engine)
    rows = [
        _row("evt_demo_unlabeled", "company_demo", NOW - timedelta(days=1), None),
        _row(
            "evt_demo_prompt",
            "company_demo",
            NOW - timedelta(days=1),
            "top_expenses",
            event_type="prompt.completed",
            gold_match=True,
        ),
        _row("evt_other_company", "company_other", NOW - timedelta(days=1), "top_expenses"),
        _row("evt_demo_outside_window", "company_demo", NOW - timedelta(days=14), "top_expenses"),
    ]
    if include_gold:
        rows.extend(
            [
                _row("evt_demo_match_1", "company_demo", NOW - timedelta(days=1), "top_expenses"),
                _row("evt_demo_match_2", "company_demo", NOW - timedelta(days=2), "top_expenses"),
                _row(
                    "evt_demo_mismatch",
                    "company_demo",
                    NOW - timedelta(days=3),
                    "vendor_lookup",
                    gold_match=False,
                ),
            ]
        )
    with engine.begin() as connection:
        connection.execute(telemetry.insert(), rows)
    engine.dispose()
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()


def _row(
    event_id: str,
    company_id: str,
    occurred_at: datetime,
    gold_label: str | None,
    *,
    event_type: str = "intent_classification_event",
    gold_match: bool = True,
) -> dict[str, object]:
    event_metadata: dict[str, object] = {
        "event_type": event_type,
        "raw_query": "top expenses",
        "intent_label": "top_expenses",
        "confidence": 1.0,
        "module": "analysis",
    }
    if gold_label is not None:
        event_metadata["gold_label"] = gold_label
        event_metadata["gold_match"] = gold_match
    return {
        "id": event_id,
        "company_id": company_id,
        "event_type": event_type,
        "occurred_at": occurred_at,
        "metadata": event_metadata,
    }
