from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import zipfile
from collections.abc import Iterator
from os import environ
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from keeya_api.app import create_app
from keeya_api.infra.database import reset_engine_cache
from keeya_api.infra.export_store import resolve_export_store_root, resolve_storage_path
from migrations.schema import (
    audit_logs,
    companies,
    export_files,
    job_items,
    jobs,
    metadata,
    report_artifacts,
    sessions,
    user_company_access,
    users,
)

_FLAT_STORAGE_KEY_CACHE: dict[tuple[str, str, str, str], str] = {}
DEMO_ARTIFACT_ID = "report_all_202601_v1_demo"
DEMO_ARTIFACT_SOURCE_VERSION = "ledger_account_balances:2026-01"


def _build_flat_test_storage_key(
    *,
    company_id: str,
    artifact_id: str,
    export_id: str,
    file_name: str,
) -> str:
    """测试专用：把 storage_key 压平成单层文件名。"""

    cache_key = (company_id, artifact_id, export_id, file_name)
    cached = _FLAT_STORAGE_KEY_CACHE.get(cache_key)
    if cached is not None:
        return cached
    # 只保留导出文件名本身，方便直接在 tests/reportFiles 目录查看。
    # 如果同名已存在，则自动把 `_vN` 递增，避免覆盖旧文件。
    root_dir = resolve_export_store_root()
    resolved_name = _next_available_versioned_name(root_dir=root_dir, file_name=file_name)
    _FLAT_STORAGE_KEY_CACHE[cache_key] = resolved_name
    return resolved_name


def _next_available_versioned_name(*, root_dir: Path, file_name: str) -> str:
    """为导出文件分配“未被占用”的版本化文件名。"""

    initial_path = root_dir / file_name
    if not initial_path.exists():
        return file_name
    match = re.match(r"^(?P<prefix>.+_v)(?P<version>\d+)(?P<suffix>\.[^.]+)$", file_name)
    if match is None:
        stem = Path(file_name).stem
        suffix = Path(file_name).suffix
        index = 2
        while True:
            candidate = f"{stem}_{index}{suffix}"
            if not (root_dir / candidate).exists():
                return candidate
            index += 1
    prefix = str(match.group("prefix"))
    version = int(str(match.group("version")))
    suffix = str(match.group("suffix"))
    next_version = version + 1
    while True:
        candidate = f"{prefix}{next_version}{suffix}"
        if not (root_dir / candidate).exists():
            return candidate
        next_version += 1


def _configure_flat_storage_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """把 API/worker/export_store 三处引用统一切到平铺 storage_key 实现。"""

    from keeya_api.application import export_prepare as api_export_prepare_module
    from keeya_api.infra import export_store as export_store_module
    from keeya_worker.runtime import export_prepare as worker_export_prepare_module

    monkeypatch.setattr(export_store_module, "build_storage_key", _build_flat_test_storage_key)
    monkeypatch.setattr(
        api_export_prepare_module,
        "build_storage_key",
        _build_flat_test_storage_key,
    )
    monkeypatch.setattr(
        worker_export_prepare_module,
        "build_storage_key",
        _build_flat_test_storage_key,
    )


