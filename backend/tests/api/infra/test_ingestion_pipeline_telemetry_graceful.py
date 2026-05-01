from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import JSON, Column, DateTime, MetaData, String, Table, create_engine, select
from sqlalchemy.engine import Engine

from keeya_api.infra import ingestion_pipeline_telemetry as telemetry_helpers
from keeya_api.infra.database import reset_engine_cache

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


@pytest.fixture(autouse=True)
def reset_telemetry_unavailable_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """每个用例都重置进程内静默窗，避免全局状态污染其他测试。"""

    monkeypatch.setattr(telemetry_helpers, "_unavailable_until", None, raising=False)


@pytest.fixture()
def fake_clock(monkeypatch: pytest.MonkeyPatch) -> dict[str, float]:
    """用例通过固定 Unix 秒模拟 60s 过期，不依赖真实 sleep。"""

    current = {"now": 1_000.0}
    monkeypatch.setattr(
        telemetry_helpers,
        "_current_unix_ts",
        lambda: current["now"],
        raising=False,
    )
    return current


def test_unavailable_source_warns_once_then_silences_record_helpers_and_lookup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    fake_clock: dict[str, float],
) -> None:
    """观测源缺失只允许第一次 warning，随后 60s 内全链路静默降级。"""

    _seed_telemetry_db(tmp_path, monkeypatch, create_telemetry=False)
    caplog.set_level(logging.WARNING, logger=telemetry_helpers.logger.name)

    assert (
        telemetry_helpers.record_upload_event(
            "company_demo",
            "user_finance_1",
            "source_file_1",
            "application/pdf",
            10,
            1,
            "desktop",
            dedup_hit=False,
        )
        is None
    )
    first_warnings = _telemetry_warnings(caplog)
    assert len(first_warnings) == 1
    assert "external telemetry source unavailable" in first_warnings[0].getMessage()
    assert first_warnings[0].exc_info is None

    caplog.clear()
    fake_clock["now"] += 30

    # 静默窗内必须在进入 DB/insert 前短路，避免 telemetry 源缺失时
    # 每个调用点继续打开连接并打印 traceback；这里用哨兵函数守住该不变量。
    def fail_insert(**_: object) -> None:
        raise AssertionError("silent telemetry window must not call insert")

    def fail_get_engine() -> object:
        raise AssertionError("silent telemetry window must not open database")

    monkeypatch.setattr(telemetry_helpers, "_insert_external_telemetry_event", fail_insert)
    monkeypatch.setattr(telemetry_helpers, "get_engine", fail_get_engine)

    assert (
        telemetry_helpers.record_upload_route_decided(
            "company_demo",
            "user_finance_1",
            "source_file_1",
            1,
            surface="ingestion_panel",
            source_file_kind="invoice",
            intake_route="voucher_intake",
        )
        is None
    )
    assert (
        telemetry_helpers.record_dispatch_event(
            "company_demo",
            "source_file_1",
            "dispatch_failed",
            reason_code="dispatch_failed",
        )
        is None
    )
    assert (
        telemetry_helpers.record_chat_link_event(
            "company_demo",
            "web:desktop:finance-session",
            source_file_id="source_file_1",
            job_id="job_1",
            intent="invoice_ocr",
        )
        is None
    )
    assert (
        telemetry_helpers._lookup_recent_chat_session_id(
            company_id="company_demo",
            source_file_id="source_file_1",
            job_id="job_1",
        )
        is None
    )
    assert _telemetry_warnings(caplog) == []


