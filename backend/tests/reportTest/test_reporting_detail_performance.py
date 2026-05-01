from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

from keeya_api.app import create_app
from keeya_api.infra.database import get_engine, reset_engine_cache
from migrations.schema import report_artifacts, report_snapshots, report_versions
from tests.reportTest.test_reporting_api import _auth_headers, _seed_reporting_runtime_db


@pytest.fixture(autouse=True)
def _runtime_env() -> None:
    """隔离每个用例的 engine 缓存，避免复用到别的测试数据库。"""

    reset_engine_cache()
    yield
    reset_engine_cache()


def test_report_detail_uses_single_active_artifact_query(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """详情首屏读取必须把 artifact 与归档状态过滤合并成一条 SQL。

    这个测试守护的是用户可见性能：外部 PostgreSQL 每多一次查询就多一次网络往返，
    数据量再小也会变慢。因此 `/api/reports/{artifact_id}` 不能先查 artifact，
    再单独查 `report_versions.status`。
    """

    artifact_id = "report_pnl_202601_v1_perf"
    database_url = _seed_reporting_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    _insert_report_artifact(artifact_id=artifact_id)

    client = TestClient(create_app())
    runtime_engine = get_engine()
    statements: list[str] = []

    def record_statement(
        _conn: object,
        _cursor: object,
        statement: str,
        _parameters: object,
        _context: object,
        _executemany: bool,
    ) -> None:
        statements.append(" ".join(statement.split()))

    event.listen(runtime_engine, "before_cursor_execute", record_statement)
    try:
        response = client.get(f"/api/reports/{artifact_id}", headers=_auth_headers())
    finally:
        event.remove(runtime_engine, "before_cursor_execute", record_statement)

    assert response.status_code == 200
    report_detail_selects = [
        statement
        for statement in statements
        if "FROM report_artifacts" in statement and "report_versions" in statement
    ]
    assert len(report_detail_selects) == 1
    assert "EXISTS" in report_detail_selects[0].upper()
    assert not any("SELECT report_versions.status" in statement for statement in statements)


def _insert_report_artifact(*, artifact_id: str) -> None:
    """写入最小正式报表 artifact，供详情接口性能测试读取。"""

    now = datetime.now(UTC)
    snapshot_id = f"snapshot_{artifact_id}"
    with get_engine().begin() as connection:
        connection.execute(
            report_artifacts.insert().values(
                id=artifact_id,
                company_id="company_demo",
                report_type="pnl",
                period_key="2026-01",
                period_from="2026-01-01",
                period_to="2026-01-31",
                requested_template="auto",
                template_used="abrege",
                report_family="operating",
                strict_mode=False,
                source_mode="ledger_account_balances",
                source_version="classification:perf",
                trace_version=1,
                version_no=1,
                verification_status="PASS",
                snapshot_json={
                    "reports": {
                        "pnl": {
                            "net_income_minor": 123_00,
                            "currency": "EUR",
                        }
                    }
                },
                warnings_json=[],
                errors_json=[],
                disclaimer_text="test snapshot",
                trace_refs_json=[],
                export_metadata_json=[],
                generated_at=now,
            )
        )
        connection.execute(
            report_snapshots.insert().values(
                snapshot_id=snapshot_id,
                company_id="company_demo",
                period_start="2026-01-01",
                period_end="2026-01-31",
                report_family="operating",
                input_digest="sha256:perf",
                tx_count=1,
                created_at=now,
            )
        )
        connection.execute(
            report_versions.insert().values(
                id=f"version_{artifact_id}",
                artifact_id=artifact_id,
                version_no=1,
                snapshot_id=snapshot_id,
                rule_version="rules:perf",
                engine_version="engine:perf",
                status="finalized",
                created_at=now,
                created_by="user_finance_1",
            )
        )