def _configure_export_store_dir(
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    """把导出目录固定到 `tests/reportFiles` 根目录（不再创建子目录）。"""

    root_dir = Path(__file__).resolve().parents[1] / "reportFiles"
    root_dir.mkdir(parents=True, exist_ok=True)
    # 清理历史遗留子目录，保留平铺文件，避免覆盖并支持版本递增。
    for child in root_dir.iterdir():
        if child.name == ".gitignore" or child.is_file():
            continue
        shutil.rmtree(child)
    monkeypatch.setenv("KEYYA_EXPORT_STORE_DIR", str(root_dir))
    return root_dir


def _reset_flat_storage_key_cache() -> None:
    """清理测试专用 storage key 缓存。"""

    _FLAT_STORAGE_KEY_CACHE.clear()


def _print_export_file_paths(*, database_url: str, label: str) -> None:
    """打印当前测试落盘的导出文件绝对路径，方便人工查看。"""

    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            rows = (
                connection.execute(
                    select(export_files.c.storage_key).order_by(export_files.c.generated_at.asc())
                )
                .mappings()
                .all()
            )
    finally:
        engine.dispose()
    if not rows:
        return
    for row in rows:
        storage_key = str(row["storage_key"])
        print(
            f"[测试方法: {label}]:\n"
            f"\"报表导出文件路径\": {resolve_storage_path(storage_key)}"
        )


@pytest.fixture(autouse=True)
def _configure_export_store_for_test(
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> Iterator[None]:
    """统一配置本文件测试的导出落盘目录。"""

    del request
    _reset_flat_storage_key_cache()
    _configure_export_store_dir(monkeypatch)
    _configure_flat_storage_key(monkeypatch)
    yield


@pytest.fixture(autouse=True)
def _print_export_paths_after_test(
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> Iterator[None]:
    """测试结束后自动打印导出路径（若本次确实生成了文件）。"""

    del monkeypatch
    yield
    database_url = environ.get("KEEYA_DATABASE_URL", "").strip()
    if not database_url:
        return
    _print_export_file_paths(
        database_url=database_url,
        label=request.node.name,
    )


def _auth_headers(
    *,
    role: str = "finance",
    actor_id: str = "user_finance_1",
    company_id: str = "company_demo",
    session_id: str | None = None,
) -> dict[str, str]:
    del role
    resolved_session_id = session_id
    if resolved_session_id is None:
        if company_id == "company_other":
            resolved_session_id = "web:desktop:other-finance-session"
        else:
            resolved_session_id = {
                "user_finance_1": "web:desktop:finance-session",
                "user_finance_other": "web:desktop:other-finance-session",
            }.get(actor_id, "web:desktop:finance-session")
    return {
        "X-Keeya-Session-Id": resolved_session_id,
        "X-Keeya-Request-Source": "page_action",
    }


def _extract_export_events(caplog: pytest.LogCaptureFixture) -> list[dict[str, object]]:
    events: list[dict[str, object]] = []
    for record in caplog.records:
        if record.msg != "export_prepare_telemetry %s" or not record.args:
            continue
        event = record.args[0] if isinstance(record.args, tuple) else record.args
        if isinstance(event, dict):
            events.append(event)
    return events


def _seed_export_prepare_db(tmp_path: Path) -> str:
    """初始化 export_prepare 集成测试所需的最小数据库数据。

    关键业务对象说明：
    - `report_all_202601_v1_demo`：报表定稿产物主键（artifact_id），
      含义是“2026-01 会计期间、版本 v1、类型 all 的示例产物”；
    - `report_type=all`：表示该 artifact 代表“综合报表产物”，
      不是接口参数；导出接口本次只接收 `export_format`（pdf/xlsx）；
    - `source_version`：用于导出幂等键，保证相同源版本不会重复建新导出。
    """
    database_url = f"sqlite:///{tmp_path / 'export_prepare_runtime.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(
            companies.insert(),
            [
                {"id": "company_demo", "name": "Demo Company"},
                {"id": "company_other", "name": "Other Company"},
            ],
        )
        connection.execute(
            users.insert(),
            [
                {"id": "user_finance_1", "email": "finance@example.com"},
                {"id": "user_finance_other", "email": "finance-other@example.com"},
            ],
        )
        connection.execute(
            user_company_access.insert(),
            [
                {
                    "id": "access_finance_demo",
                    "company_id": "company_demo",
                    "user_id": "user_finance_1",
                    "role": "finance",
                },
                {
                    "id": "access_finance_other",
                    "company_id": "company_other",
                    "user_id": "user_finance_other",
                    "role": "finance",
                },
            ],
        )
        connection.execute(
            sessions.insert(),
            [
                {
                    "id": "web:desktop:finance-session",
                    "company_id": "company_demo",
                    "actor_id": "user_finance_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": "web:desktop:other-finance-session",
                    "company_id": "company_other",
                    "actor_id": "user_finance_other",
                    "actor_type": "user",
                    "channel": "desktop",
                },
            ],
        )
        connection.execute(
            report_artifacts.insert(),
            [
                {
                    # 这个 id 会作为路由参数 `/api/reports/{artifact_id}/...` 传入，
                    # 同时也是 jobs/export_files 追溯链路的业务锚点。
                    "id": DEMO_ARTIFACT_ID,
                    "company_id": "company_demo",
                    "report_type": "all",
                    "period_key": "2026-01",
                    "period_from": "2026-01-01",
                    "period_to": "2026-01-31",
                    "requested_template": "auto",
                    "template_used": "abrege",
                    "report_family": "operating",
                    "strict_mode": False,
                    "source_mode": "ledger_account_balances",
                    "source_version": DEMO_ARTIFACT_SOURCE_VERSION,
                    "trace_version": 1,
                    "version_no": 1,
                    "verification_status": "PASS",
                    "snapshot_json": {
                        "reports": {
                            "pnl": {
                                "revenue_minor": 150_000,
                                "expense_minor": 45_000,
                                "net_income_minor": 105_000,
                            }
                        }
                    },
                    "warnings_json": [],
                    "errors_json": [],
                    "trace_refs_json": [],
                    "export_metadata_json": [
                        {
                            "export_id": "legacy_pdf",
                            "export_format": "pdf",
                            "file_name": "legacy.pdf",
                            "mime_type": "application/pdf",
                            "storage_key": "artifacts/reports/legacy.pdf",
                            "download_url": (
                                f"/api/reports/{DEMO_ARTIFACT_ID}/export?format=pdf"
                            ),
                        }
                    ],
                },
                {
                    "id": "report_other_company",
                    "company_id": "company_other",
                    "report_type": "all",
                    "period_key": "2026-01",
                    "period_from": "2026-01-01",
                    "period_to": "2026-01-31",
                    "requested_template": "auto",
                    "template_used": "abrege",
                    "report_family": "operating",
                    "strict_mode": False,
                    "source_mode": "ledger_account_balances",
                    "source_version": "ledger_account_balances:2026-01",
                    "trace_version": 1,
                    "version_no": 1,
                    "verification_status": "PASS",
                    "snapshot_json": {"reports": {}},
                    "warnings_json": [],
                    "errors_json": [],
                    "trace_refs_json": [],
                    "export_metadata_json": [],
                },
            ],
        )
    engine.dispose()
    return database_url


def test_prepare_pdf_creates_job_items_export_file_and_downloadable_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """测试内容/功能：`export_prepare` 的 PDF 导出主链路可闭环。

    覆盖接口/函数：
    - POST `/api/reports/{artifact_id}/export/prepare`
    - GET `/api/reports/{artifact_id}/export/files/{export_id}`
    - `process_queued_export_prepare_job`

    重点断言：
    - prepare 首次调用返回 queued，worker 处理后变为 succeeded；
    - `jobs`/`job_items` 状态推进完整，且落 `export_files` 正式记录；
    - 下载接口返回真实 PDF 字节，且 checksum/size 与数据库一致。

    边界说明：
    - 本用例验证“导出流程与可下载性”，不校验 PDF 中是否完整包含
      资产负债表、利润表、现金流三类业务内容。
    - 若要验证三表内容，需要在 `snapshot_json.reports` 中构造
      `bilan/pnl/cashflow` 并增加内容断言。
    """
    from keeya_api.application.export_prepare import build_export_prepare_dedupe_key
    from keeya_worker.runtime.export_prepare import process_queued_export_prepare_job

    # 该测试守护 export_prepare 的主闭环，而不是只检查 URL 字符串。
    # 它要求任务状态、正式 export_files 行、真实下载响应、
    # telemetry 使用同一组
    # job/export/source_version 锚点，防止导出重新退回“metadata 占位”实现。
    database_url = _seed_export_prepare_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())
    caplog.set_level(logging.INFO)

    response = client.post(
        f"/api/reports/{DEMO_ARTIFACT_ID}/export/prepare",
        headers=_auth_headers(),
        json={"export_format": "pdf"},
    )

    assert response.status_code == 200
    accepted_payload = response.json()
    assert accepted_payload["task_state"] == "queued"
    assert accepted_payload["verification_status"] == "pending"
    assert accepted_payload["export_file"] is None

    result = process_queued_export_prepare_job(str(accepted_payload["job_id"]))
    assert result is not None
    assert result["task_state"] == "succeeded"

    fast_path_response = client.post(
        f"/api/reports/{DEMO_ARTIFACT_ID}/export/prepare",
        headers=_auth_headers(),
        json={"export_format": "pdf"},
    )

    assert fast_path_response.status_code == 200
    payload = fast_path_response.json()
    assert payload["task_state"] == "succeeded"
    assert payload["verification_status"] == "PASS"
    assert payload["artifact_id"] == DEMO_ARTIFACT_ID
    export_file = payload["export_file"]
    assert export_file["export_format"] == "pdf"
    assert export_file["download_url"].endswith(f"/export/files/{export_file['export_id']}")
    assert export_file["checksum"]
    assert export_file["size_bytes"] > 0

    engine = create_engine(database_url)
    with engine.begin() as connection:
        job_row = connection.execute(select(jobs)).mappings().one()
        assert job_row["job_type"] == "export_prepare"
        assert job_row["business_ref_type"] == "report_artifact"
        assert job_row["business_ref_id"] == DEMO_ARTIFACT_ID
        assert job_row["dedupe_key"] == build_export_prepare_dedupe_key(
            company_id="company_demo",
            artifact_id=DEMO_ARTIFACT_ID,
            export_format="pdf",
            source_version=DEMO_ARTIFACT_SOURCE_VERSION,
        )
        assert job_row["task_state"] == "succeeded"
        assert job_row["verification_status"] == "PASS"

        item_rows = (
            connection.execute(
                select(job_items)
                .where(job_items.c.job_id == job_row["id"])
                .order_by(job_items.c.seq_no)
            )
            .mappings()
            .all()
        )
        assert [item["item_key"] for item in item_rows] == [
            "prepare_input",
            "render_file",
            "run_checker",
            "persist_result",
            "publish_notification",
        ]
        assert {item["task_state"] for item in item_rows} == {"succeeded"}
        assert job_row["current_job_item_id"] == item_rows[-1]["id"]

        export_row = connection.execute(select(export_files)).mappings().one()
        assert export_row["job_id"] == job_row["id"]
        assert export_row["artifact_id"] == DEMO_ARTIFACT_ID
        assert export_row["verification_status"] == "PASS"
        assert export_row["checksum"] == export_file["checksum"]
        assert export_row["size_bytes"] == export_file["size_bytes"]
    engine.dispose()

    download_response = client.get(export_file["download_url"], headers=_auth_headers())
    assert download_response.status_code == 200
    assert download_response.headers["content-type"] == "application/pdf"
    assert hashlib.sha256(download_response.content).hexdigest() == export_file["checksum"]
    assert len(download_response.content) == export_file["size_bytes"]
    assert download_response.content.startswith(b"%PDF-")

    events = _extract_export_events(caplog)
    assert [event["event_type"] for event in events] == [
        "task.state_changed",
        "verification.completed",
        "business.result_persisted",
        "task.state_changed",
    ]
    assert events[-1]["next_task_state"] == "succeeded"


def test_prepare_xlsx_creates_valid_downloadable_workbook(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """测试内容/功能：报表 XLSX 导出与下载内容有效性；
    覆盖接口：POST `/api/reports/{artifact_id}/export/prepare`、
    GET `/api/reports/{artifact_id}/export/files/{export_id}`、
    `process_queued_export_prepare_job`。
    """
    from keeya_worker.runtime.export_prepare import process_queued_export_prepare_job

    database_url = _seed_export_prepare_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    response = client.post(
        "/api/reports/report_all_202601_v1_demo/export/prepare",
        headers=_auth_headers(),
        json={"export_format": "xlsx"},
    )

    assert response.status_code == 200
    assert response.json()["task_state"] == "queued"
    assert process_queued_export_prepare_job(str(response.json()["job_id"])) is not None
    fast_path = client.post(
        "/api/reports/report_all_202601_v1_demo/export/prepare",
        headers=_auth_headers(),
        json={"export_format": "xlsx"},
    )
    assert fast_path.status_code == 200
    export_file = fast_path.json()["export_file"]
    download_response = client.get(export_file["download_url"], headers=_auth_headers())
    assert download_response.status_code == 200
    assert download_response.headers["content-type"] == (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    workbook_path = tmp_path / "downloaded.xlsx"
    workbook_path.write_bytes(download_response.content)
    with zipfile.ZipFile(workbook_path) as workbook:
        assert "[Content_Types].xml" in workbook.namelist()
        assert "xl/workbook.xml" in workbook.namelist()


def test_prepare_unsupported_format_reaches_service_validation_and_audits(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # unsupported format 必须进入业务 service 才能审计。若 router 使用
    # Literal 预校验，FastAPI 会直接返回 422，
    # 导致 audit/telemetry 丢失，本测试会失败。
    """测试内容/功能：不支持的导出格式被服务层拒绝并写审计；
    覆盖接口：POST `/api/reports/{artifact_id}/export/prepare`，
    源码函数 `prepare_report_export`。
    """
    database_url = _seed_export_prepare_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())
    caplog.set_level(logging.INFO)

    response = client.post(
        "/api/reports/report_all_202601_v1_demo/export/prepare",
        headers=_auth_headers(),
        json={"export_format": "csv"},
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "unsupported_export_format"
    engine = create_engine(database_url)
    with engine.begin() as connection:
        assert connection.execute(select(func.count()).select_from(export_files)).scalar_one() == 0
        audit_row = connection.execute(select(audit_logs)).mappings().one()
        assert audit_row["action"] == "export_prepare.failed"
        assert json.loads(str(audit_row["reason"]))["error_code"] == "unsupported_export_format"
    engine.dispose()
    events = _extract_export_events(caplog)
    assert events[-1]["error_code"] == "unsupported_export_format"
    assert "business.result_persisted" not in {event["event_type"] for event in events}


def test_prepare_is_idempotent_by_company_artifact_format_source_version(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """测试内容/功能：同 company/artifact/format/source_version 的 prepare 幂等复用；
    覆盖接口：POST `/api/reports/{artifact_id}/export/prepare`，
    源码函数 `build_export_prepare_dedupe_key` 与
    `prepare_report_export`。
    """
    from keeya_worker.runtime.export_prepare import process_queued_export_prepare_job

    database_url = _seed_export_prepare_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    first = client.post(
        "/api/reports/report_all_202601_v1_demo/export/prepare",
        headers=_auth_headers(),
        json={"export_format": "pdf"},
    )
    second = client.post(
        "/api/reports/report_all_202601_v1_demo/export/prepare",
        headers=_auth_headers(),
        json={"export_format": "pdf"},
    )

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json()["job_id"] == second.json()["job_id"]
    assert first.json()["export_file"] is None
    assert second.json()["export_file"] is None
    assert second.json()["idempotent_reused"] is True
    assert process_queued_export_prepare_job(str(first.json()["job_id"])) is not None
    third = client.post(
        "/api/reports/report_all_202601_v1_demo/export/prepare",
        headers=_auth_headers(),
        json={"export_format": "pdf"},
    )
    assert third.status_code == 200
    assert third.json()["export_file"]["export_id"]
    assert third.json()["idempotent_reused"] is True
    engine = create_engine(database_url)
    with engine.begin() as connection:
        assert connection.execute(select(func.count()).select_from(jobs)).scalar_one() == 1
        assert connection.execute(select(func.count()).select_from(export_files)).scalar_one() == 1
    engine.dispose()


def test_metadata_returns_sanitized_legacy_exports_before_prepare(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """测试内容/功能：导出元数据接口对 legacy 占位导出做脱敏返回；
    覆盖接口：GET `/api/reports/{artifact_id}/export`，
    源码函数 `get_report_export_metadata`。
    """
    database_url = _seed_export_prepare_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    response = client.get(
        "/api/reports/report_all_202601_v1_demo/export",
        headers=_auth_headers(),
    )

    assert response.status_code == 200
    export_file = response.json()["exports"][0]
    assert export_file["export_id"] == "legacy_pdf"
    assert export_file["download_url"] is None
    assert export_file["storage_key"] is None
    assert export_file["checksum"] is None
    assert export_file["size_bytes"] is None
    assert export_file["generated_at"] is None


def test_report_detail_sanitizes_legacy_placeholder_download_url(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """测试内容/功能：详情接口不把 legacy metadata URL 暴露成可下载文件 URL。

    覆盖接口：GET `/api/reports/{artifact_id}`。
    """

    database_url = _seed_export_prepare_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    response = client.get(
        f"/api/reports/{DEMO_ARTIFACT_ID}",
        headers=_auth_headers(),
    )

    assert response.status_code == 200
    export_file = response.json()["artifact"]["exports"][0]
    assert export_file["export_id"] == "legacy_pdf"
    assert export_file["download_url"] is None


def test_prepare_missing_artifact_returns_404_audits_telemetry_and_no_job(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """测试内容/功能：artifact 不存在时 prepare 返回 404 且不创建 job/export；
    覆盖接口：POST `/api/reports/{artifact_id}/export/prepare`，
    源码函数 `_load_authorized_artifact`。
    """
    database_url = _seed_export_prepare_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())
    caplog.set_level(logging.INFO)

    response = client.post(
        "/api/reports/report_missing/export/prepare",
        headers=_auth_headers(),
        json={"export_format": "pdf"},
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "report_artifact_not_found"
    engine = create_engine(database_url)
    with engine.begin() as connection:
        assert connection.execute(select(func.count()).select_from(jobs)).scalar_one() == 0
        assert connection.execute(select(func.count()).select_from(export_files)).scalar_one() == 0
        audit_row = connection.execute(select(audit_logs)).mappings().one()
        assert audit_row["object_id"] == "report_missing"
        assert json.loads(str(audit_row["reason"]))["error_code"] == "report_artifact_not_found"
    engine.dispose()
    events = _extract_export_events(caplog)
    assert events[-1]["error_code"] == "report_artifact_not_found"
    assert events[-1].get("job_id") is None


def test_prepare_cross_company_returns_403_scope_audit_and_no_export_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """测试内容/功能：跨公司访问 artifact 时 prepare 返回 403 并写越权审计；
    覆盖接口：POST `/api/reports/{artifact_id}/export/prepare`，
    源码函数 `_load_authorized_artifact`。
    """
    database_url = _seed_export_prepare_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    response = client.post(
        "/api/reports/report_other_company/export/prepare",
        headers=_auth_headers(company_id="company_demo"),
        json={"export_format": "pdf"},
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "cross_company_artifact_denied"
    engine = create_engine(database_url)
    with engine.begin() as connection:
        assert connection.execute(select(func.count()).select_from(export_files)).scalar_one() == 0
        audit_row = connection.execute(select(audit_logs)).mappings().one()
        assert audit_row["action"] == "auth.scope_mismatch_denied"
        assert json.loads(str(audit_row["reason"]))["error_code"] == "cross_company_artifact_denied"
    engine.dispose()


def test_prepare_existing_export_checksum_mismatch_returns_500_without_regeneration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """测试内容/功能：已存在导出文件 checksum 异常时，
    fast-path 拒绝复用且不重生成；
    覆盖接口：POST `/api/reports/{artifact_id}/export/prepare`，
    源码函数 `evaluate_export_checker`/`assert_export_file_integrity`。
    """
    from keeya_worker.runtime.export_prepare import process_queued_export_prepare_job

    database_url = _seed_export_prepare_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    first = client.post(
        "/api/reports/report_all_202601_v1_demo/export/prepare",
        headers=_auth_headers(),
        json={"export_format": "pdf"},
    )
    assert first.status_code == 200
    assert process_queued_export_prepare_job(str(first.json()["job_id"])) is not None
    fast_path = client.post(
        "/api/reports/report_all_202601_v1_demo/export/prepare",
        headers=_auth_headers(),
        json={"export_format": "pdf"},
    )
    export_file = fast_path.json()["export_file"]
    physical_path = resolve_storage_path(str(export_file["storage_key"]))
    physical_path.write_bytes(b"%PDF-1.4\ncorrupted\n")

    second = client.post(
        "/api/reports/report_all_202601_v1_demo/export/prepare",
        headers=_auth_headers(),
        json={"export_format": "pdf"},
    )

    assert second.status_code == 500
    assert second.json()["detail"] == "export_file_checksum_mismatch"
    engine = create_engine(database_url)
    with engine.begin() as connection:
        assert connection.execute(select(func.count()).select_from(jobs)).scalar_one() == 1
        assert connection.execute(select(func.count()).select_from(export_files)).scalar_one() == 1
        assert (
            connection.execute(select(export_files.c.checksum)).scalar_one()
            == export_file["checksum"]
        )
    engine.dispose()


def test_prepare_unique_conflict_reread_validates_existing_file_integrity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # 该测试直接覆盖“insert 触发唯一键冲突 -> reread 既有 export_files”
    # 的并发兜底分支。reread 到的 row 仍必须跑文件完整性 checker，
    # 不能只因唯一键
    # 命中就把任务标成 succeeded 并写 business.result_persisted。
    """测试内容/功能：并发唯一键冲突后，
    重读既有导出行仍必须走完整性校验；
    覆盖接口：POST `/api/reports/{artifact_id}/export/prepare`，
    源码函数 `process_queued_export_prepare_job` 与
    `_run_persist_result`。
    """
    database_url = _seed_export_prepare_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())
    caplog.set_level(logging.INFO)

    from keeya_worker.runtime import export_prepare as export_prepare_runtime

    lookup_count = 0
    conflict_row: dict[str, object] = {
        "id": "export_conflict_missing_file",
        "company_id": "company_demo",
        "job_id": "job_conflict_owner",
        "artifact_id": "report_all_202601_v1_demo",
        "job_type": "export_prepare",
        "export_format": "pdf",
        "source_version": "ledger_account_balances:2026-01",
        "file_name": "conflict.pdf",
        "mime_type": "application/pdf",
        "storage_key": (
            "reports/company_demo/report_all_202601_v1_demo/"
            "export_conflict_missing_file/conflict.pdf"
        ),
        "download_url": (
            "/api/reports/report_all_202601_v1_demo/export/files/"
            "export_conflict_missing_file"
        ),
        "checksum": "missing-file-checksum",
        "size_bytes": 10,
        "verification_status": "PASS",
        "generated_at": None,
    }

    def fake_get_export_file_by_unique_key(
        connection: Connection,
        *,
        company_id: str,
        artifact_id: str,
        export_format: str,
        source_version: str,
    ) -> dict[str, object] | None:
        nonlocal lookup_count
        lookup_count += 1
        return conflict_row

    def raise_unique_conflict(
        connection: Connection,
        *,
        payload: dict[str, object],
    ) -> None:
        raise IntegrityError("insert export_files", payload, Exception("unique conflict"))

    monkeypatch.setattr(
        export_prepare_runtime,
        "get_export_file_by_unique_key",
        fake_get_export_file_by_unique_key,
    )
    monkeypatch.setattr(export_prepare_runtime, "insert_export_file", raise_unique_conflict)

    response = client.post(
        "/api/reports/report_all_202601_v1_demo/export/prepare",
        headers=_auth_headers(),
        json={"export_format": "pdf"},
    )

    assert response.status_code == 200
    result = export_prepare_runtime.process_queued_export_prepare_job(
        str(response.json()["job_id"])
    )
    assert result is not None
    assert result["task_state"] == "failed"
    assert result["reason_code"] == "export_file_missing"
    engine = create_engine(database_url)
    with engine.begin() as connection:
        job_row = connection.execute(select(jobs)).mappings().one()
        assert job_row["task_state"] == "failed"
        assert job_row["verification_status"] == "FAIL"
        assert job_row["failure_reason"] == "export_file_missing"
        assert connection.execute(select(func.count()).select_from(export_files)).scalar_one() == 0
    engine.dispose()
    events = _extract_export_events(caplog)
    assert "business.result_persisted" not in {event["event_type"] for event in events}


def test_prepare_retry_exhausted_returns_409_without_new_job_or_export_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """测试内容/功能：失败任务达到最大重试次数后 prepare 直接返回 409；
    覆盖接口：POST `/api/reports/{artifact_id}/export/prepare`，
    源码函数 `_prepare_report_export_in_connection` 的重试门禁逻辑。
    """
    database_url = _seed_export_prepare_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    failed_job_id = "job_export_failed_exhausted"
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            jobs.insert().values(
                id=failed_job_id,
                company_id="company_demo",
                job_type="export_prepare",
                source_channel="desktop",
                initiator_id="user_finance_1",
                business_ref_type="report_artifact",
                business_ref_id="report_all_202601_v1_demo",
                task_state="failed",
                verification_status="FAIL",
                dedupe_key=(
                    "export_prepare:report_all_202601_v1_demo:pdf:"
                    "ledger_account_balances:2026-01"
                ),
                attempt_count=3,
                max_attempts=3,
                failure_reason="previous_failure",
            )
        )
    engine.dispose()
    client = TestClient(create_app())

    response = client.post(
        "/api/reports/report_all_202601_v1_demo/export/prepare",
        headers=_auth_headers(),
        json={"export_format": "pdf"},
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "export_prepare_retry_exhausted"
    engine = create_engine(database_url)
    with engine.begin() as connection:
        assert connection.execute(select(func.count()).select_from(jobs)).scalar_one() == 1
        assert connection.execute(select(func.count()).select_from(export_files)).scalar_one() == 0
    engine.dispose()


def test_download_missing_physical_file_returns_404_with_telemetry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """测试内容/功能：下载时物理文件缺失返回 404 并产生 telemetry；
    覆盖接口：GET `/api/reports/{artifact_id}/export/files/{export_id}`，
    源码函数 `download_prepared_export` 与
    `assert_export_file_integrity`。
    """
    from keeya_worker.runtime.export_prepare import process_queued_export_prepare_job

    database_url = _seed_export_prepare_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())
    caplog.set_level(logging.INFO)
    prepare_response = client.post(
        "/api/reports/report_all_202601_v1_demo/export/prepare",
        headers=_auth_headers(),
        json={"export_format": "pdf"},
    )
    assert prepare_response.status_code == 200
    assert process_queued_export_prepare_job(str(prepare_response.json()["job_id"])) is not None
    fast_path = client.post(
        "/api/reports/report_all_202601_v1_demo/export/prepare",
        headers=_auth_headers(),
        json={"export_format": "pdf"},
    )
    export_file = fast_path.json()["export_file"]
    resolve_storage_path(str(export_file["storage_key"])).unlink()

    response = client.get(export_file["download_url"], headers=_auth_headers())

    assert response.status_code == 404
    assert response.json()["detail"] == "export_file_storage_missing"
    events = _extract_export_events(caplog)
    assert events[-1]["error_code"] == "export_file_storage_missing"
    assert events[-1]["event_type"] == "task.state_changed"


def test_prepare_retries_existing_failed_job_without_export_file_under_max_attempts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """测试内容/功能：失败任务在未耗尽重试次数时，
    prepare 可复用同一 job 并重试成功；
    覆盖接口：POST `/api/reports/{artifact_id}/export/prepare`，
    源码函数 `_reset_failed_job_for_retry` 与
    `process_queued_export_prepare_job`。
    """
    from keeya_worker.runtime.export_prepare import process_queued_export_prepare_job

    database_url = _seed_export_prepare_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    failed_job_id = "job_export_failed_retryable"
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            jobs.insert().values(
                id=failed_job_id,
                company_id="company_demo",
                job_type="export_prepare",
                source_channel="desktop",
                initiator_id="user_finance_1",
                business_ref_type="report_artifact",
                business_ref_id="report_all_202601_v1_demo",
                task_state="failed",
                verification_status="FAIL",
                dedupe_key=(
                    "export_prepare:report_all_202601_v1_demo:pdf:"
                    "ledger_account_balances:2026-01"
                ),
                attempt_count=1,
                max_attempts=3,
                failure_reason="previous_failure",
            )
        )
    engine.dispose()
    client = TestClient(create_app())

    response = client.post(
        "/api/reports/report_all_202601_v1_demo/export/prepare",
        headers=_auth_headers(),
        json={"export_format": "pdf"},
    )

    assert response.status_code == 200
    assert response.json()["job_id"] == failed_job_id
    assert response.json()["task_state"] == "queued"
    assert response.json()["retry_attempted"] is True
    assert process_queued_export_prepare_job(failed_job_id) is not None
    engine = create_engine(database_url)
    with engine.begin() as connection:
        job_row = connection.execute(select(jobs)).mappings().one()
        assert job_row["attempt_count"] == 2
        assert job_row["task_state"] == "succeeded"
        assert connection.execute(select(func.count()).select_from(export_files)).scalar_one() == 1
    engine.dispose()
