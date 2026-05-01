from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, update
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.app import create_app
from keeya_api.application.task_action_token_validator import safe_action_token_id
from keeya_api.application.verifier.sync_gate import SyncVerifierGateDecision
from keeya_api.infra.bank_statement_task.tables import bank_statement_parse_records
from keeya_api.infra.database import get_engine, reset_engine_cache
from keeya_domain import VerificationStatus
from keeya_skills.result import SkillResult
from migrations.schema import (
    audit_logs,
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
    work_items,
)

FIXTURE_ROOT = Path(__file__).resolve().parents[1] / "skills" / "fixtures"


@pytest.fixture(autouse=True)
def _bank_statement_verifier_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "keeya_api.infra.bank_statement_task.actions.evaluate_sync_verifier_gate",
        lambda **_kwargs: _verifier_pass_decision(),
    )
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


def _verifier_block_decision() -> SyncVerifierGateDecision:
    return SyncVerifierGateDecision(
        allow_write=False,
        verification_status=VerificationStatus.WARN,
        reason_codes=("verifier_provider_timeout",),
        degraded=True,
        provider_error_code="verifier_provider_timeout",
        human_review_required=True,
        evidence={
            "verdict": "WARN",
            "reason_codes": ["verifier_provider_timeout"],
            "provider_error_code": "verifier_provider_timeout",
            "degraded": True,
        },
    )


def _bank_statement_session_id(*, actor_id: str, channel: str, company_id: str) -> str:
    normalized_actor = actor_id.replace(":", "_")
    return f"test:{channel}:{company_id}:{normalized_actor}"


