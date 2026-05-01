from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection

from keeya_api.app import create_app
from keeya_api.application.verifier.sync_gate import SyncVerifierGateDecision
from keeya_api.infra.database import reset_engine_cache
from keeya_api.infra.export_store import resolve_storage_path
from keeya_domain import VerificationStatus
from tests.reportTest.test_export_prepare_runtime import (
    _configure_export_store_dir,
    _configure_flat_storage_key,
    _reset_flat_storage_key_cache,
)
from tests.reportTest.test_prepare_report_data import (
    TEST_COMPANY_ID,
    TEST_FINANCE_SESSION_ID,
    patch_auth_membership_resolution_for_public_tables,
    patch_reporting_resolution_for_public_tables,
    resolve_public_reporting_database_url,
)

# 该文件是“真实 PostgreSQL 测试”专用入口。
# 参数修改入口统一放在这里：
# 1) 若在 `test_prepare_report_data.py` 里改了种子数据的公司/会话/账期，
#    请同步修改以下常量；
# 2) 报表导出请求的“时间范围、报表类型、导出格式”也只改这里。
POSTGRESQL_TEST_SESSION_ID = TEST_FINANCE_SESSION_ID
POSTGRESQL_TEST_PERIOD_FROM = "2026-01-01"
POSTGRESQL_TEST_PERIOD_TO = "2026-01-31"
POSTGRESQL_TEST_FINALIZE_REPORT_TYPE = "pnl"
POSTGRESQL_TEST_PREVIEW_REPORT_TYPE = "all"
POSTGRESQL_TEST_EXPORT_FORMAT = "pdf"

_ALLOWED_REPORT_TYPES = {"all", "pnl", "bilan", "cash_flow"}
_ALLOWED_EXPORT_FORMATS = {"pdf", "xlsx"}


@dataclass(frozen=True, slots=True)
class _PostgresqlReportContext:
    """真实库报表测试上下文。"""

    database_url: str
    session_id: str
    company_id: str
    period_from: str
    period_to: str
    export_format: str
    finalize_report_type: str
    preview_report_type: str


def _verifier_pass_decision() -> SyncVerifierGateDecision:
    """统一固定同步 verifier 门禁为 PASS，避免依赖外部服务波动。"""

    return SyncVerifierGateDecision(
        allow_write=True,
        verification_status=VerificationStatus.PASS,
        reason_codes=("verifier_passed",),
        degraded=False,
        provider_error_code=None,
        human_review_required=False,
        evidence={
            "verdict": "PASS",
            "reason_codes": ["verifier_passed"],
            "provider_error_code": None,
            "degraded": False,
        },
    )


@pytest.fixture(scope="session")
def reporting_postgresql_context() -> _PostgresqlReportContext:
    """解析真实库上下文，并确保请求参数与 prepare 种子数据一致。"""

    try:
        # 第一步：先校验“常量参数本身”是否合法（日期格式、报表类型、导出格式）。
        _validate_request_parameters()
        database_url = resolve_public_reporting_database_url()
        engine = create_engine(database_url)
        try:
            with engine.begin() as connection:
                # 第二步：会话 -> 公司；确保本文件请求使用的会话和 prepare 种子一致。
                company_id = _resolve_company_id_by_session(
                    connection,
                    session_id=POSTGRESQL_TEST_SESSION_ID,
                )
                _assert_prepare_seed_company(company_id=company_id)
                # 第三步：校验账期内有可用报表源（ledger/journal/classification fallback）。
                _assert_period_has_reporting_source(
                    connection,
                    company_id=company_id,
                    period_from=POSTGRESQL_TEST_PERIOD_FROM,
                    period_to=POSTGRESQL_TEST_PERIOD_TO,
                )
        finally:
            engine.dispose()
    except RuntimeError as exc:
        pytest.skip(f"真实 PostgreSQL 报表测试前置条件不满足: {exc}")

    return _PostgresqlReportContext(
        database_url=database_url,
        session_id=POSTGRESQL_TEST_SESSION_ID,
        company_id=company_id,
        period_from=POSTGRESQL_TEST_PERIOD_FROM,
        period_to=POSTGRESQL_TEST_PERIOD_TO,
        export_format=POSTGRESQL_TEST_EXPORT_FORMAT,
        finalize_report_type=POSTGRESQL_TEST_FINALIZE_REPORT_TYPE,
        preview_report_type=POSTGRESQL_TEST_PREVIEW_REPORT_TYPE,
    )


