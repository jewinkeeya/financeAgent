from __future__ import annotations

import base64
import hashlib
import os
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import create_engine, select

from keeya_api.app import create_app
from keeya_api.application.verifier.sync_gate import SyncVerifierGateDecision
from keeya_api.infra.bank_statement_task_store import (
    count_bank_statement_candidate_records,
    load_bank_statement_source_snapshot,
)
from keeya_api.infra.database import get_engine, reset_engine_cache
from keeya_domain import VerificationStatus
from migrations.schema import (
    bank_accounts,
    companies,
    job_check_results,
    job_items,
    jobs,
    metadata,
    notifications,
    sessions,
    source_files,
    transactions,
    user_company_access,
    users,
)

FIXTURE_ROOT = Path(__file__).resolve().parents[1] / "skills" / "fixtures"


@pytest.fixture(autouse=True)
def _bank_statement_verifier_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    # API 层既有用例验证银行流水解析/幂等主流程；verifier 阻断分支由
    # runtime 与 confirmation 套件单独覆盖，因此这里默认注入 PASS gate。
    monkeypatch.setattr(
        "keeya_api.infra.bank_statement_task.processing.evaluate_sync_verifier_gate",
        lambda **_kwargs: _verifier_pass_decision(),
    )


def _verifier_pass_decision() -> SyncVerifierGateDecision:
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


def _read_fixture(name: str) -> str:
    direct_path = FIXTURE_ROOT / name
    if direct_path.exists():
        return direct_path.read_text(encoding="utf-8")
    return (FIXTURE_ROOT / "bank_statement" / name).read_text(encoding="utf-8")


