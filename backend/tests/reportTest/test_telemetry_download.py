from __future__ import annotations

import logging
from pathlib import Path

import pytest
from fastapi import Response
from sqlalchemy import JSON, Column, DateTime, MetaData, String, Table, create_engine, select

from keeya_api.application.export_prepare import ExportDownloadResult
from keeya_api.auth.policy import parse_session_identifier
from keeya_api.infra.database import reset_engine_cache
from keeya_api.routers import export_prepare as export_router
from keeya_contracts.auth import AuthContext
from keeya_domain import (
    ActorType,
    AppRole,
    Channel,
    DataScope,
    LlmViewScope,
    MaskingPolicy,
    RequestSource,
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


def test_download_success_records_download_event_metadata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """下载埋点守护的是“实际成功返回文件”而非 prepare 点击。

    测试用路由级 fake download service 固定返回字节，避免把 worker 渲染、文件系统
    或 export_prepare 幂等行为混入本任务；断言只关注既有 telemetry 表的 JSON metadata。
    """

    database_url = _seed_telemetry_db(tmp_path, monkeypatch, create_telemetry=True)
    monkeypatch.setattr(export_router, "download_prepared_export", _fake_download_service)

    response = export_router.download_reporting_export_file(
        artifact_id="report_all_202601_v1_demo",
        export_id="export_pdf_1",
        auth_context=_auth_context(),
    )

    assert isinstance(response, Response)
    assert response.status_code == 200
    assert response.body == b"%PDF-1.4\nfixture\n"
    rows = _telemetry_rows(database_url)
    assert len(rows) == 1
    row = rows[0]
    event_metadata = row["metadata"]
    assert row["company_id"] == "company_demo"
    assert row["event_type"] == "download_event"
    assert event_metadata["event_type"] == "download_event"
    assert event_metadata["artifact_id"] == "report_all_202601_v1_demo"
    assert event_metadata["file_size"] == len(response.body)
    assert event_metadata["mime_type"] == "application/pdf"
    assert isinstance(event_metadata["latency_ms"], int)
    assert event_metadata["latency_ms"] >= 0
    assert event_metadata["module"] == "reporting"
    assert event_metadata["role"] == "finance"
    assert event_metadata["channel"] == "desktop"


def test_download_telemetry_source_failure_does_not_block_response(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """telemetry 表缺失代表观测链路降级，不能改变下载主路径。

    本任务明确不新增 migration；因此无外部 telemetry 表时只能 warning 后跳过，
    不能让用户的文件下载因为监控不可用而失败。
    """

    _seed_telemetry_db(tmp_path, monkeypatch, create_telemetry=False)
    monkeypatch.setattr(export_router, "download_prepared_export", _fake_download_service)
    caplog.set_level(logging.WARNING)

    response = export_router.download_reporting_export_file(
        artifact_id="report_all_202601_v1_demo",
        export_id="export_pdf_1",
        auth_context=_auth_context(),
    )

    assert response.status_code == 200
    assert response.body.startswith(b"%PDF-")
    assert "failed to record download telemetry" in caplog.text


def _seed_telemetry_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    create_telemetry: bool,
) -> str:
    database_url = f"sqlite:///{tmp_path / 'download_telemetry.db'}"
    engine = create_engine(database_url)
    if create_telemetry:
        telemetry.create(engine)
    engine.dispose()
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    return database_url


def _fake_download_service(**_: object) -> ExportDownloadResult:
    return ExportDownloadResult(
        content=b"%PDF-1.4\nfixture\n",
        file_name="fixture.pdf",
        mime_type="application/pdf",
    )


def _auth_context() -> AuthContext:
    channel = Channel.DESKTOP
    return AuthContext(
        user_id="user_finance",
        actor_id="user_finance",
        actor_type=ActorType.USER,
        company_id="company_demo",
        role=AppRole.FINANCE,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=["report.export"],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.PARTIAL_MASK,
        channel=channel,
        session_id=parse_session_identifier("test:download:telemetry", channel),
        request_source=RequestSource.PAGE_ACTION,
        share_scope=None,
    )


def _telemetry_rows(database_url: str) -> list[dict[str, object]]:
    engine = create_engine(database_url)
    with engine.begin() as connection:
        rows = [
            dict(row)
            for row in connection.execute(select(telemetry).order_by(telemetry.c.occurred_at))
            .mappings()
            .all()
        ]
    engine.dispose()
    return rows