def test_unavailable_source_retries_after_ttl_and_refreshes_silent_window(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    fake_clock: dict[str, float],
) -> None:
    """静默窗过期后自动尝试一次；仍不可用时重新进入 60s 静默。"""

    _seed_telemetry_db(tmp_path, monkeypatch, create_telemetry=False)
    caplog.set_level(logging.WARNING, logger=telemetry_helpers.logger.name)

    assert (
        telemetry_helpers.record_upload_event(
            "company_demo",
            "user_finance_1",
            "source_file_1",
            "application/pdf",
            10,
            1,
            "desktop",
            dedup_hit=False,
        )
        is None
    )
    assert len(_telemetry_warnings(caplog)) == 1

    caplog.clear()
    fake_clock["now"] = 1_059.9
    assert (
        telemetry_helpers.record_dispatch_event(
            "company_demo",
            "source_file_1",
            "dispatch_failed",
            reason_code="dispatch_failed",
        )
        is None
    )
    assert _telemetry_warnings(caplog) == []

    fake_clock["now"] = 1_060.1
    assert (
        telemetry_helpers.record_dispatch_event(
            "company_demo",
            "source_file_1",
            "dispatch_failed",
            reason_code="dispatch_failed",
        )
        is None
    )
    retry_warnings = _telemetry_warnings(caplog)
    assert len(retry_warnings) == 1
    assert "external telemetry source unavailable" in retry_warnings[0].getMessage()

    caplog.clear()
    fake_clock["now"] = 1_070.0
    assert (
        telemetry_helpers.record_chat_link_event(
            "company_demo",
            "web:desktop:finance-session",
            source_file_id="source_file_1",
            job_id="job_1",
            intent="invoice_ocr",
        )
        is None
    )
    assert _telemetry_warnings(caplog) == []


def test_source_recovery_after_ttl_writes_events_and_allows_missing_chat_session_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    fake_clock: dict[str, float],
) -> None:
    """源恢复后只在 TTL 过期后写入；chat session 缺失不阻断事件。"""

    engine = _seed_telemetry_db(tmp_path, monkeypatch, create_telemetry=False)
    caplog.set_level(logging.WARNING, logger=telemetry_helpers.logger.name)

    assert (
        telemetry_helpers._lookup_recent_chat_session_id(
            company_id="company_demo",
            source_file_id="source_file_1",
            job_id="job_1",
        )
        is None
    )
    assert len(_telemetry_warnings(caplog)) == 1

    telemetry.create(engine)
    caplog.clear()
    fake_clock["now"] = 1_050.0
    assert (
        telemetry_helpers.record_upload_route_decided(
            "company_demo",
            "user_finance_1",
            "source_file_1",
            1,
            surface="ingestion_panel",
            source_file_kind="invoice",
            intake_route="voucher_intake",
        )
        is None
    )
    assert _telemetry_rows(engine) == []
    assert _telemetry_warnings(caplog) == []

    fake_clock["now"] = 1_060.1
    upload_metadata = telemetry_helpers.record_upload_received(
        "company_demo",
        "user_finance_1",
        "source_file_1",
        "application/pdf",
        10,
        1,
        "desktop",
        dedup_hit=False,
    )
    route_metadata = telemetry_helpers.record_upload_route_decided(
        "company_demo",
        "user_finance_1",
        "source_file_1",
        2,
        surface="ingestion_panel",
        source_file_kind="invoice",
        intake_route="voucher_intake",
    )
    chat_link_metadata = telemetry_helpers.record_chat_link_event(
        "company_demo",
        None,
        source_file_id="source_file_1",
        job_id="job_1",
        intent="invoice_ocr",
    )

    rows = _telemetry_rows(engine)
    assert upload_metadata == rows[0]["metadata"]
    assert rows[0]["event_type"] == "upload_event"
    assert route_metadata == rows[1]["metadata"]
    assert rows[1]["event_type"] == "upload.route_decided"
    assert chat_link_metadata == rows[2]["metadata"]
    assert rows[2]["event_type"] == "chat_link_event"
    assert "chat_session_id" not in rows[2]["metadata"]
    assert _telemetry_warnings(caplog) == []


def _seed_telemetry_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    create_telemetry: bool,
) -> Engine:
    database_url = f"sqlite:///{tmp_path / 'ingestion_pipeline_telemetry_graceful.db'}"
    engine = create_engine(database_url, future=True)
    if create_telemetry:
        telemetry.create(engine)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    return engine


def _telemetry_rows(engine: Engine) -> list[dict[str, Any]]:
    with engine.begin() as connection:
        return [
            dict(row)
            for row in connection.execute(select(telemetry).order_by(telemetry.c.occurred_at))
            .mappings()
            .all()
        ]


def _telemetry_warnings(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [
        record
        for record in caplog.records
        if record.name == telemetry_helpers.logger.name and record.levelno >= logging.WARNING
    ]