@pytest.fixture(autouse=True)
def _runtime_env(
    monkeypatch: pytest.MonkeyPatch,
    reporting_postgresql_context: _PostgresqlReportContext,
) -> None:
    """统一初始化真实库运行时环境（不做造数、不做清理）。"""

    # 导出文件统一落到 tests/reportFiles，便于人工核验导出结果。
    _reset_flat_storage_key_cache()
    _configure_flat_storage_key(monkeypatch)
    _configure_export_store_dir(monkeypatch)

    # 强制 API/worker 使用同一个 PostgreSQL 连接，避免误落到本地 sqlite。
    monkeypatch.setenv("KEEYA_DATABASE_URL", reporting_postgresql_context.database_url)
    # 兼容 public 表 modern/legacy 列差异，保证报表链路可稳定读取。
    patch_auth_membership_resolution_for_public_tables(monkeypatch)
    patch_reporting_resolution_for_public_tables(monkeypatch)

    # 本测试关注“报表导出链路”，把 verifier 固定为 PASS，降低外部依赖噪音。
    monkeypatch.setattr(
        "keeya_api.application.reporting.verifier_sync_gate.evaluate_sync_verifier_gate",
        lambda **_kwargs: _verifier_pass_decision(),
    )

    reset_engine_cache()
    yield
    reset_engine_cache()


def test_generate_report(reporting_postgresql_context: _PostgresqlReportContext) -> None:
    """真实数据场景：定稿导出链路可用。"""
    from keeya_worker.runtime.export_prepare import process_queued_export_prepare_job

    client = TestClient(create_app())

    # 先把“本次请求会用到的关键参数”落到局部变量，方便后续统一改造与阅读。
    report_type = reporting_postgresql_context.finalize_report_type
    period_from = reporting_postgresql_context.period_from
    period_to = reporting_postgresql_context.period_to
    export_format = reporting_postgresql_context.export_format
    finalize = True

    # 请求体作为“单一真相源”：后续断言和导出准备统一从这个 payload 取参数，
    # 避免只改请求 json 却忘了同步更新下面的断言/调用，导致测试语义漂移。
    request_payload = {
        # 想固定只生成某一类报表，可直接写死为：`bilan` / `pnl` / `cash_flow` / `all`
        "report_type": report_type,
        # 生成阶段导出格式：不传默认 `pdf`；传 `xlsx` 则按 xlsx 生成预览/定稿导出元数据。
        "export_format": export_format,
        "period_from": period_from,
        "period_to": period_to,
        "requested_template": "auto",
        "report_family": "operating",
        "strict_mode": False,
        "finalize": finalize,
    }

    # 调用报表生成接口（定稿模式），请求参数全部从 request_payload 读取。
    generate_response = client.post(
        "/api/reports/generate",
        headers=_auth_headers(reporting_postgresql_context),
        json=request_payload,
    )
    requested_report_type = str(request_payload["report_type"])
    requested_export_format = str(request_payload["export_format"])
    requested_finalize = bool(request_payload["finalize"])

    assert generate_response.status_code == 200
    payload = generate_response.json()
    assert payload["status"] == "generated"
    artifacts = payload["artifacts"]
    assert len(artifacts) >= 1

    for artifact in artifacts:
        # 这里走定稿路径，所有返回 artifact 都应该是 finalized 状态。
        assert artifact["is_finalized"] is requested_finalize
        assert artifact["version_no"] >= 1

    artifact_id = str(
        _pick_finalize_artifact(
            artifacts=artifacts,
            expected_report_type=requested_report_type,
        )["id"]
    )

    # 定稿 artifact 才能走导出准备接口；这里验证 prepare -> worker -> ready 链路。
    prepare_response = client.post(
        f"/api/reports/{artifact_id}/export/prepare",
        headers=_auth_headers(reporting_postgresql_context),
        json={"export_format": requested_export_format},
    )
    assert prepare_response.status_code == 200
    prepare_payload = prepare_response.json()
    assert str(prepare_payload["task_state"]) in {"queued", "succeeded"}

    ready_payload = prepare_payload
    if str(prepare_payload["task_state"]) == "queued":
        job_id = str(prepare_payload["job_id"])
        worker_result = process_queued_export_prepare_job(job_id)
        assert worker_result is not None
        assert worker_result["task_state"] == "succeeded"

        ready_response = client.post(
            f"/api/reports/{artifact_id}/export/prepare",
            headers=_auth_headers(reporting_postgresql_context),
            json={"export_format": requested_export_format},
        )
        assert ready_response.status_code == 200
        ready_payload = ready_response.json()

    export_file = ready_payload["export_file"]
    assert export_file is not None
    assert export_file["export_format"] == requested_export_format
    assert export_file["checksum"]
    assert export_file["size_bytes"] > 0

    download_response = client.get(
        str(export_file["download_url"]),
        headers=_auth_headers(reporting_postgresql_context),
    )
    assert download_response.status_code == 200
    _assert_download_file(
        content_type=download_response.headers.get("content-type", ""),
        payload=download_response.content,
        export_format=reporting_postgresql_context.export_format,
    )