def _bootstrap_bank_statement_db(tmp_path: Path) -> str:
    database_url = f"sqlite:///{tmp_path / 'bank_statement_api.db'}"
    store_root = tmp_path / "source_file_store"
    os.environ.pop("AUTH_ENABLED", None)
    os.environ["KEEYA_SOURCE_FILE_STORE_DIR"] = str(store_root)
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
                {"id": "user_finance_2", "email": "finance-other@example.com"},
                {"id": "user_owner_1", "email": "owner@example.com"},
                {"id": "user_employee_1", "email": "employee@example.com"},
            ],
        )
        connection.execute(
            user_company_access.insert(),
            [
                {
                    "id": "access_finance_1",
                    "company_id": "company_demo",
                    "user_id": "user_finance_1",
                    "role": "finance",
                },
                {
                    "id": "access_finance_2",
                    "company_id": "company_other",
                    "user_id": "user_finance_2",
                    "role": "finance",
                },
                {
                    "id": "access_owner_1",
                    "company_id": "company_demo",
                    "user_id": "user_owner_1",
                    "role": "owner",
                },
                {
                    "id": "access_employee_1",
                    "company_id": "company_demo",
                    "user_id": "user_employee_1",
                    "role": "employee",
                },
            ],
        )
        connection.execute(
            sessions.insert(),
            [
                {
                    "id": "local:desktop:user_finance_1",
                    "company_id": "company_demo",
                    "actor_id": "user_finance_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": "local:team_bot:user_finance_1",
                    "company_id": "company_demo",
                    "actor_id": "user_finance_1",
                    "actor_type": "user",
                    "channel": "team_bot",
                },
                {
                    "id": "local:desktop:user_finance_2",
                    "company_id": "company_other",
                    "actor_id": "user_finance_2",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": "local:desktop:user_owner_1",
                    "company_id": "company_demo",
                    "actor_id": "user_owner_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": "local:desktop:user_employee_1",
                    "company_id": "company_demo",
                    "actor_id": "user_employee_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
            ],
        )
        connection.execute(
            bank_accounts.insert(),
            [
                {
                    "id": "bank_demo_1",
                    "company_id": "company_demo",
                    "display_name": "BNP Main Account",
                },
                {
                    "id": "bank_demo_2",
                    "company_id": "company_demo",
                    "display_name": "Qonto Secondary Account",
                },
                {
                    "id": "bank_other_1",
                    "company_id": "company_other",
                    "display_name": "Other Company Account",
                },
            ],
        )
        connection.execute(
            source_files.insert(),
            [
                {
                    "id": "file_csv_pass_1",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_csv_pass_1.csv",
                    "mime_type": "text/csv",
                    "file_size": 1024,
                    "checksum": "checksum-file-csv-pass-1",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
                {
                    "id": "file_csv_warn_1",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_csv_warn_1.csv",
                    "mime_type": "text/csv",
                    "file_size": 1024,
                    "checksum": "checksum-file-csv-warn-1",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
                {
                    "id": "file_csv_warn_2",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_csv_warn_2.csv",
                    "mime_type": "text/csv",
                    "file_size": 1024,
                    "checksum": "checksum-file-csv-warn-2",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
                {
                    "id": "file_ofx_1",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_ofx_1.ofx",
                    "mime_type": "application/ofx",
                    "file_size": 1024,
                    "checksum": "checksum-file-ofx-1",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
                {
                    "id": "file_pdf_scan_1",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_pdf_scan_1.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": "checksum-file-pdf-scan-1",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
                {
                    "id": "file_pdf_electronic_1",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_pdf_electronic_1.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": "checksum-file-pdf-electronic-1",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
                {
                    "id": "file_unsupported_1",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_unsupported_1.xlsx",
                    "mime_type": "application/vnd.ms-excel",
                    "file_size": 1024,
                    "checksum": "checksum-file-unsupported-1",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
                {
                    "id": "file_txt_csv_wrapper_1",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_txt_csv_wrapper_1.txt",
                    "mime_type": "text/csv",
                    "file_size": 1024,
                    "checksum": "checksum-file-txt-csv-wrapper-1",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
                {
                    "id": "file_image_1",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_image_1.png",
                    "mime_type": "image/png",
                    "file_size": 16,
                    "checksum": "checksum-file-image-1",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
            ],
        )
    engine.dispose()
    _write_bank_statement_source_file(
        store_root=store_root,
        storage_key="uploads/file_csv_pass_1.csv",
        content=_read_fixture("bank_statement_pass.csv").encode(),
    )
    _write_bank_statement_source_file(
        store_root=store_root,
        storage_key="uploads/file_csv_warn_1.csv",
        content=_read_fixture("bank_statement_warn.csv").encode(),
    )
    _write_bank_statement_source_file(
        store_root=store_root,
        storage_key="uploads/file_csv_warn_2.csv",
        # 当前仓库里存在按 SourceFile checksum 去重的并行改动；
        # 这个用例要覆盖“不同文件导入出同一组候选交易”的 duplicate precheck，
        # 因此第二个文件需要字节级不同、解析结果相同，避免被 checksum dedupe
        # 提前收口成 terminal reparse conflict。
        content=f"{_read_fixture('bank_statement_warn.csv')}\n".encode(),
    )
    _write_bank_statement_source_file(
        store_root=store_root,
        storage_key="uploads/file_ofx_1.ofx",
        content=_read_fixture("sample_qonto.ofx").encode(),
    )
    _write_bank_statement_source_file(
        store_root=store_root,
        storage_key="uploads/file_pdf_scan_1.pdf",
        content=b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\n%%EOF\n",
    )
    _write_bank_statement_source_file(
        store_root=store_root,
        storage_key="uploads/file_pdf_electronic_1.pdf",
        content=(FIXTURE_ROOT / "bank_statement/generated_fr_statement/fr_bank_statement_demo.pdf")
        .read_bytes(),
    )
    _write_bank_statement_source_file(
        store_root=store_root,
        storage_key="uploads/file_unsupported_1.xlsx",
        content=b"not a supported bank statement source",
    )
    _write_bank_statement_source_file(
        store_root=store_root,
        storage_key="uploads/file_txt_csv_wrapper_1.txt",
        content=_read_fixture("bank_statement_pass.csv").encode(),
    )
    _write_bank_statement_source_file(
        store_root=store_root,
        storage_key="uploads/file_image_1.png",
        content=b"\x89PNG\r\n\x1a\nnot-bank",
    )
    _sync_bank_statement_source_file_metadata(
        database_url=database_url,
        store_root=store_root,
    )
    return database_url


def _write_bank_statement_source_file(
    *,
    store_root: Path,
    storage_key: str,
    content: bytes,
) -> None:
    target = store_root / storage_key
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)


def _sync_bank_statement_source_file_metadata(
    *,
    database_url: str,
    store_root: Path,
) -> None:
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            for row in connection.execute(select(source_files)).mappings().all():
                content = (store_root / str(row["storage_key"])).read_bytes()
                connection.execute(
                    source_files.update()
                    .where(source_files.c.id == row["id"])
                    .values(
                        file_size=len(content),
                        checksum=hashlib.sha256(content).hexdigest(),
                    )
                )
    finally:
        engine.dispose()


def _auth_headers(
    *,
    actor_id: str,
    role: str,
    channel: str,
    company_id: str = "company_demo",
) -> dict[str, str]:
    headers = {
        "X-Keeya-Local-Actor-Id": actor_id,
        "X-Keeya-Local-User-Id": actor_id,
        "X-Keeya-Local-Role": role,
        "X-Keeya-Local-Channel": channel,
        "X-Keeya-Local-Company-Id": company_id,
    }
    headers["X-Keeya-Session-Id"] = f"local:{channel}:{actor_id}"
    return headers


def _auth_headers_with_session(
    *,
    actor_id: str = "user_finance_1",
    role: str = "finance",
    channel: str = "desktop",
    company_id: str = "company_demo",
) -> dict[str, str]:
    # 中文注释：新接入的 source_file-only PDF 用例要走真实 session 鉴权路径。
    # 这里不改变旧测试的本地 header helper，只给新增用例补充当前 fixture 已落库的 session。
    headers = _auth_headers(actor_id=actor_id, role=role, channel=channel, company_id=company_id)
    headers["X-Keeya-Session-Id"] = "local:desktop:user_finance_1"
    return headers


def _parse_payload(
    *,
    source_file_id: str,
    file_text: str,
    file_name: str,
    mime_type: str,
    bank_account_id: str | None = "bank_demo_1",
    actor_id: str = "user_finance_1",
    role: str = "finance",
    channel: str = "desktop",
    company_id: str = "company_demo",
) -> dict[str, object]:
    payload: dict[str, object] = {
        "source_file_id": source_file_id,
        "source_channel": "desktop",
        "actor_id": actor_id,
        "role": role,
        "channel": channel,
        "file_text": file_text,
        "file_name": file_name,
        "mime_type": mime_type,
        "locale": "fr-FR",
        "company_id": company_id,
    }
    if bank_account_id is not None:
        payload["bank_account_id"] = bank_account_id
    return payload


def _parse_source_file_only_payload(
    *,
    source_file_id: str,
    bank_account_id: str | None = "bank_demo_1",
    actor_id: str = "user_finance_1",
    role: str = "finance",
    channel: str = "desktop",
    company_id: str = "company_demo",
) -> dict[str, object]:
    # 这个 payload 模拟桌面端新接入方式，只提交 SourceFile 引用。
    # 它故意不携带 `file_text/file_name/mime_type`，用来守护后端才是流水解析
    # 快照来源，避免前端把页面缓存或伪造文本写成审计事实。
    payload: dict[str, object] = {
        "source_file_id": source_file_id,
        "source_channel": "desktop",
        "actor_id": actor_id,
        "role": role,
        "channel": channel,
        "locale": "fr-FR",
        "company_id": company_id,
    }
    if bank_account_id is not None:
        payload["bank_account_id"] = bank_account_id
    return payload


def _submit_and_process_bank_statement(
    *,
    client: TestClient,
    payload: dict[str, object],
    headers: dict[str, str],
) -> tuple[Response, Response]:
    submit_response = client.post("/bank-statements/parse", json=payload, headers=headers)
    assert submit_response.status_code == 202

    from keeya_worker.runtime import bank_statement as bank_statement_runtime

    assert bank_statement_runtime.process_queued_bank_statement_job(
        submit_response.json()["job_id"]
    ) is True

    summary_response = client.get(
        f"/bank-statements/tasks/{submit_response.json()['job_id']}",
        headers=headers,
    )
    assert summary_response.status_code == 200
    # 这里保留真实 HTTP Response 类型，目的是让后续断言持续守护
    # parse/summary 两个 API 在同一 `job_id` 上的状态演进与错误码契约，
    # 而不是因为辅助函数返回 `object` 让类型检查失去对接口行为的约束。
    return submit_response, summary_response


def _seed_cross_file_duplicate_transactions() -> None:
    engine = get_engine()
    now = datetime.now(UTC)
    # 这里显式预置“另一份 source_file 已经落库过完全相同的交易集合”，
    # 用来守护 merge-plan 里的 cross-file exact match duplicate precheck。
    # 如果未来有人把判定边界改成模糊匹配或忽略 `bank_account_id/source_file_id`，
    # 这组测试会直接把误报/漏报暴露出来。
    duplicate_rows = [
        {
            "id": "txn_dup_stmt_1",
            "company_id": "company_demo",
            "bank_account_id": "bank_demo_1",
            "source_file_id": "file_existing_duplicate_1",
            "booked_at": datetime(2026, 1, 2, tzinfo=UTC),
            "amount_minor": -1250,
            "currency": "EUR",
            "counterparty_name": None,
            "description": "Cotisation bancaire",
            "bank_reference": None,
            "reconciliation_status": "pending",
            "original_currency": None,
            "original_amount_minor": None,
            "created_at": now,
            "updated_at": now,
        },
        {
            "id": "txn_dup_stmt_2",
            "company_id": "company_demo",
            "bank_account_id": "bank_demo_1",
            "source_file_id": "file_existing_duplicate_1",
            "booked_at": datetime(2026, 1, 3, tzinfo=UTC),
            "amount_minor": 200000,
            "currency": "EUR",
            "counterparty_name": None,
            "description": "Virement client",
            "bank_reference": None,
            "reconciliation_status": "pending",
            "original_currency": None,
            "original_amount_minor": None,
            "created_at": now,
            "updated_at": now,
        },
        {
            "id": "txn_dup_stmt_3",
            "company_id": "company_demo",
            "bank_account_id": "bank_demo_1",
            "source_file_id": "file_existing_duplicate_1",
            "booked_at": datetime(2026, 1, 4, tzinfo=UTC),
            "amount_minor": -4590,
            "currency": "EUR",
            "counterparty_name": None,
            "description": "Paiement carte restaurant",
            "bank_reference": None,
            "reconciliation_status": "pending",
            "original_currency": None,
            "original_amount_minor": None,
            "created_at": now,
            "updated_at": now,
        },
    ]
    with engine.begin() as connection:
        connection.execute(transactions.insert(), duplicate_rows)


def _bank_statement_side_effect_counts() -> dict[str, int]:
    # 中文注释：重复 parse 复用已成功任务时，submit 层不能再次写主任务、
    # 子任务、正式交易、PRD09 source-intake 或通知；该快照在二次提交前后比较。
    engine = get_engine()
    with engine.begin() as connection:
        return {
            "jobs": len(connection.execute(select(jobs.c.id)).all()),
            "job_items": len(connection.execute(select(job_items.c.id)).all()),
            "transactions": len(connection.execute(select(transactions.c.id)).all()),
            "source_intake_jobs": len(
                connection.execute(
                    select(jobs.c.id).where(
                        jobs.c.job_type.in_(["classification", "reconciliation"])
                    )
                ).all()
            ),
            "notifications": len(connection.execute(select(notifications.c.id)).all()),
        }


def test_parse_bank_statement_api_accepts_csv_and_reads_summary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_api_accepts_csv_and_reads_summary
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())

    with patch("keeya_api.application.bank_statement.dispatch_tool_call") as dispatch_mock:
        response = client.post(
            "/bank-statements/parse",
            json=_parse_payload(
                source_file_id="file_csv_pass_1",
                file_text=_read_fixture("bank_statement_pass.csv"),
                file_name="bank_statement.csv",
                mime_type="text/csv",
            ),
            headers=_auth_headers(
                actor_id="user_finance_1",
                role="finance",
                channel="desktop",
            ),
        )

    dispatch_mock.assert_not_called()
    assert response.status_code == 202
    payload = response.json()
    assert payload["job_type"] == "bank_statement_parse"
    assert payload["task_state"] == "queued"
    assert payload["verification_status"] == "pending"
    assert payload["message_version"] == 1
    assert (
        count_bank_statement_candidate_records(
            company_id="company_demo",
            source_file_id="file_csv_pass_1",
        )
        == 0
    )

    summary = client.get(
        f"/bank-statements/tasks/{payload['job_id']}",
        headers=_auth_headers_with_session(),
    )
    assert summary.status_code == 200
    summary_payload = summary.json()
    assert summary_payload["job_id"] == payload["job_id"]
    assert summary_payload["verification_status"] == "pending"
    assert summary_payload["task_state"] == "queued"


def test_parse_bank_statement_api_derives_snapshot_from_source_file_without_client_text(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_api_derives_snapshot_from_source_file_without_client_text
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())

    response = client.post(
        "/bank-statements/parse",
        json=_parse_source_file_only_payload(source_file_id="file_csv_pass_1"),
        headers=_auth_headers_with_session(),
    )

    assert response.status_code == 202
    payload = response.json()
    assert payload["job_type"] == "bank_statement_parse"
    assert payload["task_state"] == "queued"
    assert payload["verification_status"] == "pending"
    snapshot = load_bank_statement_source_snapshot(
        company_id="company_demo",
        source_file_id="file_csv_pass_1",
    )
    assert snapshot is not None
    # 这个断言锁定真实 SourceFile 是解析快照来源，而不是
    # 调用方提交的任意 `file_text`。CSV 内容来自测试存储对象，后续 worker
    # 才能在同一 source_file_id 幂等边界内恢复执行。
    assert snapshot["file_text"] == _read_fixture("bank_statement_pass.csv")
    assert snapshot["mime_type"] == "text/csv"
    assert str(snapshot["file_name"]).endswith(".csv")


def test_parse_bank_statement_api_ignores_forged_legacy_file_text(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_api_ignores_forged_legacy_file_text
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())
    forged_payload = {
        **_parse_source_file_only_payload(source_file_id="file_csv_pass_1"),
        "file_text": "Date,Description,Amount\n2099-01-01,Forged transfer,999999.00\n",
        "file_name": "forged.csv",
        "mime_type": "text/csv",
    }

    response = client.post(
        "/bank-statements/parse",
        json=forged_payload,
        headers=_auth_headers_with_session(),
    )

    assert response.status_code == 202
    snapshot = load_bank_statement_source_snapshot(
        company_id="company_demo",
        source_file_id="file_csv_pass_1",
    )
    assert snapshot is not None
    assert "Forged transfer" not in str(snapshot["file_text"])
    assert snapshot["file_text"] == _read_fixture("bank_statement_pass.csv")


def test_parse_bank_statement_api_extracts_real_text_from_persisted_electronic_pdf(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_api_extracts_real_text_from_persisted_electronic_pdf
    确认 `/bank-statements/parse` 从已持久化 SourceFile 原始 PDF 提取 text-layer 文本。
    若失败通常说明 API 仍把 `%PDF` sentinel 写入任务快照，或错误信任客户端伪造文本。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())

    response = client.post(
        "/bank-statements/parse",
        json={
            **_parse_source_file_only_payload(source_file_id="file_pdf_electronic_1"),
            # 中文注释：该伪造字段用于守护后端必须读取 source_file 原始 PDF，
            # 不能把客户端缓存、聊天文本或历史兼容字段当成解析真相。
            "file_text": "%PDF\nclient sentinel must be ignored",
            "file_name": "forged.pdf",
            "mime_type": "application/pdf",
        },
        headers=_auth_headers_with_session(),
    )

    assert response.status_code == 202
    snapshot = load_bank_statement_source_snapshot(
        company_id="company_demo",
        source_file_id="file_pdf_electronic_1",
    )
    assert snapshot is not None
    extracted_text = str(snapshot["file_text"])
    assert not extracted_text.startswith("%PDF")
    assert "client sentinel" not in extracted_text
    assert "Banque Demo France" in extracted_text
    assert "2026-03-03 VIREMENT CLIENT ACME SAS 2450.00 14450.00" in extracted_text


def test_parse_bank_statement_api_persists_scanned_pdf_bytes_for_ocr_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_api_persists_scanned_pdf_bytes_for_ocr_fallback
    确认 `/bank-statements/parse` 对扫描银行 PDF 不只持久化 text-layer 失败标记，
    还会保存原始 PDF bytes 的 base64 快照，供 worker 主链调用银行流水 OCR provider 兜底。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())

    response = client.post(
        "/bank-statements/parse",
        json=_parse_source_file_only_payload(source_file_id="file_pdf_scan_1"),
        headers=_auth_headers_with_session(),
    )

    assert response.status_code == 202
    snapshot = load_bank_statement_source_snapshot(
        company_id="company_demo",
        source_file_id="file_pdf_scan_1",
    )
    assert snapshot is not None
    expected_bytes = (
        Path(os.environ["KEEYA_SOURCE_FILE_STORE_DIR"]) / "uploads/file_pdf_scan_1.pdf"
    ).read_bytes()
    assert str(snapshot["file_text"]).startswith("SCANNED_PDF_DETECTED")
    assert base64.b64decode(str(snapshot["file_bytes_base64"])) == expected_bytes


def test_parse_bank_statement_api_pdf_import_failure_fails_closed_without_pdf_sentinel(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_api_pdf_import_failure_fails_closed_without_pdf_sentinel
    确认 pdfplumber/pypdf 不可用时 PDF 任务仍 fail-closed，且不再落 `%PDF\n` sentinel。
    若失败通常说明 optional-import 失败路径会污染 parser 输入或绕过扫描 PDF 兜底边界。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    from keeya_api.routers import bank_statement as bank_statement_router

    monkeypatch.setattr(
        bank_statement_router,
        "extract_bank_statement_pdf_text",
        lambda *_args, **_kwargs: None,
        raising=False,
    )
    reset_engine_cache()
    client = TestClient(create_app())

    _submit_response, summary_response = _submit_and_process_bank_statement(
        client=client,
        payload=_parse_source_file_only_payload(source_file_id="file_pdf_electronic_1"),
        headers=_auth_headers_with_session(),
    )

    payload = summary_response.json()
    snapshot = load_bank_statement_source_snapshot(
        company_id="company_demo",
        source_file_id="file_pdf_electronic_1",
    )
    assert snapshot is not None
    assert not str(snapshot["file_text"]).startswith("%PDF")
    assert payload["verification_status"] == "FAIL"
    assert payload["required_action_type"] == "mark_invalid"


def test_parse_bank_statement_api_rejects_image_source_file_without_server_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_api_rejects_image_source_file_without_server_error
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())

    response = client.post(
        "/bank-statements/parse",
        json=_parse_source_file_only_payload(source_file_id="file_image_1"),
        headers=_auth_headers(actor_id="user_finance_1", role="finance", channel="desktop"),
    )

    assert response.status_code == 422
    assert response.json()["detail"]["reason_code"] == "UNSUPPORTED_FORMAT"


def test_parse_bank_statement_api_rejects_txt_even_when_mime_claims_csv(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_api_rejects_txt_even_when_mime_claims_csv
    确认 `/bank-statements/parse` 不接受 `.txt` 包装，即使上传元数据声称是 `text/csv`。
    若失败通常说明 API snapshot 派生仍先信 MIME，导致非 PRD 格式绕过格式白名单。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())

    response = client.post(
        "/bank-statements/parse",
        json=_parse_source_file_only_payload(source_file_id="file_txt_csv_wrapper_1"),
        headers=_auth_headers_with_session(),
    )

    assert response.status_code == 422
    assert response.json()["detail"]["reason_code"] == "UNSUPPORTED_FORMAT"


def test_parse_bank_statement_api_auto_persists_plain_warn_without_human_action(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_api_auto_persists_plain_warn_without_human_action
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())

    submit_response, summary_response = _submit_and_process_bank_statement(
        client=client,
        payload=_parse_payload(
            source_file_id="file_csv_warn_1",
            file_text=_read_fixture("bank_statement_warn.csv"),
            file_name="bank_statement_warn.csv",
            mime_type="text/csv",
        ),
        headers=_auth_headers(actor_id="user_finance_1", role="finance", channel="desktop"),
    )

    assert submit_response.json()["task_state"] == "queued"
    payload = summary_response.json()
    # 普通 WARN 已不再走旧的 `confirm_fields` 人工补确认，
    # 而是自动落正式结果后保留 WARN，提醒财务复核。
    assert payload["task_state"] == "succeeded"
    assert payload["verification_status"] == "WARN"
    assert payload["required_action_type"] is None
    assert payload["action_token"] is None
    assert payload["action_expires_at"] is None
    assert payload["object_version"] is not None


def test_parse_bank_statement_api_accepts_ofx(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_api_accepts_ofx
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())

    _submit_response, summary_response = _submit_and_process_bank_statement(
        client=client,
        payload=_parse_payload(
            source_file_id="file_ofx_1",
            file_text=_read_fixture("sample_qonto.ofx"),
            file_name="sample_qonto.ofx",
            mime_type="application/ofx",
        ),
        headers=_auth_headers(actor_id="user_finance_1", role="finance", channel="desktop"),
    )

    assert summary_response.json()["verification_status"] == "PASS"


def test_parse_bank_statement_api_routes_scanned_pdf_to_mark_invalid_action(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_api_routes_scanned_pdf_to_mark_invalid_action
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())

    _submit_response, summary_response = _submit_and_process_bank_statement(
        client=client,
        payload=_parse_payload(
            source_file_id="file_pdf_scan_1",
            file_text=_read_fixture("bank_statement_scanned_pdf.txt"),
            file_name="statement.pdf",
            mime_type="application/pdf",
        ),
        headers=_auth_headers(actor_id="user_finance_1", role="finance", channel="desktop"),
    )

    payload = summary_response.json()
    assert payload["task_state"] == "requires_user_action"
    assert payload["verification_status"] == "FAIL"
    assert payload["required_action_type"] == "mark_invalid"
    assert payload["action_token"] is not None
    assert payload["action_expires_at"] is not None
    with get_engine().begin() as connection:
        check_result = connection.execute(
            select(job_check_results.c.reason_code, job_check_results.c.details_json).where(
                job_check_results.c.job_id == _submit_response.json()["job_id"]
            )
        ).mappings().one()
    assert check_result["reason_code"] == "SCANNED_PDF_UNRECOGNIZED"
    assert check_result["details_json"]["reason_codes"] == ["SCANNED_PDF_UNRECOGNIZED"]


def test_parse_bank_statement_api_returns_failed_for_unsupported_format(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_api_returns_failed_for_unsupported_format
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())

    response = client.post(
        "/bank-statements/parse",
        json=_parse_payload(
            source_file_id="file_unsupported_1",
            file_text="This is not a bank statement export.",
            file_name="statement.xlsx",
            mime_type="application/vnd.ms-excel",
        ),
        headers=_auth_headers(actor_id="user_finance_1", role="finance", channel="desktop"),
    )

    # 不支持的银行流水 SourceFile 在任务创建前拒绝，避免 worker
    # 为不可解析文件制造“已受理但业务失败”的假象；扫描 PDF 仍由独立用例覆盖。
    assert response.status_code == 422
    assert response.json()["detail"]["reason_code"] == "UNSUPPORTED_FORMAT"


def test_parse_bank_statement_api_returns_resolve_duplicate_for_cross_file_exact_match(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_api_returns_resolve_duplicate_for_cross_file_exact_match
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())

    _seed_cross_file_duplicate_transactions()
    headers = _auth_headers(actor_id="user_finance_1", role="finance", channel="desktop")
    _submit_response, summary_response = _submit_and_process_bank_statement(
        client=client,
        payload=_parse_payload(
            source_file_id="file_csv_pass_1",
            file_text=_read_fixture("bank_statement_pass.csv"),
            file_name="bank_statement.csv",
            mime_type="text/csv",
        ),
        headers=headers,
    )

    payload = summary_response.json()
    assert payload["task_state"] == "requires_user_action"
    assert payload["verification_status"] == "WARN"
    assert payload["required_action_type"] == "resolve_duplicate"
    assert payload["action_token"] is not None
    assert payload["action_expires_at"] is not None
    with get_engine().begin() as connection:
        current_file_rows = connection.execute(
            select(transactions.c.id).where(transactions.c.source_file_id == "file_csv_pass_1")
        ).all()
    assert current_file_rows == []


def test_parse_bank_statement_api_reuses_open_duplicate_job_on_repeat_submit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_api_reuses_open_duplicate_job_on_repeat_submit
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())
    _seed_cross_file_duplicate_transactions()

    headers = _auth_headers(actor_id="user_finance_1", role="finance", channel="desktop")
    payload = _parse_payload(
        source_file_id="file_csv_pass_1",
        file_text=_read_fixture("bank_statement_pass.csv"),
        file_name="bank_statement.csv",
        mime_type="text/csv",
    )
    first, first_summary = _submit_and_process_bank_statement(
        client=client,
        payload=payload,
        headers=headers,
    )
    second = client.post("/bank-statements/parse", json=payload, headers=headers)

    assert first.status_code == 202
    assert second.status_code == 202
    assert first.json()["task_state"] == "queued"
    assert first_summary.json()["task_state"] == "requires_user_action"
    assert first_summary.json()["required_action_type"] == "resolve_duplicate"
    assert second.json()["job_id"] == first.json()["job_id"]
    assert second.json()["task_state"] == "requires_user_action"
    assert second.json()["required_action_type"] == "resolve_duplicate"
    assert count_bank_statement_candidate_records(
        company_id="company_demo",
        source_file_id="file_csv_pass_1",
    ) == 1


def test_parse_bank_statement_api_detects_duplicate_against_partial_warn_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_api_detects_duplicate_against_partial_warn_history
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())
    headers = _auth_headers(actor_id="user_finance_1", role="finance", channel="desktop")
    warn_file_text = _read_fixture("bank_statement_warn.csv")

    _submit_and_process_bank_statement(
        client=client,
        payload=_parse_payload(
            source_file_id="file_csv_warn_1",
            file_text=warn_file_text,
            file_name="bank_statement_warn.csv",
            mime_type="text/csv",
        ),
        headers=headers,
    )
    _submit_response, replay_summary = _submit_and_process_bank_statement(
        client=client,
        payload=_parse_payload(
            source_file_id="file_csv_warn_2",
            file_text=warn_file_text,
            file_name="bank_statement_warn_reimport.csv",
            mime_type="text/csv",
        ),
        headers=headers,
    )

    payload = replay_summary.json()
    # 首轮 WARN 允许只落库“可持久化子集”，但第二次导入同一份候选集时，
    # duplicate precheck 仍必须基于完整候选快照命中 resolve_duplicate，不能只看
    # 历史 transactions 子集后把同样的流水再次写入。
    assert payload["task_state"] == "requires_user_action"
    assert payload["verification_status"] == "WARN"
    assert payload["required_action_type"] == "resolve_duplicate"


def test_parse_bank_statement_api_reuses_repeat_parse_after_terminal_success(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_api_reuses_repeat_parse_after_terminal_success
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())
    headers = _auth_headers(actor_id="user_finance_1", role="finance", channel="desktop")
    payload = _parse_payload(
        source_file_id="file_csv_pass_1",
        file_text=_read_fixture("bank_statement_pass.csv"),
        file_name="bank_statement.csv",
        mime_type="text/csv",
    )

    first, first_summary = _submit_and_process_bank_statement(
        client=client,
        payload=payload,
        headers=headers,
    )
    before_repeat_counts = _bank_statement_side_effect_counts()
    second = client.post("/bank-statements/parse", json=payload, headers=headers)
    after_repeat_counts = _bank_statement_side_effect_counts()

    assert first.status_code == 202
    assert first.json()["task_state"] == "queued"
    assert first_summary.json()["task_state"] == "succeeded"
    assert second.status_code == 202
    second_payload = second.json()
    assert second_payload["job_id"] == first.json()["job_id"]
    assert second_payload["job_type"] == "bank_statement_parse"
    assert second_payload["task_state"] == "succeeded"
    assert second_payload["verification_status"] == first_summary.json()["verification_status"]
    assert second_payload["business_ref_id"] == "file_csv_pass_1"
    assert after_repeat_counts == before_repeat_counts


def test_parse_bank_statement_api_rejects_same_file_with_different_bank_account(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_api_rejects_same_file_with_different_bank_account
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())
    headers = _auth_headers(actor_id="user_finance_1", role="finance", channel="desktop")

    first = client.post(
        "/bank-statements/parse",
        json=_parse_payload(
            source_file_id="file_csv_warn_1",
            file_text=_read_fixture("bank_statement_warn.csv"),
            file_name="bank_statement_warn.csv",
            mime_type="text/csv",
            bank_account_id="bank_demo_1",
        ),
        headers=headers,
    )
    second = client.post(
        "/bank-statements/parse",
        json=_parse_payload(
            source_file_id="file_csv_warn_1",
            file_text=_read_fixture("bank_statement_warn.csv"),
            file_name="bank_statement_warn.csv",
            mime_type="text/csv",
            bank_account_id="bank_demo_2",
        ),
        headers=headers,
    )

    assert first.status_code == 202
    assert second.status_code == 409
    assert second.json()["detail"]["reason_code"] == "bank_account_conflict"
    assert second.json()["detail"]["job_id"] == first.json()["job_id"]
    assert second.json()["detail"]["bound_bank_account_id"] == "bank_demo_1"


def test_parse_bank_statement_api_rejects_invalid_role_or_channel_combinations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_api_rejects_invalid_role_or_channel_combinations
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())
    payload = _parse_payload(
        source_file_id="file_csv_pass_1",
        file_text=_read_fixture("bank_statement_pass.csv"),
        file_name="bank_statement.csv",
        mime_type="text/csv",
    )

    owner_response = client.post(
        "/bank-statements/parse",
        json={**payload, "actor_id": "user_owner_1", "role": "owner"},
        headers=_auth_headers(actor_id="user_owner_1", role="owner", channel="desktop"),
    )
    finance_bot_response = client.post(
        "/bank-statements/parse",
        json={**payload, "channel": "team_bot", "source_channel": "team_bot"},
        headers=_auth_headers(actor_id="user_finance_1", role="finance", channel="team_bot"),
    )
    employee_response = client.post(
        "/bank-statements/parse",
        json={**payload, "actor_id": "user_employee_1", "role": "employee"},
        headers=_auth_headers(actor_id="user_employee_1", role="employee", channel="desktop"),
    )

    # 中文注释：端入口只影响展示与动作承接；owner/finance 均可触发银行流水，
    # employee 仍必须被拒绝，不能凭直接 API 跳过 source_file dispatch 权限。
    assert owner_response.status_code == 202
    assert finance_bot_response.status_code == 202
    assert employee_response.status_code == 403
    assert employee_response.json()["detail"] == "required action is not allowed"


def test_parse_bank_statement_api_returns_404_for_missing_source_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_api_returns_404_for_missing_source_file
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())

    response = client.post(
        "/bank-statements/parse",
        json=_parse_payload(
            source_file_id="missing_file",
            file_text=_read_fixture("bank_statement_pass.csv"),
            file_name="bank_statement.csv",
            mime_type="text/csv",
        ),
        headers=_auth_headers(actor_id="user_finance_1", role="finance", channel="desktop"),
    )

    assert response.status_code == 404


@pytest.mark.parametrize("bank_account_id", ["bank_missing", "bank_other_1"])
def test_parse_bank_statement_api_returns_404_for_invalid_or_foreign_bank_account(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bank_account_id: str,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_api_returns_404_for_invalid_or_foreign_bank_account
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())

    response = client.post(
        "/bank-statements/parse",
        json=_parse_payload(
            source_file_id="file_csv_pass_1",
            file_text=_read_fixture("bank_statement_pass.csv"),
            file_name="bank_statement.csv",
            mime_type="text/csv",
            bank_account_id=bank_account_id,
        ),
        headers=_auth_headers(actor_id="user_finance_1", role="finance", channel="desktop"),
    )

    assert response.status_code == 404


def test_parse_bank_statement_api_returns_403_for_request_auth_mismatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_api_returns_403_for_request_auth_mismatch
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())

    response = client.post(
        "/bank-statements/parse",
        json=_parse_payload(
            source_file_id="file_csv_pass_1",
            file_text=_read_fixture("bank_statement_pass.csv"),
            file_name="bank_statement.csv",
            mime_type="text/csv",
            actor_id="user_owner_1",
        ),
        headers=_auth_headers(actor_id="user_finance_1", role="finance", channel="desktop"),
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "request actor_id does not match auth context"


def test_get_bank_statement_summary_rejects_cross_company_access(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_get_bank_statement_summary_rejects_cross_company_access
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())

    create_response = client.post(
        "/bank-statements/parse",
        json=_parse_payload(
            source_file_id="file_csv_warn_1",
            file_text=_read_fixture("bank_statement_warn.csv"),
            file_name="bank_statement_warn.csv",
            mime_type="text/csv",
        ),
        headers=_auth_headers(actor_id="user_finance_1", role="finance", channel="desktop"),
    )
    assert create_response.status_code == 202

    response = client.get(
        f"/bank-statements/tasks/{create_response.json()['job_id']}",
        headers=_auth_headers(
            actor_id="user_finance_2",
            role="finance",
            channel="desktop",
            company_id="company_other",
        ),
    )

    assert response.status_code == 404
