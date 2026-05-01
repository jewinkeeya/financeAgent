from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from keeya_api.app import create_app
from keeya_api.application.verifier.sync_gate import SyncVerifierGateDecision
from keeya_api.infra.database import get_engine, reset_engine_cache
from keeya_domain import VerificationStatus
from migrations.schema import transactions
from tests.api.test_source_file_intake import _bootstrap_source_file_db, _upload

BANK_FIXTURE_ROOT = Path(__file__).resolve().parents[1] / "fixtures" / "bank_statement"


@pytest.fixture(autouse=True)
def _force_bank_statement_verifier_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    # 中文注释：本 e2e 聚焦上传、source_file 幂等、parser/checker 与正式交易落库；
    # verifier provider 的阻断和降级路径由 verifier 专项测试覆盖。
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


def _read_bank_fixture(name: str) -> bytes:
    content = (BANK_FIXTURE_ROOT / name).read_bytes()
    assert content.strip()
    return content


def _bank_headers() -> dict[str, str]:
    return {
        "X-Keeya-Local-Actor-Id": "user_finance_1",
        "X-Keeya-Local-User-Id": "user_finance_1",
        "X-Keeya-Local-Role": "finance",
        "X-Keeya-Local-Channel": "desktop",
        "X-Keeya-Local-Company-Id": "company_demo",
        "X-Keeya-Session-Id": "local:desktop:user_finance_1",
    }


def _upload_bank_fixture(
    client: TestClient,
    fixture_name: str,
    *,
    mime_type: str,
) -> dict[str, object]:
    response = _upload(
        client,
        _read_bank_fixture(fixture_name),
        filename=fixture_name,
        content_type=mime_type,
        session_id="local:desktop:user_finance_1",
    )
    assert response.status_code == 201
    return cast(dict[str, object], response.json())


def _process_job(job_id: str) -> None:
    from keeya_worker.runtime import bank_statement as bank_statement_runtime

    assert bank_statement_runtime.process_queued_bank_statement_job(job_id) is True


def _summary(client: TestClient, job_id: str) -> dict[str, object]:
    response = client.get(f"/bank-statements/tasks/{job_id}", headers=_bank_headers())
    assert response.status_code == 200
    return cast(dict[str, object], response.json())


def _transaction_rows(source_file_id: str) -> list[dict[str, object]]:
    with get_engine().begin() as connection:
        return [
            dict(row)
            for row in connection.execute(
                select(transactions).where(transactions.c.source_file_id == source_file_id)
            )
            .mappings()
            .all()
        ]


def test_first_bank_statement_upload_parses_pass_and_persists_transactions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_url, _store_root = _bootstrap_source_file_db(tmp_path, monkeypatch)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    payload = _upload_bank_fixture(
        client,
        "12345678_01112024_30112024.csv",
        mime_type="text/csv",
    )
    job_id = str(cast(dict[str, object], payload["auto_dispatched_job"])["job_id"])
    source_file_id = str(payload["source_file_id"])

    _process_job(job_id)
    summary = _summary(client, job_id)
    persisted = _transaction_rows(source_file_id)

    assert summary["task_state"] == "succeeded"
    assert summary["verification_status"] == "PASS"
    assert summary["required_action_type"] is None
    assert len(persisted) == 3
    assert [row["amount_minor"] for row in persisted] == [-1250, 200000, -4590]


def test_duplicate_upload_with_missing_storage_restores_object_and_reuses_job(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_url, store_root = _bootstrap_source_file_db(tmp_path, monkeypatch)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    fixture_name = "12345678_01112024_30112024.csv"
    first_payload = _upload_bank_fixture(client, fixture_name, mime_type="text/csv")
    missing_object = store_root / str(first_payload["storage_key"])
    missing_object.unlink()

    response = _upload(
        client,
        _read_bank_fixture(fixture_name),
        filename=fixture_name,
        content_type="text/csv",
        session_id="local:desktop:user_finance_1",
    )
    payload = response.json()

    assert response.status_code == 200
    assert payload["idempotent_reused"] is True
    assert payload["source_file_id"] == first_payload["source_file_id"]
    assert payload["auto_dispatched_job"]["job_id"] == first_payload["auto_dispatched_job"][
        "job_id"
    ]
    assert payload["auto_dispatched_job"]["task_state"] == "queued"
    assert missing_object.is_file()
    assert missing_object.read_bytes() == _read_bank_fixture(fixture_name)


def test_revolut_upload_uses_completed_date_mapping_and_persists_transactions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_url, _store_root = _bootstrap_source_file_db(tmp_path, monkeypatch)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    payload = _upload_bank_fixture(
        client,
        "account-statement_2024-01-01_2024-01-10_undefined-undefined_abc123.csv",
        mime_type="text/csv",
    )
    job_id = str(cast(dict[str, object], payload["auto_dispatched_job"])["job_id"])
    source_file_id = str(payload["source_file_id"])

    _process_job(job_id)
    summary = _summary(client, job_id)
    persisted = _transaction_rows(source_file_id)

    assert summary["task_state"] == "succeeded"
    assert summary["verification_status"] == "PASS"
    assert len(persisted) == 2
    assert [row["booked_at"].date().isoformat() for row in persisted] == [
        "2024-01-02",
        "2024-01-03",
    ]
    assert [row["amount_minor"] for row in persisted] == [-1234, 25000]


def test_bpaca_ofx_baseline_upload_still_persists_transactions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_url, _store_root = _bootstrap_source_file_db(tmp_path, monkeypatch)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    payload = _upload_bank_fixture(client, "BPACA_OP_20220802.ofx", mime_type="application/x-ofx")
    job_id = str(cast(dict[str, object], payload["auto_dispatched_job"])["job_id"])
    source_file_id = str(payload["source_file_id"])

    _process_job(job_id)
    summary = _summary(client, job_id)
    persisted = _transaction_rows(source_file_id)

    assert summary["verification_status"] == "PASS"
    assert len(persisted) == 2
    assert [row["amount_minor"] for row in persisted] == [-4210, 100000]