def test_generate_report_preview(reporting_postgresql_context: _PostgresqlReportContext) -> None:
    """真实数据场景：预览导出链路可用，且不落正式 artifact。"""

    client = TestClient(create_app())

    # 预览模式不会落正式 report_artifacts；这里重点验证“可下载 + 不可持久化”。
    generate_response = client.post(
        "/api/reports/generate",
        headers=_auth_headers(reporting_postgresql_context),
        json={
            "report_type": "pnl",
            "period_from": reporting_postgresql_context.period_from,
            "period_to": reporting_postgresql_context.period_to,
            "requested_template": "auto",
            "report_family": "operating",
            "strict_mode": False,
            "finalize": False,
            "export_format": reporting_postgresql_context.export_format,
        },
    )

    assert generate_response.status_code == 200
    payload = generate_response.json()
    assert payload["status"] == "preview_generated"
    artifacts = payload["artifacts"]
    assert len(artifacts) >= 1

    for artifact in artifacts:
        assert artifact["is_finalized"] is False
        assert artifact["version_no"] == 0
        export_file = _pick_export_file(
            exports=artifact["exports"],
            export_format=reporting_postgresql_context.export_format,
        )
        assert export_file["download_url"] is not None
        assert export_file["storage_key"] is not None
        assert export_file["checksum"]
        assert export_file["size_bytes"] > 0
        assert resolve_storage_path(str(export_file["storage_key"])).exists()

        download_response = client.get(
            str(export_file["download_url"]),
            headers=_auth_headers(reporting_postgresql_context),
        )
        assert download_response.status_code == 200
        _assert_download_file(
            content_type=download_response.headers.get("content-type", ""),
            payload=download_response.content,
            export_format=reporting_postgresql_context.export_format,
        )

        detail_response = client.get(
            f"/api/reports/{artifact['id']}",
            headers=_auth_headers(reporting_postgresql_context),
        )
        assert detail_response.status_code == 404

    # 预览 artifact 不是正式产物，调用导出准备接口应返回 not found。
    preview_prepare_response = client.post(
        f"/api/reports/{artifacts[0]['id']}/export/prepare",
        headers=_auth_headers(reporting_postgresql_context),
        json={"export_format": reporting_postgresql_context.export_format},
    )
    assert preview_prepare_response.status_code == 404
    assert preview_prepare_response.json()["detail"] == "report_artifact_not_found"


def _auth_headers(context: _PostgresqlReportContext) -> dict[str, str]:
    return {
        "X-Keeya-Session-Id": context.session_id,
        "X-Keeya-Request-Source": "page_action",
    }


def _pick_finalize_artifact(
    *,
    artifacts: list[dict[str, object]],
    expected_report_type: str,
) -> dict[str, object]:
    # `all` 会返回多份产物，优先拿 pnl，避免后续导出目标不稳定。
    if expected_report_type == "all":
        for artifact in artifacts:
            if artifact["report_type"] == "pnl":
                return artifact
        return artifacts[0]

    for artifact in artifacts:
        if artifact["report_type"] == expected_report_type:
            return artifact
    return artifacts[0]


def _pick_export_file(
    *,
    exports: list[dict[str, object]],
    export_format: str,
) -> dict[str, object]:
    for export_file in exports:
        if export_file["export_format"] == export_format:
            return export_file
    raise AssertionError(f"missing export format: {export_format}")