def _bootstrap_bank_statement_db(tmp_path: Path) -> str:
    database_url = f"sqlite:///{tmp_path / 'bank_statement_confirmation.db'}"
    store_root = tmp_path / "source_file_store"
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
                {"id": "user_finance_2", "email": "finance-2@example.com"},
                {"id": "user_owner_1", "email": "owner@example.com"},
                {"id": "user_employee_1", "email": "employee@example.com"},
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
                    "user_id": "user_finance_1",
                    "role": "finance",
                },
                {
                    "id": "access_owner_demo",
                    "company_id": "company_demo",
                    "user_id": "user_owner_1",
                    "role": "owner",
                },
                {
                    "id": "access_employee_demo",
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
                    "id": _bank_statement_session_id(
                        actor_id="user_finance_1",
                        channel="desktop",
                        company_id="company_demo",
                    ),
                    "company_id": "company_demo",
                    "actor_id": "user_finance_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": _bank_statement_session_id(
                        actor_id="user_finance_1",
                        channel="desktop",
                        company_id="company_other",
                    ),
                    "company_id": "company_other",
                    "actor_id": "user_finance_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": _bank_statement_session_id(
                        actor_id="user_finance_1",
                        channel="team_bot",
                        company_id="company_demo",
                    ),
                    "company_id": "company_demo",
                    "actor_id": "user_finance_1",
                    "actor_type": "user",
                    "channel": "team_bot",
                },
            ],
        )
        connection.execute(
            bank_accounts.insert().values(
                id="bank_demo_1",
                company_id="company_demo",
                display_name="BNP Main Account",
            )
        )
        connection.execute(
            bank_accounts.insert().values(
                id="bank_other_1",
                company_id="company_other",
                display_name="Other Main Account",
            )
        )
        connection.execute(
            source_files.insert(),
            [
                {
                    "id": "file_duplicate_canonical_1",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_duplicate_canonical_1.csv",
                    "mime_type": "text/csv",
                    "file_size": 1024,
                    "checksum": "checksum-file-duplicate-canonical-1",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
                {
                    "id": "file_duplicate_alias_1",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_duplicate_alias_1.csv",
                    "mime_type": "text/csv",
                    "file_size": 1024,
                    "checksum": "checksum-file-duplicate-alias-1",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
                {
                    "id": "file_invalid_1",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_invalid_1.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": "checksum-file-invalid-1",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
                {
                    "id": "file_pass_auto_1",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_pass_auto_1.csv",
                    "mime_type": "text/csv",
                    "file_size": 1024,
                    "checksum": "checksum-file-pass-auto-1",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
                {
                    "id": "file_duplicate_company_other_1",
                    "company_id": "company_other",
                    "storage_key": "uploads/file_duplicate_company_other_1.csv",
                    "mime_type": "text/csv",
                    "file_size": 1024,
                    "checksum": "checksum-file-duplicate-company-other-1",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
            ],
        )
        _write_bank_statement_source_file(
            store_root=store_root,
            storage_key="uploads/file_duplicate_canonical_1.csv",
            content=_read_fixture("bank_statement_pass.csv").encode(),
        )
        _write_bank_statement_source_file(
            store_root=store_root,
            storage_key="uploads/file_duplicate_alias_1.csv",
            content=_read_fixture("bank_statement_pass.csv").encode(),
        )
        _write_bank_statement_source_file(
            store_root=store_root,
            storage_key="uploads/file_invalid_1.pdf",
            content=b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\n%%EOF\n",
        )
        _write_bank_statement_source_file(
            store_root=store_root,
            storage_key="uploads/file_pass_auto_1.csv",
            content=_read_fixture("bank_statement_pass.csv").encode(),
        )
        _write_bank_statement_source_file(
            store_root=store_root,
            storage_key="uploads/file_duplicate_company_other_1.csv",
            content=_read_fixture("bank_statement_pass.csv").encode(),
        )
        _sync_source_file_metadata(connection=connection, store_root=store_root)
    engine.dispose()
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


def _sync_source_file_metadata(*, connection: Connection, store_root: Path) -> None:
    # 路由层已经改为重新读取 source_file 存储对象，而不是信任测试请求体里的
    # file_text。这里同步测试库里的 size/checksum，保证用例仍覆盖真实下载校验路径。
    for row in connection.execute(select(source_files)).mappings().all():
        content = (store_root / str(row["storage_key"])).read_bytes()
        connection.execute(
            update(source_files)
            .where(source_files.c.id == row["id"])
            .values(
                file_size=len(content),
                checksum=hashlib.sha256(content).hexdigest(),
            )
        )


def _auth_headers(
    *,
    actor_id: str = "user_finance_1",
    role: str = "finance",
    channel: str = "desktop",
    company_id: str = "company_demo",
) -> dict[str, str]:
    return {
        "X-Keeya-Session-Id": _bank_statement_session_id(
            actor_id=actor_id,
            channel=channel,
            company_id=company_id,
        ),
        "X-Keeya-Local-Actor-Id": actor_id,
        "X-Keeya-Local-User-Id": actor_id,
        "X-Keeya-Local-Role": role,
        "X-Keeya-Local-Channel": channel,
        "X-Keeya-Local-Company-Id": company_id,
    }


def _read_fixture(name: str) -> str:
    direct_path = FIXTURE_ROOT / name
    if direct_path.exists():
        return direct_path.read_text(encoding="utf-8")
    return (FIXTURE_ROOT / "bank_statement" / name).read_text(encoding="utf-8")


def _parse_payload(source_file_id: str) -> dict[str, object]:
    return {
        "source_file_id": source_file_id,
        "bank_account_id": "bank_demo_1",
        "source_channel": "desktop",
        "actor_id": "user_finance_1",
        "role": "finance",
        "channel": "desktop",
        "file_text": _read_fixture("bank_statement_pass.csv"),
        "file_name": "bank_statement.csv",
        "mime_type": "text/csv",
        "locale": "fr-FR",
        "company_id": "company_demo",
    }


def _duplicate_skill_result(source_file_id: str) -> SkillResult:
    normalized_rows = [
        {
            "transaction_date": "2026-03-10",
            "description": "Orange invoice FAC-2026-001",
            "amount": -120.50,
            "currency": "EUR",
            "counterparty": "Orange Business",
            "reference": "FAC-2026-001",
            "original_currency_amount": "EUR -120.50",
        },
        {
            "transaction_date": "2026-03-11",
            "description": "Orange invoice FAC-2026-03-002",
            "amount": -88.00,
            "currency": "EUR",
            "counterparty": "Orange Business",
            "reference": "FAC-2026-03-002",
            "original_currency_amount": "EUR -88.00",
        },
    ]
    return SkillResult(
        skill="ingestion",
        action="parse_bank_statement",
        status="succeeded",
        payload={
            "message": "parsed 2 transaction rows",
            "source_file": {
                "source_file_id": source_file_id,
                "resolver": "context.metadata.source_file",
                "detected_format": "csv",
                "file_name": "bank_statement.csv",
                "mime_type": "text/csv",
            },
            "raw_rows": normalized_rows,
            "normalized_rows": normalized_rows,
            "checker": {
                "verification_status": "PASS",
                "reason_codes": [],
                "required_action_type": None,
                "failure_type": None,
                "checker_message": "parsed 2 transaction rows",
            },
        },
    )


def _invalid_skill_result(source_file_id: str) -> SkillResult:
    return SkillResult(
        skill="ingestion",
        action="parse_bank_statement",
        status="succeeded",
        payload={
            "message": "statement is invalid and must be discarded",
            "source_file": {
                "source_file_id": source_file_id,
                "resolver": "context.metadata.source_file",
                "detected_format": "pdf",
                "file_name": "statement.pdf",
                "mime_type": "application/pdf",
            },
            "raw_rows": [],
            "normalized_rows": [],
            "checker": {
                "verification_status": "FAIL",
                "reason_codes": ["SCANNED_PDF_UNRECOGNIZED"],
                "required_action_type": "mark_invalid",
                "failure_type": "file_quality",
                "checker_message": "statement is invalid and must be discarded",
            },
        },
    )


def _seed_existing_duplicate_transactions() -> None:
    engine = get_engine()
    now = datetime.now(UTC)
    with engine.begin() as connection:
        connection.execute(
            transactions.insert(),
            [
                {
                    "id": "txn_existing_duplicate_1",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo_1",
                    "source_file_id": "file_existing_duplicate_1",
                    "booked_at": datetime(2026, 3, 10, tzinfo=UTC),
                    "amount_minor": -12050,
                    "currency": "EUR",
                    "counterparty_name": "Orange Business",
                    "description": "Orange invoice FAC-2026-001",
                    "bank_reference": "FAC-2026-001",
                    "reconciliation_status": "pending",
                    "original_currency": "EUR",
                    "original_amount_minor": -12050,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": "txn_existing_duplicate_2",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo_1",
                    "source_file_id": "file_existing_duplicate_1",
                    "booked_at": datetime(2026, 3, 11, tzinfo=UTC),
                    "amount_minor": -8800,
                    "currency": "EUR",
                    "counterparty_name": "Orange Business",
                    "description": "Orange invoice FAC-2026-03-002",
                    "bank_reference": "FAC-2026-03-002",
                    "reconciliation_status": "pending",
                    "original_currency": "EUR",
                    "original_amount_minor": -8800,
                    "created_at": now,
                    "updated_at": now,
                },
            ],
        )


def _submit_and_process(
    *,
    client: TestClient,
    source_file_id: str,
    skill_result: SkillResult,
    seed_duplicate_transactions: bool = False,
) -> dict[str, object]:
    if seed_duplicate_transactions:
        _seed_existing_duplicate_transactions()

    with patch("keeya_api.application.bank_statement.dispatch_tool_call") as api_dispatch_mock:
        parse_response = client.post(
            "/bank-statements/parse",
            json=_parse_payload(source_file_id),
            headers=_auth_headers(),
        )

    api_dispatch_mock.assert_not_called()
    assert parse_response.status_code == 202

    from keeya_worker.runtime import bank_statement as bank_statement_runtime

    with patch.object(bank_statement_runtime, "dispatch_tool_call", return_value=skill_result):
        # 这里显式走真实 worker，是为了守住“store 必须覆盖 worker 旧默认推断”
        # 这条高风险边界；如果改成直接伪造 requires_user_action，测试就抓不到
        # `WARN -> confirm_fields` 回退是否真的被 authoritative action 计算收口。
        assert (
            bank_statement_runtime.process_queued_bank_statement_job(
                parse_response.json()["job_id"]
            )
            is True
        )

    summary_response = client.get(
        f"/bank-statements/tasks/{parse_response.json()['job_id']}",
        headers=_auth_headers(),
    )
    assert summary_response.status_code == 200
    return dict(summary_response.json())


def _resolve_duplicate_payload(
    summary: dict[str, object],
    *,
    resolution_outcome: str,
    note: str = "finance reviewed duplicate warning",
) -> dict[str, object]:
    return {
        "job_id": summary["job_id"],
        "source_file_id": summary["business_ref_id"],
        "job_version": summary["job_version"],
        "message_version": summary["message_version"],
        "object_version": summary["object_version"],
        "action_token": summary["action_token"],
        "action_expires_at": summary["action_expires_at"],
        "actor_id": "user_finance_1",
        "role": "finance",
        "channel": "desktop",
        "company_id": "company_demo",
        "resolution_payload": {
            "resolution_outcome": resolution_outcome,
            "selected_duplicate_source_file_id": "file_existing_duplicate_1",
            "note": note,
        },
    }


def _legacy_alias_payload(summary: dict[str, object], *, decision: str) -> dict[str, object]:
    return {
        "job_id": summary["job_id"],
        "source_file_id": summary["business_ref_id"],
        "job_version": summary["job_version"],
        "message_version": summary["message_version"],
        "object_version": summary["object_version"],
        "action_token": summary["action_token"],
        "action_expires_at": summary["action_expires_at"],
        "actor_id": "user_finance_1",
        "role": "finance",
        "channel": "desktop",
        "company_id": "company_demo",
        "decision": decision,
        "resolution_payload": {"note": f"legacy alias {decision}"},
    }


def _mark_invalid_payload(summary: dict[str, object]) -> dict[str, object]:
    return {
        "job_id": summary["job_id"],
        "source_file_id": summary["business_ref_id"],
        "job_version": summary["job_version"],
        "message_version": summary["message_version"],
        "object_version": summary["object_version"],
        "action_token": summary["action_token"],
        "action_expires_at": summary["action_expires_at"],
        "actor_id": "user_finance_1",
        "role": "finance",
        "channel": "desktop",
        "company_id": "company_demo",
        "resolution_payload": {
            "invalid_reason_code": "scanned_pdf_detected",
            "note": "finance confirmed invalid input",
        },
    }


def _transaction_ids_for_source_file(source_file_id: str) -> list[str]:
    engine = get_engine()
    with engine.begin() as connection:
        rows = connection.execute(
            select(transactions.c.id).where(transactions.c.source_file_id == source_file_id)
        ).all()
    return [str(row[0]) for row in rows]


def _downstream_jobs_for_source_file(source_file_id: str) -> list[dict[str, object]]:
    engine = get_engine()
    with engine.begin() as connection:
        rows = (
            connection.execute(
                select(jobs)
                .where(jobs.c.business_ref_id == source_file_id)
                .where(jobs.c.job_type.in_(["classification", "reconciliation"]))
                .order_by(jobs.c.job_type)
            )
            .mappings()
            .all()
        )
    return [dict(row) for row in rows]


def test_parse_bank_statement_reuses_checksum_canonical_job(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_reuses_checksum_canonical_job
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())

    first_response = client.post(
        "/bank-statements/parse",
        json=_parse_payload("file_duplicate_canonical_1"),
        headers=_auth_headers(),
    )
    second_response = client.post(
        "/bank-statements/parse",
        json=_parse_payload("file_duplicate_alias_1"),
        headers=_auth_headers(),
    )

    assert first_response.status_code == 202
    assert second_response.status_code == 202
    assert second_response.json()["job_id"] == first_response.json()["job_id"]
    with get_engine().begin() as connection:
        job_rows = connection.execute(
            select(jobs).where(jobs.c.job_type == "bank_statement_parse")
        ).mappings().all()
        checksum = connection.execute(
            select(source_files.c.checksum).where(
                source_files.c.id == "file_duplicate_canonical_1"
            )
        ).scalar_one()
    assert len(job_rows) == 1
    assert job_rows[0]["dedupe_key"] == f"bank_statement_parse:checksum:{checksum}"


def test_parse_bank_statement_same_checksum_is_isolated_by_company(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_same_checksum_is_isolated_by_company
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())

    first_response = client.post(
        "/bank-statements/parse",
        json=_parse_payload("file_duplicate_canonical_1"),
        headers=_auth_headers(company_id="company_demo"),
    )
    other_payload = {
        **_parse_payload("file_duplicate_company_other_1"),
        "bank_account_id": "bank_other_1",
        "company_id": "company_other",
    }
    second_response = client.post(
        "/bank-statements/parse",
        json=other_payload,
        headers=_auth_headers(company_id="company_other"),
    )

    assert first_response.status_code == 202
    assert second_response.status_code == 202
    assert second_response.json()["job_id"] != first_response.json()["job_id"]
    with get_engine().begin() as connection:
        job_rows = connection.execute(
            select(jobs)
            .where(jobs.c.job_type == "bank_statement_parse")
            .order_by(jobs.c.company_id)
        ).mappings().all()
        checksum = connection.execute(
            select(source_files.c.checksum).where(
                source_files.c.id == "file_duplicate_canonical_1"
            )
        ).scalar_one()
    # checksum dedupe 的唯一性边界必须是 company；同一文件内容跨企业上传
    # 应创建各自任务，不能因为 dedupe_key 文本相同而复用或泄漏另一企业 job。
    assert [row["company_id"] for row in job_rows] == ["company_demo", "company_other"]
    assert {row["dedupe_key"] for row in job_rows} == {
        f"bank_statement_parse:checksum:{checksum}"
    }


def test_parse_bank_statement_unique_conflict_reloads_checksum_job(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_unique_conflict_reloads_checksum_job
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_api.infra.bank_statement_task import checksum_guard

    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())

    first_response = client.post(
        "/bank-statements/parse",
        json=_parse_payload("file_duplicate_canonical_1"),
        headers=_auth_headers(),
    )
    assert first_response.status_code == 202

    original_loader = checksum_guard._load_reusable_bank_statement_job_by_checksum
    call_count = 0

    def stale_then_reload(
        connection: Connection,
        *,
        company_id: str,
        checksum: str,
    ) -> RowMapping | None:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return None
        return original_loader(
            connection,
            company_id=company_id,
            checksum=checksum,
        )

    # 该用例模拟两个同 checksum 请求同时通过前置查询的竞态。
    # 第二个请求插入时撞上 `(company_id, dedupe_key)` 唯一约束后，必须重新读取
    # 已存在的 checksum canonical job，而不是把数据库 IntegrityError 透给 API。
    with patch.object(
        checksum_guard,
        "_load_reusable_bank_statement_job_by_checksum",
        side_effect=stale_then_reload,
    ):
        second_response = client.post(
            "/bank-statements/parse",
            json=_parse_payload("file_duplicate_alias_1"),
            headers=_auth_headers(),
        )

    assert second_response.status_code == 202
    assert second_response.json()["job_id"] == first_response.json()["job_id"]
    assert call_count >= 2


def test_noncanonical_same_checksum_duplicate_continue_does_not_write_formal_results(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_noncanonical_same_checksum_duplicate_continue_does_not_write_formal_results
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())

    canonical_response = client.post(
        "/bank-statements/parse",
        json=_parse_payload("file_duplicate_canonical_1"),
        headers=_auth_headers(),
    )
    assert canonical_response.status_code == 202
    summary = _submit_and_process(
        client=client,
        source_file_id="file_invalid_1",
        skill_result=_duplicate_skill_result("file_invalid_1"),
        seed_duplicate_transactions=True,
    )
    assert summary["required_action_type"] == "resolve_duplicate"

    with get_engine().begin() as connection:
        canonical_checksum = connection.execute(
            select(source_files.c.checksum).where(
                source_files.c.id == "file_duplicate_canonical_1"
            )
        ).scalar_one()
        connection.execute(
            update(source_files)
            .where(source_files.c.id == "file_invalid_1")
            .values(checksum=canonical_checksum)
        )

    response = client.post(
        "/bank-statements/resolve-duplicate",
        json=_resolve_duplicate_payload(
            summary,
            resolution_outcome="false_positive_continue_import",
        ),
        headers=_auth_headers(),
    )

    assert response.status_code == 409
    assert response.json()["detail"]["reason_code"] == "checksum_canonical_conflict"
    assert _transaction_ids_for_source_file("file_invalid_1") == []
    assert _downstream_jobs_for_source_file("file_invalid_1") == []


def test_persisted_bank_statement_creates_prd09_classification_and_reconciliation_jobs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_persisted_bank_statement_creates_prd09_classification_and_reconciliation_jobs
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())

    summary = _submit_and_process(
        client=client,
        source_file_id="file_pass_auto_1",
        skill_result=_duplicate_skill_result("file_pass_auto_1"),
    )

    assert summary["task_state"] == "succeeded"
    assert summary["verification_status"] == "PASS"
    downstream_jobs = _downstream_jobs_for_source_file("file_pass_auto_1")
    assert [row["job_type"] for row in downstream_jobs] == [
        "classification",
        "reconciliation",
    ]
    assert [row["business_ref_type"] for row in downstream_jobs] == [
        "classification_source_file",
        "reconciliation_source_file",
    ]
    assert {
        row["dedupe_key"]
        for row in downstream_jobs
    } == {
        "classification:v1:s:16:file_pass_auto_1:p:2026-03-10:2026-03-11:active",
        "reconciliation:v1:s:16:file_pass_auto_1:b:active",
    }


def test_resolve_duplicate_canonical_continue_import_replay_returns_410(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_resolve_duplicate_canonical_continue_import_replay_returns_410
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())

    summary = _submit_and_process(
        client=client,
        source_file_id="file_duplicate_canonical_1",
        skill_result=_duplicate_skill_result("file_duplicate_canonical_1"),
        seed_duplicate_transactions=True,
    )
    assert summary["required_action_type"] == "resolve_duplicate"

    payload = _resolve_duplicate_payload(
        summary,
        resolution_outcome="false_positive_continue_import",
    )
    with patch(
        "keeya_api.application.bank_statement.build_bank_statement_telemetry_events",
        return_value=[],
    ) as telemetry_mock:
        first_response = client.post(
            "/bank-statements/resolve-duplicate",
            json=payload,
            headers=_auth_headers(),
        )
        second_response = client.post(
            "/bank-statements/resolve-duplicate",
            json=payload,
            headers=_auth_headers(),
        )
        mismatched_replay = client.post(
            "/bank-statements/resolve-duplicate",
            json=_resolve_duplicate_payload(
                summary,
                resolution_outcome="false_positive_continue_import",
                note="changed note breaks idempotency key",
            ),
            headers=_auth_headers(),
        )

    assert first_response.status_code == 202
    assert second_response.status_code == 410
    assert first_response.json()["task_state"] == "succeeded"
    assert first_response.json()["verification_status"] == "PASS"
    assert second_response.json()["detail"]["reason_code"] == "EXPIRED_OR_CONSUMED_TOKEN"
    assert mismatched_replay.status_code == 410
    assert mismatched_replay.json()["detail"]["reason_code"] == "EXPIRED_OR_CONSUMED_TOKEN"
    assert len(_transaction_ids_for_source_file("file_duplicate_canonical_1")) == 2
    assert len(_downstream_jobs_for_source_file("file_duplicate_canonical_1")) == 2

    with get_engine().begin() as connection:
        notification_rows = connection.execute(
            select(notifications.c.event_type)
            .where(notifications.c.job_id == summary["job_id"])
            .order_by(notifications.c.created_at)
        ).all()
        work_item_row = connection.execute(
            select(work_items).where(work_items.c.job_id == summary["job_id"])
        ).mappings().one()
        checker_item = connection.execute(
            select(job_items).where(
                job_items.c.job_id == summary["job_id"],
                job_items.c.item_key == "run_checker",
            )
        ).mappings().one()
        lifecycle_audit_rows = connection.execute(
            select(audit_logs).where(
                audit_logs.c.job_id == summary["job_id"],
                audit_logs.c.action == "task.action_token.consumed",
            )
        ).mappings().all()
        record_row = connection.execute(
            select(bank_statement_parse_records.c.checker_json).where(
                bank_statement_parse_records.c.job_id == summary["job_id"]
            )
        ).mappings().one()
    assert [row[0] for row in notification_rows] == [
        "accepted",
        "requires_user_action",
        "requires_user_action",
        "completed",
    ]
    assert work_item_row["closed_at"] is not None
    assert checker_item["action_token"] is None
    assert checker_item["action_expires_at"] is None
    assert checker_item["resume_target"] is None
    assert len(lifecycle_audit_rows) == 1
    lifecycle_reason_raw = str(lifecycle_audit_rows[0]["reason"])
    lifecycle_reason = json.loads(lifecycle_reason_raw)
    assert lifecycle_reason["schema"] == "task_action_lifecycle_audit_v1"
    assert lifecycle_reason["lifecycle_reason_code"] == "action_token_consumed"
    assert lifecycle_reason["job_type"] == "bank_statement_parse"
    assert lifecycle_reason["action_type"] == "resolve_duplicate"
    assert lifecycle_reason["job_item_id"] == checker_item["id"]
    assert lifecycle_reason["safe_action_token_id"] == safe_action_token_id(
        str(payload["action_token"])
    )
    assert str(payload["action_token"]) not in lifecycle_reason_raw
    assert "finance reviewed duplicate warning" not in lifecycle_reason_raw
    formal_result = record_row["checker_json"]["formal_result"]
    assert formal_result["action_token"] == safe_action_token_id(str(payload["action_token"]))
    assert str(payload["action_token"]) not in json.dumps(formal_result, sort_keys=True)
    assert telemetry_mock.call_count == 1
    assert all(
        call.kwargs["required_action_type"] == "resolve_duplicate"
        for call in telemetry_mock.call_args_list
    )


def test_resolve_duplicate_continue_import_verifier_block_creates_open_detail_pending(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """manual continue-import verifier block 转为只读 Pending，不得写下游。"""

    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    monkeypatch.setattr(
        "keeya_api.infra.bank_statement_task.actions.evaluate_sync_verifier_gate",
        lambda **_kwargs: _verifier_block_decision(),
    )
    client = TestClient(create_app())
    summary = _submit_and_process(
        client=client,
        source_file_id="file_duplicate_canonical_1",
        skill_result=_duplicate_skill_result("file_duplicate_canonical_1"),
        seed_duplicate_transactions=True,
    )

    response = client.post(
        "/bank-statements/resolve-duplicate",
        json=_resolve_duplicate_payload(
            summary,
            resolution_outcome="false_positive_continue_import",
        ),
        headers=_auth_headers(),
    )

    assert response.status_code == 202
    payload = response.json()
    assert payload["task_state"] == "requires_user_action"
    assert payload["required_action_type"] is None
    assert payload["action_token"] is None
    assert _transaction_ids_for_source_file("file_duplicate_canonical_1") == []
    assert _downstream_jobs_for_source_file("file_duplicate_canonical_1") == []
    with get_engine().begin() as connection:
        job_row = connection.execute(
            select(jobs).where(jobs.c.id == summary["job_id"])
        ).mappings().one()
        item_rows = {
            row["item_key"]: row
            for row in connection.execute(
                select(job_items).where(job_items.c.job_id == summary["job_id"])
            ).mappings()
        }
        work_item_row = connection.execute(
            select(work_items).where(work_items.c.job_id == summary["job_id"])
        ).mappings().one()
        notification_rows = (
            connection.execute(
                select(notifications)
                .where(
                    notifications.c.job_id == summary["job_id"],
                    notifications.c.event_type == "requires_user_action",
                )
                .order_by(notifications.c.message_version.asc())
            )
            .mappings()
            .all()
        )
        check_row = (
            connection.execute(
                select(job_check_results)
                .where(
                    job_check_results.c.job_id == summary["job_id"],
                    job_check_results.c.checker_name == "verifier_agent:bank_statement_gate",
                )
                .order_by(job_check_results.c.checked_at.desc())
            )
            .mappings()
            .first()
        )
        record_row = connection.execute(
            select(bank_statement_parse_records).where(
                bank_statement_parse_records.c.source_file_id == "file_duplicate_canonical_1"
            )
        ).mappings().one()
        assert item_rows["run_checker"]["task_state"] == "requires_user_action"
        assert item_rows["run_checker"]["blocked_action_type"] is None
        assert item_rows["run_checker"]["action_token"] is None
        assert item_rows["run_checker"]["action_expires_at"] is None
        assert item_rows["run_checker"]["last_error"] is None
        assert item_rows["publish_notification"]["task_state"] == "succeeded"
        assert item_rows["publish_notification"]["last_error"] is None
        assert work_item_row["required_action_type"] is None
        assert work_item_row["object_id"] == "file_duplicate_canonical_1"
        assert any(row["next_action"] == "open_task_detail" for row in notification_rows)
        assert all(row["next_action"] != "upload_missing_file" for row in notification_rows)
        assert check_row is not None
        details = check_row["details_json"]
        assert details["blocker_surface"] == "verifier"
        assert details["recommended_action"] == "contact_admin"
        assert details["business_result_generated"] is False
        assert details["provider_error_code"] == "verifier_provider_timeout"
        assert details["required_action_type"] is None
        assert details["next_action"] == "open_task_detail"
        failure_reason = json.loads(str(job_row["failure_reason"]))
        assert failure_reason["blocker_surface"] == "verifier"
        assert failure_reason["business_result_generated"] is False
        assert failure_reason["provider_error_code"] == "verifier_provider_timeout"
        formal_result = record_row["checker_json"]["formal_result"]
        assert formal_result["status"] == "blocked_by_verifier"
        assert formal_result["business_result_generated"] is False
        assert formal_result["transaction_ids"] == []


@pytest.mark.parametrize(
    ("payload_overrides", "expected_internal_reason"),
    [
        ({"job_version": 999}, "stale_submission"),
        ({"object_version": "bank_statement_action:stale"}, "stale_submission"),
    ],
)
def test_bank_statement_stale_action_payload_returns_410_without_side_effects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    payload_overrides: dict[str, object],
    expected_internal_reason: str,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_bank_statement_stale_action_payload_returns_410_without_side_effects
    锁定银行流水 action payload 版本过期时的单次 token 生命周期错误。
    若失败通常说明 stale job/object version 被误回退成 409 或产生了业务副作用。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())

    summary = _submit_and_process(
        client=client,
        source_file_id="file_duplicate_canonical_1",
        skill_result=_duplicate_skill_result("file_duplicate_canonical_1"),
        seed_duplicate_transactions=True,
    )
    payload = {
        **_resolve_duplicate_payload(
            summary,
            resolution_outcome="false_positive_continue_import",
        ),
        **payload_overrides,
    }

    response = client.post(
        "/bank-statements/resolve-duplicate",
        json=payload,
        headers=_auth_headers(),
    )

    assert response.status_code == 410
    assert response.json()["detail"]["reason_code"] == "EXPIRED_OR_CONSUMED_TOKEN"
    assert response.json()["detail"]["internal_reason_code"] == expected_internal_reason
    assert _transaction_ids_for_source_file("file_duplicate_canonical_1") == []
    assert _downstream_jobs_for_source_file("file_duplicate_canonical_1") == []


def test_legacy_confirm_alias_maps_duplicate_to_continue_import(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_legacy_confirm_alias_maps_duplicate_to_continue_import
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())

    summary = _submit_and_process(
        client=client,
        source_file_id="file_duplicate_alias_1",
        skill_result=_duplicate_skill_result("file_duplicate_alias_1"),
        seed_duplicate_transactions=True,
    )
    assert summary["required_action_type"] == "resolve_duplicate"

    with patch(
        "keeya_api.application.bank_statement.build_bank_statement_telemetry_events",
        return_value=[],
    ) as telemetry_mock:
        response = client.post(
            "/bank-statements/confirm",
            json=_legacy_alias_payload(summary, decision="confirm"),
            headers=_auth_headers(),
        )
        replay_response = client.post(
            "/bank-statements/confirm",
            json=_legacy_alias_payload(summary, decision="confirm"),
            headers=_auth_headers(),
        )

    assert response.status_code == 202
    assert replay_response.status_code == 410
    assert response.json()["task_state"] == "succeeded"
    assert response.json()["verification_status"] == "PASS"
    assert replay_response.json()["detail"]["reason_code"] == "EXPIRED_OR_CONSUMED_TOKEN"
    assert len(_transaction_ids_for_source_file("file_duplicate_alias_1")) == 2
    assert telemetry_mock.call_args.kwargs["required_action_type"] == "resolve_duplicate"


def test_legacy_reject_alias_maps_duplicate_to_skip_import_without_new_transactions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_legacy_reject_alias_maps_duplicate_to_skip_import_without_new_transactions
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())

    summary = _submit_and_process(
        client=client,
        source_file_id="file_duplicate_alias_1",
        skill_result=_duplicate_skill_result("file_duplicate_alias_1"),
        seed_duplicate_transactions=True,
    )

    with patch(
        "keeya_api.application.bank_statement.build_bank_statement_telemetry_events",
        return_value=[],
    ) as telemetry_mock:
        response = client.post(
            "/bank-statements/reject",
            json=_legacy_alias_payload(summary, decision="reject"),
            headers=_auth_headers(),
        )
        replay_response = client.post(
            "/bank-statements/reject",
            json=_legacy_alias_payload(summary, decision="reject"),
            headers=_auth_headers(),
        )

    assert response.status_code == 202
    assert replay_response.status_code == 410
    assert response.json()["task_state"] == "succeeded"
    assert response.json()["verification_status"] == "WARN"
    assert replay_response.json()["detail"]["reason_code"] == "EXPIRED_OR_CONSUMED_TOKEN"
    assert _transaction_ids_for_source_file("file_duplicate_alias_1") == []
    assert _downstream_jobs_for_source_file("file_duplicate_alias_1") == []
    assert telemetry_mock.call_args.kwargs["required_action_type"] == "resolve_duplicate"


def test_mark_invalid_canonical_finishes_succeeded_fail_without_transactions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_mark_invalid_canonical_finishes_succeeded_fail_without_transactions
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())

    summary = _submit_and_process(
        client=client,
        source_file_id="file_invalid_1",
        skill_result=_invalid_skill_result("file_invalid_1"),
    )
    assert summary["required_action_type"] == "mark_invalid"

    with patch(
        "keeya_api.application.bank_statement.build_bank_statement_telemetry_events",
        return_value=[],
    ) as telemetry_mock:
        response = client.post(
            "/bank-statements/mark-invalid",
            json=_mark_invalid_payload(summary),
            headers=_auth_headers(),
        )

    assert response.status_code == 202
    assert response.json()["task_state"] == "succeeded"
    assert response.json()["verification_status"] == "FAIL"
    assert response.json()["required_action_type"] is None
    assert _transaction_ids_for_source_file("file_invalid_1") == []
    assert telemetry_mock.call_args.kwargs["required_action_type"] == "mark_invalid"

    with get_engine().begin() as connection:
        notification_rows = connection.execute(
            select(notifications.c.event_type)
            .where(notifications.c.job_id == summary["job_id"])
            .order_by(notifications.c.created_at)
        ).all()
        checker_item = connection.execute(
            select(job_items).where(
                job_items.c.job_id == summary["job_id"],
                job_items.c.item_key == "run_checker",
            )
        ).mappings().one()
        lifecycle_audit_rows = connection.execute(
            select(audit_logs).where(
                audit_logs.c.job_id == summary["job_id"],
                audit_logs.c.action == "task.action_token.consumed",
            )
        ).mappings().all()
        record_row = connection.execute(
            select(bank_statement_parse_records.c.checker_json).where(
                bank_statement_parse_records.c.job_id == summary["job_id"]
            )
        ).mappings().one()
    assert [row[0] for row in notification_rows] == [
        "accepted",
        "requires_user_action",
        "requires_user_action",
        "completed",
    ]
    assert checker_item["action_token"] is None
    assert checker_item["action_expires_at"] is None
    assert checker_item["resume_target"] is None
    assert len(lifecycle_audit_rows) == 1
    lifecycle_reason_raw = str(lifecycle_audit_rows[0]["reason"])
    lifecycle_reason = json.loads(lifecycle_reason_raw)
    assert lifecycle_reason["action_type"] == "mark_invalid"
    assert lifecycle_reason["lifecycle_reason_code"] == "action_token_consumed"
    assert lifecycle_reason["safe_action_token_id"] == safe_action_token_id(
        str(_mark_invalid_payload(summary)["action_token"])
    )
    assert str(_mark_invalid_payload(summary)["action_token"]) not in lifecycle_reason_raw
    assert "finance confirmed invalid input" not in lifecycle_reason_raw
    formal_result = record_row["checker_json"]["formal_result"]
    assert formal_result["action_token"] == safe_action_token_id(
        str(_mark_invalid_payload(summary)["action_token"])
    )
    assert str(_mark_invalid_payload(summary)["action_token"]) not in json.dumps(
        formal_result,
        sort_keys=True,
    )


def test_canonical_actions_reject_malformed_payloads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_canonical_actions_reject_malformed_payloads
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())

    duplicate_summary = _submit_and_process(
        client=client,
        source_file_id="file_duplicate_canonical_1",
        skill_result=_duplicate_skill_result("file_duplicate_canonical_1"),
        seed_duplicate_transactions=True,
    )
    invalid_duplicate_response = client.post(
        "/bank-statements/resolve-duplicate",
        json={
            **_resolve_duplicate_payload(
                duplicate_summary,
                resolution_outcome="unexpected_outcome",
            ),
            "resolution_payload": {
                "resolution_outcome": "unexpected_outcome",
                "selected_duplicate_source_file_id": "file_existing_duplicate_1",
            },
        },
        headers=_auth_headers(),
    )

    invalid_summary = _submit_and_process(
        client=client,
        source_file_id="file_invalid_1",
        skill_result=_invalid_skill_result("file_invalid_1"),
    )
    missing_reason_response = client.post(
        "/bank-statements/mark-invalid",
        json={
            **_mark_invalid_payload(invalid_summary),
            "resolution_payload": {"note": "missing invalid reason code"},
        },
        headers=_auth_headers(),
    )
    blank_duplicate_source_response = client.post(
        "/bank-statements/resolve-duplicate",
        json={
            **_resolve_duplicate_payload(
                duplicate_summary,
                resolution_outcome="false_positive_continue_import",
            ),
            "resolution_payload": {
                "resolution_outcome": "false_positive_continue_import",
                "selected_duplicate_source_file_id": "",
            },
        },
        headers=_auth_headers(),
    )
    blank_invalid_reason_response = client.post(
        "/bank-statements/mark-invalid",
        json={
            **_mark_invalid_payload(invalid_summary),
            "resolution_payload": {"invalid_reason_code": "", "note": "blank invalid reason"},
        },
        headers=_auth_headers(),
    )

    # canonical action 必须硬校验 outcome/必填字段，不能把畸形 payload
    # 悄悄吞掉后走到别的终态，否则 reviewer 指出的 “resolve_duplicate 误落 mark_invalid”
    # 会在真实网络重试和前端 bug 场景里再次出现。
    assert invalid_duplicate_response.status_code == 409
    assert invalid_duplicate_response.json()["detail"]["reason_code"] == "required_action_mismatch"
    assert missing_reason_response.status_code == 409
    assert missing_reason_response.json()["detail"]["reason_code"] == "missing_required_field"
    assert blank_duplicate_source_response.status_code == 409
    assert (
        blank_duplicate_source_response.json()["detail"]["reason_code"]
        == "missing_required_field"
    )
    assert blank_invalid_reason_response.status_code == 409
    assert blank_invalid_reason_response.json()["detail"]["reason_code"] == "missing_required_field"


def test_bank_statement_actions_reject_required_action_mismatch_and_team_bot_finance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_bank_statement_actions_reject_required_action_mismatch_and_team_bot_finance
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())

    duplicate_summary = _submit_and_process(
        client=client,
        source_file_id="file_duplicate_canonical_1",
        skill_result=_duplicate_skill_result("file_duplicate_canonical_1"),
        seed_duplicate_transactions=True,
    )
    mismatch_response = client.post(
        "/bank-statements/mark-invalid",
        json=_mark_invalid_payload(duplicate_summary),
        headers=_auth_headers(),
    )
    team_bot_response = client.post(
        "/bank-statements/resolve-duplicate",
        json={
            **_resolve_duplicate_payload(
                duplicate_summary,
                resolution_outcome="false_positive_continue_import",
            ),
            "channel": "team_bot",
        },
        headers=_auth_headers(channel="team_bot"),
    )

    assert mismatch_response.status_code == 409
    assert mismatch_response.json()["detail"]["reason_code"] == "required_action_mismatch"
    assert team_bot_response.status_code == 202
    assert team_bot_response.json()["task_state"] == "succeeded"


