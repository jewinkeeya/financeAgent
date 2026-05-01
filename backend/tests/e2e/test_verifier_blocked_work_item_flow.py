from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from keeya_api.app import create_app
from keeya_api.application.verifier.sync_gate import SyncVerifierGateDecision
from keeya_api.infra.database import get_engine, reset_engine_cache
from keeya_api.infra.bank_statement_task_store import bank_statement_parse_records
from keeya_domain import VerificationStatus
from keeya_skills.result import SkillResult
from migrations.schema import (
    job_check_results,
    user_company_access,
    notifications,
    sessions,
    transactions,
    work_items,
)
from tests.api.task_inbox_test_utils import auth_headers
from tests.worker import test_bank_statement_worker_runtime as bank_worker


def test_verifier_blocked_bank_statement_creates_visible_pending_work_item(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """checker PASS 后 verifier gate 阻断时，聊天 Pending 指引必须有真实待办支撑。"""

    database_url = _bootstrap_bank_e2e_db(tmp_path, monkeypatch)
    job_id = _submit_worker_job(
        source_file_id="file_worker_stmt_1",
        file_text=bank_worker._read_fixture("bank_statement_pass.csv"),
    )
    _insert_chat_link_event(database_url, job_id=job_id)

    from keeya_worker.runtime import bank_statement as bank_statement_runtime

    with patch.object(
        bank_statement_runtime,
        "dispatch_tool_call",
        return_value=SkillResult(
            skill="ingestion",
            action="parse_bank_statement",
            status="succeeded",
            payload=_bank_pass_payload("file_worker_stmt_1"),
        ),
    ), patch(
        "keeya_api.infra.bank_statement_task.processing.evaluate_sync_verifier_gate",
        return_value=_verifier_block_decision(),
    ):
        assert bank_statement_runtime.process_queued_bank_statement_job(job_id) is True

    work_item_row = _single_work_item(job_id)
    check_details = _latest_check_details(job_id)
    bridge_summary = _latest_bridge_summary(job_id)
    inbox_item = _inbox_item(job_id)

    assert work_item_row["object_id"] == "file_worker_stmt_1"
    assert check_details["reason_code"] == "verifier_gate_blocked"
    assert check_details["blocker_surface"] == "verifier"
    assert check_details["recommended_action"] == "contact_admin"
    assert "已登记到 Pending" in bridge_summary
    assert str(work_item_row["id"]) in bridge_summary
    assert inbox_item["work_item_id"] == str(work_item_row["id"])
    assert inbox_item["source_file_id"] == "file_worker_stmt_1"
    assert inbox_item["blocker_surface"] == "verifier"
    assert inbox_item["recommended_action"] == "contact_admin"
    assert _transaction_ids("file_worker_stmt_1") == []


def test_checker_fail_bank_statement_creates_visible_pending_work_item(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """checker FAIL 要进入同一个 Pending/read-model 生命周期。"""

    _bootstrap_bank_e2e_db(tmp_path, monkeypatch)
    job_id = _submit_worker_job(
        source_file_id="file_worker_stmt_1",
        file_text=bank_worker._read_fixture("bank_statement_pass.csv"),
    )

    from keeya_worker.runtime import bank_statement as bank_statement_runtime

    with patch.object(
        bank_statement_runtime,
        "dispatch_tool_call",
        return_value=SkillResult(
            skill="ingestion",
            action="parse_bank_statement",
            status="succeeded",
            payload=_bank_checker_fail_payload("file_worker_stmt_1"),
        ),
    ):
        assert bank_statement_runtime.process_queued_bank_statement_job(job_id) is True

    inbox_item = _inbox_item(job_id)
    assert _single_work_item(job_id)["object_id"] == "file_worker_stmt_1"
    assert inbox_item["blocker_surface"] == "checker"
    assert inbox_item["recommended_action"] == "mark_invalid"
    assert inbox_item["reason_code"] == "SCANNED_PDF_DETECTED"


def test_storage_missing_dispatch_reuse_creates_visible_pending_work_item(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """storage 对象缺失复用坏记录时，worker 收口为 Pending 待办而不是空列表。"""

    _bootstrap_bank_e2e_db(tmp_path, monkeypatch)
    job_id = _submit_worker_job(
        source_file_id="file_worker_stmt_1",
        file_text=bank_worker._read_fixture("bank_statement_pass.csv"),
    )
    with get_engine().begin() as connection:
        connection.execute(
            update(bank_statement_parse_records)
            .where(bank_statement_parse_records.c.source_file_id == "file_worker_stmt_1")
            .values(source_file_json=None)
        )

    from keeya_worker.runtime import bank_statement as bank_statement_runtime

    with patch.object(bank_statement_runtime, "dispatch_tool_call") as dispatch_mock:
        assert bank_statement_runtime.process_queued_bank_statement_job(job_id) is True

    dispatch_mock.assert_not_called()
    inbox_item = _inbox_item(job_id)
    assert _single_work_item(job_id)["object_id"] == "file_worker_stmt_1"
    assert inbox_item["blocker_surface"] == "storage"
    assert inbox_item["recommended_action"] == "retry_after_fix"
    assert inbox_item["reason_code"] == "STORAGE_OBJECT_MISSING"


def _bootstrap_bank_e2e_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    database_url = bank_worker._bootstrap_runtime_db(tmp_path)
    bank_worker._create_telemetry_table(database_url)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    with get_engine().begin() as connection:
        # AI 编辑注释：E2E 通过真实 /tasks/inbox router 读取待办，因此必须补齐
        # session/membership，而不是直接调用 service 绕开认证恢复链路。
        connection.execute(
            user_company_access.insert().values(
                id="access_e2e_finance",
                company_id="company_demo",
                user_id="user_finance_1",
                role="finance",
            )
        )
        connection.execute(
            sessions.insert().values(
                id="web:desktop:finance-session",
                company_id="company_demo",
                actor_id="user_finance_1",
                actor_type="user",
                channel="desktop",
            )
        )
    return database_url


def _submit_worker_job(*, source_file_id: str, file_text: str) -> str:
    return bank_worker._submit_parse_job(
        source_file_id=source_file_id,
        file_name="statement.csv",
        mime_type="text/csv",
        file_text=file_text,
    )


def _insert_chat_link_event(database_url: str, *, job_id: str) -> None:
    bank_worker._insert_chat_link_event(
        database_url,
        job_id=job_id,
        source_file_id="file_worker_stmt_1",
        chat_session_id="web:desktop:finance-session",
    )


def _bank_pass_payload(source_file_id: str) -> dict[str, object]:
    return {
        "message": "statement parsed",
        "source_file": {"source_file_id": source_file_id, "file_name": "statement.csv"},
        "raw_rows": [],
        "normalized_rows": [
            {
                "transaction_date": "2026-03-10",
                "description": "Orange invoice FAC-2026-001",
                "amount": -120.50,
                "currency": "EUR",
                "counterparty": "Orange Business",
                "reference": "FAC-2026-001",
                "original_currency_amount": "EUR -120.50",
            }
        ],
        "checker": {
            "verification_status": "PASS",
            "required_action_type": None,
            "checker_message": "statement parsed",
            "reason_codes": ["bank_statement_checker_passed"],
            "failure_type": None,
        },
    }


def _bank_checker_fail_payload(source_file_id: str) -> dict[str, object]:
    return {
        **_bank_pass_payload(source_file_id),
        "message": "statement is invalid",
        "normalized_rows": [],
        "checker": {
            "verification_status": "FAIL",
            "required_action_type": "mark_invalid",
            "checker_message": "statement is invalid",
            "reason_codes": ["SCANNED_PDF_DETECTED"],
            "failure_type": "file_quality",
        },
    }


def _verifier_block_decision() -> SyncVerifierGateDecision:
    return SyncVerifierGateDecision(
        allow_write=False,
        verification_status=VerificationStatus.FAIL,
        reason_codes=("verifier_gate_blocked",),
        degraded=False,
        provider_error_code=None,
        human_review_required=True,
        evidence={"summary": "Verifier blocked persistence"},
    )


def _single_work_item(job_id: str) -> Mapping[str, object]:
    with get_engine().begin() as connection:
        return connection.execute(
            select(work_items).where(work_items.c.job_id == job_id)
        ).mappings().one()


def _latest_check_details(job_id: str) -> dict[str, object]:
    with get_engine().begin() as connection:
        row = (
            connection.execute(
                select(job_check_results)
                .where(job_check_results.c.job_id == job_id)
                .order_by(job_check_results.c.checked_at.desc())
            )
            .mappings()
            .first()
        )
    assert row is not None
    details = row["details_json"]
    return dict(details) if isinstance(details, Mapping) else json.loads(str(details))


def _latest_bridge_summary(job_id: str) -> str:
    with get_engine().begin() as connection:
        row = (
            connection.execute(
                select(notifications.c.summary)
                .where(notifications.c.job_id == job_id)
                .order_by(notifications.c.created_at.desc())
            )
            .mappings()
            .first()
        )
    assert row is not None
    return str(row["summary"])


def _inbox_item(job_id: str) -> dict[str, object]:
    client = TestClient(create_app())
    response = client.get(
        "/tasks/inbox?surface=desktop",
        headers=auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
    )
    assert response.status_code == 200
    items = [item for item in response.json()["items"] if item["job_id"] == job_id]
    assert len(items) == 1
    return dict(items[0])


def _transaction_ids(source_file_id: str) -> list[str]:
    with get_engine().begin() as connection:
        return [
            str(row[0])
            for row in connection.execute(
                select(transactions.c.id).where(
                    transactions.c.source_file_id == source_file_id
                )
            )
        ]