def _assert_download_file(
    *,
    content_type: str,
    payload: bytes,
    export_format: str,
) -> None:
    # PDF 文件头是 `%PDF-`，XLSX（本质 ZIP 包）文件头是 `PK`。
    if export_format == "pdf":
        assert content_type.startswith("application/pdf")
        assert payload.startswith(b"%PDF-")
        return

    assert content_type.startswith(
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert payload.startswith(b"PK")


def _validate_request_parameters() -> None:
    # 参数修改后若导出失败，优先看这里的校验报错，能最快定位配置问题。
    try:
        period_from = date.fromisoformat(POSTGRESQL_TEST_PERIOD_FROM)
        period_to = date.fromisoformat(POSTGRESQL_TEST_PERIOD_TO)
    except ValueError as exc:
        raise RuntimeError(
            "POSTGRESQL_TEST_PERIOD_FROM/POSTGRESQL_TEST_PERIOD_TO 必须是 YYYY-MM-DD"
        ) from exc
    if period_from > period_to:
        raise RuntimeError("POSTGRESQL_TEST_PERIOD_FROM 不能大于 POSTGRESQL_TEST_PERIOD_TO")

    if POSTGRESQL_TEST_EXPORT_FORMAT not in _ALLOWED_EXPORT_FORMATS:
        raise RuntimeError(
            "POSTGRESQL_TEST_EXPORT_FORMAT 仅支持 "
            f"{sorted(_ALLOWED_EXPORT_FORMATS)}，当前值: {POSTGRESQL_TEST_EXPORT_FORMAT}"
        )
    if POSTGRESQL_TEST_FINALIZE_REPORT_TYPE not in _ALLOWED_REPORT_TYPES:
        raise RuntimeError(
            "POSTGRESQL_TEST_FINALIZE_REPORT_TYPE 仅支持 "
            f"{sorted(_ALLOWED_REPORT_TYPES)}，当前值: {POSTGRESQL_TEST_FINALIZE_REPORT_TYPE}"
        )
    if POSTGRESQL_TEST_PREVIEW_REPORT_TYPE not in _ALLOWED_REPORT_TYPES:
        raise RuntimeError(
            "POSTGRESQL_TEST_PREVIEW_REPORT_TYPE 仅支持 "
            f"{sorted(_ALLOWED_REPORT_TYPES)}，当前值: {POSTGRESQL_TEST_PREVIEW_REPORT_TYPE}"
        )


def _resolve_company_id_by_session(connection: Connection, *, session_id: str) -> str:
    # 真实库测试必须以有效 session 作为鉴权入口，这里先反查 company_id。
    row = connection.execute(
        text(
            """
            SELECT id, company_id, channel
            FROM sessions
            WHERE
                id = :session_id
                AND revoked_at IS NULL
                AND (expires_at IS NULL OR expires_at > CURRENT_TIMESTAMP)
            LIMIT 1
            """
        ),
        {"session_id": session_id},
    ).mappings().one_or_none()
    if row is None:
        raise RuntimeError(
            "未找到指定会话，请先执行："
            "pytest tests/reportTest/test_prepare_report_data.py::test_prepare_report_data"
        )
    if str(row.get("channel", "")) == "share":
        raise RuntimeError("POSTGRESQL_TEST_SESSION_ID 不能使用 share 会话")
    return str(row["company_id"])


def _assert_prepare_seed_company(*, company_id: str) -> None:
    # 保护“数据源一致性”：会话所属公司必须是 prepare 种子公司。
    if company_id != TEST_COMPANY_ID:
        raise RuntimeError(
            "POSTGRESQL_TEST_SESSION_ID 对应 company_id 与 prepare 种子数据不一致："
            f"期望 {TEST_COMPANY_ID}，实际 {company_id}"
        )


def _assert_period_has_reporting_source(
    connection: Connection,
    *,
    company_id: str,
    period_from: str,
    period_to: str,
) -> None:
    # 这里按报表源优先级做前置检查，确保“请求参数和已插入种子数据”一致：
    # 1) ledger_account_balances 命中 period_key；
    # 2) journal_entries 存在 <= period_to 的 posted 分录；
    # 3) classifications + transactions 存在 <= period_to 的 fallback 数据。
    period_from_date = date.fromisoformat(period_from)
    period_key = f"{period_from_date.year:04d}-{period_from_date.month:02d}"

    ledger_count = int(
        connection.execute(
            text(
                """
                SELECT COUNT(*) AS row_count
                FROM ledger_account_balances
                WHERE company_id = :company_id AND period_key = :period_key
                """
            ),
            {"company_id": company_id, "period_key": period_key},
        ).scalar_one()
        or 0
    )
    if ledger_count > 0:
        return

    posted_journal_count = int(
        connection.execute(
            text(
                """
                SELECT COUNT(*) AS row_count
                FROM journal_entries
                WHERE
                    company_id = :company_id
                    AND status = 'posted'
                    AND entry_date <= :period_to
                """
            ),
            {"company_id": company_id, "period_to": period_to},
        ).scalar_one()
        or 0
    )
    if posted_journal_count > 0:
        return

    fallback_count = int(
        connection.execute(
            text(
                """
                SELECT COUNT(*) AS row_count
                FROM classifications c
                JOIN transactions t ON t.id = c.transaction_id
                WHERE c.company_id = :company_id AND t.booked_at <= :period_to
                """
            ),
            {"company_id": company_id, "period_to": period_to},
        ).scalar_one()
        or 0
    )
    if fallback_count > 0:
        return

    raise RuntimeError(
        "当前账期在种子公司没有可用报表源数据；"
        "请确认 POSTGRESQL_TEST_PERIOD_FROM/POSTGRESQL_TEST_PERIOD_TO 与 "
        "test_prepare_report_data.py 的插入账期一致"
    )