def test_expired_duplicate_action_returns_conflict_and_keeps_transactions_empty(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_expired_duplicate_action_returns_conflict_and_keeps_transactions_empty
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())

    summary = _submit_and_process(
        client=client,
        source_file_id="file_duplicate_canonical_1",
        skill_result=_duplicate_skill_result("file_duplicate_canonical_1"),
        seed_duplicate_transactions=True,
    )
    now = datetime.now(UTC) - timedelta(hours=1)
    with get_engine().begin() as connection:
        connection.execute(
            update(jobs)
            .where(jobs.c.id == summary["job_id"])
            .values(deadline_at=now, updated_at=now)
        )
        connection.execute(
            update(job_items)
            .where(job_items.c.job_id == summary["job_id"])
            .values(action_expires_at=now, updated_at=now)
        )
        connection.execute(
            update(work_items)
            .where(work_items.c.job_id == summary["job_id"])
            .values(deadline_at=now, updated_at=now)
        )

    response = client.post(
        "/bank-statements/resolve-duplicate",
        json=_resolve_duplicate_payload(
            summary,
            resolution_outcome="false_positive_continue_import",
        ),
        headers=_auth_headers(),
    )

    assert response.status_code == 410
    assert response.json()["detail"]["reason_code"] == "EXPIRED_OR_CONSUMED_TOKEN"
    assert _transaction_ids_for_source_file("file_duplicate_canonical_1") == []


