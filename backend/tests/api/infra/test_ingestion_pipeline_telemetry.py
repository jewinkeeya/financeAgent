from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import JSON, Column, DateTime, MetaData, String, Table, create_engine, select
from sqlalchemy.engine import Engine

from keeya_api.infra import ingestion_pipeline_telemetry as telemetry_helpers
from keeya_api.infra.database import reset_engine_cache
from keeya_api.infra.ingestion_pipeline_telemetry import (
    _UPLOAD_PRIMARY_REASON_CODES,
    _attach_chat_session_id_from_recent_chat_link,
    record_chat_link_event,
    record_dispatch_event,
    record_manual_intervention_required,
    record_upload_event,
    record_upload_no_business_result,
    record_upload_received,
    record_upload_route_decided,
)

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
def reset_telemetry_unavailable_cache() -> None:
    """模块级静默窗是生产降噪状态，测试之间必须显式隔离。"""

    telemetry_helpers._unavailable_until = None
    yield
    telemetry_helpers._unavailable_until = None


def test_record_upload_related_events_write_metadata_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """上传相关 helper 必须把 PRD 字段稳定写入既有 telemetry.metadata。

    这里显式覆盖 `received / route_decided / no_business_result /
    manual_intervention.required` 四类 helper，守住“不新增表结构、不改 sink”的边界。
    """

    engine = _seed_telemetry_db(tmp_path, monkeypatch, create_telemetry=True)

    upload_received_metadata = record_upload_received(
        "company_demo",
        "user_finance_1",
        "source_file_1",
        "application/pdf",
        1234,
        42,
        "desktop",
        dedup_hit=False,
    )
    route_decided_metadata = record_upload_route_decided(
        "company_demo",
        "user_finance_1",
        "source_file_1",
        17,
        surface="main_chat",
        source_file_kind="invoice",
        intake_route="voucher_intake",
    )
    no_business_result_metadata = record_upload_no_business_result(
        "company_demo",
        "user_finance_1",
        "source_file_1",
        29,
        primary_reason_code="OCR_FAIL",
        next_action="retry_ocr",
    )
    manual_intervention_metadata = record_manual_intervention_required(
        "company_demo",
        "user_finance_1",
        "source_file_1",
        31,
        intake_route="voucher_intake",
        blocking_item="manual_review_required",
        next_action="manual_review",
    )
    dispatch_metadata = record_dispatch_event(
        "company_demo",
        "source_file_1",
        "invoice_ocr",
        job_id="job_1",
    )
    chat_metadata = record_chat_link_event(
        "company_demo",
        "web:desktop:finance-session",
        source_file_id="source_file_1",
        job_id="job_1",
        intent="invoice_ocr",
    )

    rows = _telemetry_rows(engine)
    assert [row["event_type"] for row in rows] == [
        "upload_event",
        "upload.route_decided",
        "upload.no_business_result",
        "manual_intervention.required",
        "dispatch_event",
        "chat_link_event",
    ]
    assert upload_received_metadata == rows[0]["metadata"]
    assert upload_received_metadata["company_id"] == "company_demo"
    assert upload_received_metadata["company_ref"] == "company_demo"
    assert upload_received_metadata["mime"] == "application/pdf"
    assert upload_received_metadata["size"] == 1234
    assert upload_received_metadata["channel"] == "desktop"
    assert upload_received_metadata["dedup_hit"] is False

    assert route_decided_metadata == rows[1]["metadata"]
    assert route_decided_metadata["surface"] == "main_chat"
    assert route_decided_metadata["source_file_kind"] == "invoice"
    assert route_decided_metadata["intake_route"] == "voucher_intake"
    assert "dedup_hit" not in route_decided_metadata

    assert no_business_result_metadata == rows[2]["metadata"]
    assert no_business_result_metadata["business_result_generated"] is False
    assert no_business_result_metadata["primary_reason_code"] == "OCR_FAIL"
    assert no_business_result_metadata["next_action"] == "retry_ocr"

    assert manual_intervention_metadata == rows[3]["metadata"]
    assert manual_intervention_metadata["intake_route"] == "voucher_intake"
    assert manual_intervention_metadata["blocking_item"] == "manual_review_required"
    assert manual_intervention_metadata["next_action"] == "manual_review"

    assert rows[4]["metadata"] == dispatch_metadata
    assert rows[5]["metadata"] == chat_metadata
    for metadata in (
        upload_received_metadata,
        route_decided_metadata,
        no_business_result_metadata,
        manual_intervention_metadata,
    ):
        assert metadata["event_id"]
        assert metadata["event_type"]
        assert metadata["company_id"] == "company_demo"
        assert metadata["actor_id"] == "user_finance_1"
        assert metadata["source_file_id"] == "source_file_1"
        assert isinstance(metadata["latency_ms"], int)
        assert metadata["latency_ms"] >= 0
    forbidden_keys = {"file_text", "raw_content", "chat_text", "amount", "bank_account_id"}
    assert all(forbidden_keys.isdisjoint(row["metadata"]) for row in rows)