def test_old_duplicate_token_is_rejected_after_token_rotation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_old_duplicate_token_is_rejected_after_token_rotation
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_bank_statement_db(tmp_path))
    reset_engine_cache()
    client = TestClient(create_app())

    summary = _submit_and_process(
        client=client,
        source_file_id="file_duplicate_canonical_1",
        skill_result=_duplicate_skill_result("file_duplicate_canonical_1"),
        seed_duplicate_transactions=True,
    )
    with get_engine().begin() as connection:
        connection.execute(
            update(job_items)
            .where(job_items.c.job_id == summary["job_id"])
            .values(
                action_token="rotated_token_for_new_round",
                action_expires_at=datetime.now(UTC) + timedelta(hours=4),
                updated_at=datetime.now(UTC),
            )
        )

    response = client.post(
        "/bank-statements/resolve-duplicate",
        json=_resolve_duplicate_payload(
            summary,
            resolution_outcome="false_positive_continue_import",
        ),
        headers=_auth_headers(),
    )

    # 这里用“直接轮换 token”模拟新一轮 action 卡片发出后的旧 token 提交。
    # merge-plan 要求旧 token 必须被硬拦截，不能因为仍是同一个 job 就被宽松放过。
    assert response.status_code == 410
    assert response.json()["detail"]["reason_code"] == "EXPIRED_OR_CONSUMED_TOKEN"
    assert response.json()["detail"]["internal_reason_code"] == "action_token_mismatch"