def test_record_upload_event_alias_preserves_received_shape(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """旧入口 `record_upload_event` 必须继续兼容既有调用方。"""

    engine = _seed_telemetry_db(tmp_path, monkeypatch, create_telemetry=True)

    alias_metadata = record_upload_event(
        "company_demo",
        "user_finance_1",
        "source_file_alias",
        "application/pdf",
        88,
        5,
        "desktop",
        dedup_hit=True,
    )

    rows = _telemetry_rows(engine)
    assert len(rows) == 1
    assert rows[0]["event_type"] == "upload_event"
    assert rows[0]["metadata"] == alias_metadata
    assert alias_metadata["source_file_id"] == "source_file_alias"
    assert alias_metadata["dedup_hit"] is True
    assert alias_metadata["company_id"] == "company_demo"


def test_record_helpers_warn_and_return_none_when_telemetry_source_is_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """观测表缺失只能降级 warning，不能把上传/派单主路径打失败。"""

    _seed_telemetry_db(tmp_path, monkeypatch, create_telemetry=False)
    caplog.set_level(logging.WARNING, logger=telemetry_helpers.logger.name)

    assert (
        record_upload_received(
            "company_demo",
            "user_finance_1",
            "source_file_1",
            "application/pdf",
            10,
            1,
            "desktop",
            dedup_hit=True,
        )
        is None
    )
    assert (
        record_upload_route_decided(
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
        record_upload_no_business_result(
            "company_demo",
            "user_finance_1",
            "source_file_1",
            1,
            primary_reason_code="UNKNOWN",
            next_action="manual_review",
        )
        is None
    )
    assert (
        record_manual_intervention_required(
            "company_demo",
            "user_finance_1",
            "source_file_1",
            1,
            intake_route="voucher_intake",
            blocking_item="manual_review_required",
            next_action="manual_review",
        )
        is None
    )
    assert (
        record_dispatch_event(
            "company_demo",
            "source_file_1",
            "dispatch_failed",
            reason_code="dispatch_failed",
        )
        is None
    )
    assert (
        record_chat_link_event(
            "company_demo",
            "web:desktop:finance-session",
            source_file_id="source_file_1",
            job_id="job_1",
            intent="invoice_ocr",
        )
        is None
    )

    warnings = [
        record
        for record in caplog.records
        if record.name == telemetry_helpers.logger.name and record.levelno >= logging.WARNING
    ]
    assert len(warnings) == 1
    assert "external telemetry source unavailable" in warnings[0].getMessage()
    assert warnings[0].exc_info is None


def test_attach_chat_session_id_uses_latest_company_scoped_job_match(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """worker 接力只能按 company/job 读取最近 chat_link_event。

    这不是业务真相查询，只是给已生成的 telemetry dict 增加可选关联字段；原事件
    不应被原地修改，避免调用方复用 payload 时出现隐式副作用。
    """

    engine = _seed_telemetry_db(tmp_path, monkeypatch, create_telemetry=True)
    older = datetime(2026, 4, 17, 10, 0, tzinfo=UTC)
    newer = older + timedelta(minutes=5)
    with engine.begin() as connection:
        connection.execute(
            telemetry.insert(),
            [
                _chat_link_row(
                    event_id="event_old",
                    company_id="company_demo",
                    occurred_at=older,
                    chat_session_id="session_old",
                    source_file_id="source_file_1",
                    job_id="job_1",
                ),
                _chat_link_row(
                    event_id="event_new",
                    company_id="company_demo",
                    occurred_at=newer,
                    chat_session_id="session_new",
                    source_file_id="source_file_1",
                    job_id="job_1",
                ),
                _chat_link_row(
                    event_id="event_other_company",
                    company_id="company_other",
                    occurred_at=newer + timedelta(minutes=5),
                    chat_session_id="session_other",
                    source_file_id="source_file_1",
                    job_id="job_1",
                ),
            ],
        )

    original_event = {"event_type": "verification.completed", "job_id": "job_1"}
    attached = _attach_chat_session_id_from_recent_chat_link(
        [original_event],
        company_id="company_demo",
        source_file_id="source_file_1",
        job_id="job_1",
    )
    missed = _attach_chat_session_id_from_recent_chat_link(
        [original_event],
        company_id="company_demo",
        source_file_id="missing_file",
        job_id="missing_job",
    )

    assert attached[0]["chat_session_id"] == "session_new"
    assert "chat_session_id" not in original_event
    assert missed == [original_event]


@pytest.mark.parametrize(
    "reason_code",
    [
        "PROVIDER_QUOTA_EXCEEDED",
        "PROVIDER_EMPTY_RESPONSE",
        "PROVIDER_TIMEOUT",
        "PROVIDER_NETWORK_ERROR",
    ],
)
def test_upload_primary_reason_codes_accept_invoice_provider_failures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reason_code: str,
) -> None:
    """上传无业务结果 telemetry 必须允许 invoice provider 四类结构化失败码。"""

    engine = _seed_telemetry_db(tmp_path, monkeypatch, create_telemetry=True)

    metadata = record_upload_no_business_result(
        "company_demo",
        "user_finance_1",
        "source_file_provider_failure",
        11,
        primary_reason_code=reason_code,
        next_action="retry_ocr",
    )

    rows = _telemetry_rows(engine)
    assert reason_code in _UPLOAD_PRIMARY_REASON_CODES
    assert metadata == rows[0]["metadata"]
    assert metadata is not None
    assert metadata["primary_reason_code"] == reason_code
    assert metadata["business_result_generated"] is False


def _seed_telemetry_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    create_telemetry: bool,
) -> Engine:
    database_url = f"sqlite:///{tmp_path / 'ingestion_pipeline_telemetry.db'}"
    engine = create_engine(database_url, future=True)
    if create_telemetry:
        telemetry.create(engine)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    return engine


def _telemetry_rows(engine: Engine) -> list[dict[str, object]]:
    with engine.begin() as connection:
        return [
            dict(row)
            for row in connection.execute(select(telemetry).order_by(telemetry.c.occurred_at))
            .mappings()
            .all()
        ]


def _chat_link_row(
    *,
    event_id: str,
    company_id: str,
    occurred_at: datetime,
    chat_session_id: str,
    source_file_id: str,
    job_id: str,
) -> dict[str, object]:
    return {
        "id": event_id,
        "company_id": company_id,
        "event_type": "chat_link_event",
        "occurred_at": occurred_at,
        "metadata": {
            "event_id": event_id,
            "event_type": "chat_link_event",
            "occurred_at": occurred_at.isoformat().replace("+00:00", "Z"),
            "company_ref": company_id,
            "module": "ocr",
            "chat_session_id": chat_session_id,
            "source_file_id": source_file_id,
            "job_id": job_id,
            "intent": "invoice_ocr",
        },
    }
