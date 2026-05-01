from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select, update

from keeya_api.app import create_app
from keeya_api.infra.batch_attachment_store import get_or_create_batch_context
from keeya_api.infra.database import reset_engine_cache
from keeya_domain import SourceChannel
from keeya_skills.result import SkillResult
from migrations.schema import (
    companies,
    job_items,
    jobs,
    user_company_access,
    metadata,
    notification_logs,
    notifications,
    sessions,
    source_files,
    users,
)


def _bootstrap_batch_ocr_db(tmp_path: Path) -> str:
    database_url = f"sqlite:///{tmp_path / 'batch_ocr_runtime.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(
            users.insert(),
            [
                {"id": "user_finance_1", "email": "finance@example.com"},
                {"id": "user_employee_1", "email": "employee@example.com"},
                {"id": "user_owner_1", "email": "owner@example.com"},
            ],
        )
        # 中文注释：API 运行时已经统一为持久化 session 鉴权，测试不能再只靠
        # X-Keeya-Local-* 调试头伪造身份；这里显式种入 finance/employee/owner
        # 三类会话，确保批量 OCR 权限断言走真实 AuthContext 恢复链路。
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
                    "id": "access_employee_1",
                    "company_id": "company_demo",
                    "user_id": "user_employee_1",
                    "role": "employee",
                },
                {
                    "id": "access_owner_1",
                    "company_id": "company_demo",
                    "user_id": "user_owner_1",
                    "role": "owner",
                },
            ],
        )
        connection.execute(
            sessions.insert(),
            [
                {
                    "id": _session_id(actor_id="user_finance_1", channel="desktop"),
                    "company_id": "company_demo",
                    "actor_id": "user_finance_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": _session_id(actor_id="user_employee_1", channel="team_bot"),
                    "company_id": "company_demo",
                    "actor_id": "user_employee_1",
                    "actor_type": "user",
                    "channel": "team_bot",
                },
                {
                    "id": _session_id(actor_id="user_owner_1", channel="desktop"),
                    "company_id": "company_demo",
                    "actor_id": "user_owner_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
            ],
        )
        # 中文注释：测试库一次性种入 25 个文件，既覆盖 20 个以内的正式批次，
        # 也覆盖 21 个文件的边界拒绝；uploader_id 用来守住 Teams compact 只看本人文件。
        connection.execute(
            source_files.insert(),
            [
                {
                    "id": f"file_batch_{index:02d}",
                    "company_id": "company_demo",
                    "storage_key": f"uploads/file_batch_{index:02d}.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": f"checksum-file-batch-{index:02d}",
                    "source_channel": "desktop",
                    "uploader_id": (
                        "user_employee_1" if index in {2, 18} else "user_finance_1"
                    ),
                }
                for index in range(1, 26)
            ],
        )
    engine.dispose()
    return database_url


def _setup_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, str]:
    database_url = _bootstrap_batch_ocr_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    return TestClient(create_app()), database_url


def _auth_headers(
    *,
    actor_id: str = "user_finance_1",
    role: str = "finance",
    channel: str = "desktop",
    company_id: str = "company_demo",
) -> dict[str, str]:
    return {
        "X-Keeya-Session-Id": _session_id(actor_id=actor_id, channel=channel),
        "X-Keeya-Local-Actor-Id": actor_id,
        "X-Keeya-Local-User-Id": actor_id,
        "X-Keeya-Local-Role": role,
        "X-Keeya-Local-Channel": channel,
        "X-Keeya-Local-Company-Id": company_id,
    }


def _session_id(*, actor_id: str, channel: str) -> str:
    return f"{'teams:chat' if channel == 'team_bot' else 'web:desktop'}:{actor_id}"


def _batch_payload(
    *,
    file_ids: list[str],
    source_batch_id: str | None = None,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "file_ids": file_ids,
        "locale": "fr-FR",
    }
    if source_batch_id is not None:
        payload["source_batch_id"] = source_batch_id
    return payload


def _count_jobs(database_url: str, job_type: str) -> int:
    engine = create_engine(database_url)
    with engine.begin() as connection:
        count = connection.execute(
            select(func.count()).select_from(jobs).where(jobs.c.job_type == job_type)
        ).scalar_one()
    engine.dispose()
    return int(count)


def _parent_batch_job(database_url: str, source_batch_id: str) -> dict[str, object]:
    engine = create_engine(database_url)
    with engine.begin() as connection:
        row = (
            connection.execute(
                select(jobs).where(
                    jobs.c.job_type == "batch_attachment_process",
                    jobs.c.business_ref_id == source_batch_id,
                )
            )
            .mappings()
            .one()
        )
    engine.dispose()
    return dict(row)


def _parent_manifest_rows(database_url: str, parent_job_id: str) -> list[dict[str, object]]:
    engine = create_engine(database_url)
    with engine.begin() as connection:
        rows = (
            connection.execute(
                select(job_items)
                .where(job_items.c.job_id == parent_job_id)
                .order_by(job_items.c.seq_no)
            )
            .mappings()
            .all()
        )
    engine.dispose()
    return [dict(row) for row in rows]


def _count_parent_notifications(database_url: str, parent_job_id: str) -> tuple[int, int]:
    engine = create_engine(database_url)
    with engine.begin() as connection:
        notification_count = connection.execute(
            select(func.count()).select_from(notifications).where(
                notifications.c.job_id == parent_job_id
            )
        ).scalar_one()
        log_count = connection.execute(
            select(func.count())
            .select_from(notification_logs.join(notifications))
            .where(notifications.c.job_id == parent_job_id)
        ).scalar_one()
    engine.dispose()
    return int(notification_count), int(log_count)


def _parent_notifications(database_url: str, parent_job_id: str) -> list[dict[str, object]]:
    engine = create_engine(database_url)
    with engine.begin() as connection:
        rows = (
            connection.execute(
                select(notifications)
                .where(notifications.c.job_id == parent_job_id)
                .order_by(notifications.c.created_at, notifications.c.id)
            )
            .mappings()
            .all()
        )
    engine.dispose()
    return [dict(row) for row in rows]


def _expected_batch_hash(file_ids: list[str]) -> str:
    # 中文注释：批量幂等 hash 必须绑定调用方给出的规范化顺序，不能排序后再算；
    # 否则同一批文件的不同桌面顺序会被误合并，逐文件错误定位也会错位。
    payload = json.dumps(file_ids, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _ocr_job_id(database_url: str, source_file_id: str) -> str:
    engine = create_engine(database_url)
    with engine.begin() as connection:
        row = connection.execute(
            select(jobs.c.id).where(
                jobs.c.job_type == "invoice_ocr",
                jobs.c.business_ref_id == source_file_id,
            )
        ).one()
    engine.dispose()
    return str(row.id)


def _build_parse_result(
    *,
    verification_status: str,
    required_action_type: str | None,
    checker_message: str,
    reason_codes: list[str] | None = None,
) -> SkillResult:
    return SkillResult(
        skill="ingestion",
        action="parse_invoice_document",
        status="ok",
        payload={
            "message": checker_message,
            "raw_values": {"supplier_name": "ACME"},
            "normalized_values": {
                "supplier_name": "ACME",
                "invoice_date": "2026-04-01",
                "amount_ttc": 120.5,
            },
            "confirmed_values": (
                {
                    "supplier_name": "ACME",
                    "invoice_date": "2026-04-01",
                    "amount_ttc": 120.5,
                }
                if required_action_type is None
                else {}
            ),
            "checker": {
                "verification_status": verification_status,
                "required_action_type": required_action_type,
                "checker_message": checker_message,
                "reason_codes": reason_codes or [],
            },
        },
    )


def _process_ocr_job(
    *,
    database_url: str,
    source_file_id: str,
    result: SkillResult,
) -> None:
    from keeya_worker.runtime import ocr as ocr_runtime

    job_id = _ocr_job_id(database_url, source_file_id)
    # 中文注释：批量测试只 patch 单文件 worker 的 tool 调用，故意不接触 OCR checker、
    # 解析函数或 task store；这样可以证明批量层只是编排和汇总已有 invoice_ocr 结果。
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(ocr_runtime, "dispatch_tool_call", lambda *_args, **_kwargs: result)
        assert ocr_runtime.process_queued_ocr_job(job_id) is True


def _create_read_only_manifest(source_batch_id: str, file_ids: list[str]) -> None:
    # 中文注释：这个 helper 直接创建 parent manifest，但不创建 invoice_ocr job，
    # 用来验证 GET /ocr/batch 只能读快照，不能因为查询而补提交单文件 OCR。
    get_or_create_batch_context(
        company_id="company_demo",
        source_batch_id=source_batch_id,
        source_file_ids=tuple(file_ids),
        source_channel=SourceChannel.DESKTOP,
        initiator_id="user_finance_1",
    )


def _make_same_checksum(database_url: str, *, source_file_id: str, checksum: str) -> None:
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            update(source_files)
            .where(source_files.c.id == source_file_id)
            .values(checksum=checksum)
        )
    engine.dispose()


def test_post_batch_creates_generated_source_batch_id_and_job_ids(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_post_batch_creates_generated_source_batch_id_and_job_ids
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client, database_url = _setup_client(tmp_path, monkeypatch)

    response = client.post(
        "/ocr/batch",
        headers=_auth_headers(),
        json=_batch_payload(file_ids=["file_batch_01", "file_batch_02"]),
    )

    assert response.status_code == 202
    payload = response.json()
    assert payload["view"] == "desktop_full"
    assert payload["source_batch_id"].startswith("batch_ocr_")
    assert payload["batch_id"] == _parent_batch_job(database_url, payload["source_batch_id"])["id"]
    assert payload["batch_hash"] == _expected_batch_hash(["file_batch_01", "file_batch_02"])
    assert payload["status"] == "processing"
    assert payload["total_files"] == 2
    assert [item["file_id"] for item in payload["items"]] == [
        "file_batch_01",
        "file_batch_02",
    ]
    assert all(item["job_id"] for item in payload["items"])
    assert _count_jobs(database_url, "batch_attachment_process") == 1
    assert _count_jobs(database_url, "invoice_ocr") == 2


def test_post_batch_rejects_more_than_twenty_files_with_400(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_post_batch_rejects_more_than_twenty_files_with_400
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client, database_url = _setup_client(tmp_path, monkeypatch)

    response = client.post(
        "/ocr/batch",
        headers=_auth_headers(),
        json=_batch_payload(file_ids=[f"file_batch_{index:02d}" for index in range(1, 22)]),
    )

    assert response.status_code == 400
    assert response.json()["detail"]["reason_code"] == "BATCH_SIZE_EXCEEDED"
    assert _count_jobs(database_url, "batch_attachment_process") == 0
    assert _count_jobs(database_url, "invoice_ocr") == 0


def test_repeated_source_batch_id_reuses_jobs_and_conflicting_order_returns_409(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_repeated_source_batch_id_reuses_jobs_and_conflicting_order_returns_409
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client, database_url = _setup_client(tmp_path, monkeypatch)
    payload = _batch_payload(
        source_batch_id="batch_repeat",
        file_ids=["file_batch_01", "file_batch_02"],
    )

    first = client.post("/ocr/batch", headers=_auth_headers(), json=payload)
    repeat = client.post("/ocr/batch", headers=_auth_headers(), json=payload)
    conflict = client.post(
        "/ocr/batch",
        headers=_auth_headers(),
        json=_batch_payload(
            source_batch_id="batch_repeat",
            file_ids=["file_batch_02", "file_batch_01"],
        ),
    )

    assert first.status_code == 202
    assert repeat.status_code == 202
    assert repeat.json() == first.json()
    assert first.json()["batch_id"] == _parent_batch_job(database_url, "batch_repeat")["id"]
    assert first.json()["batch_hash"] == _expected_batch_hash(
        ["file_batch_01", "file_batch_02"]
    )
    assert _count_jobs(database_url, "batch_attachment_process") == 1
    assert _count_jobs(database_url, "invoice_ocr") == 2
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["reason_code"] == "CONFLICT_BATCH_SET"


def test_batch_reuses_existing_succeeded_invoice_job_for_same_checksum_source_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_batch_reuses_existing_succeeded_invoice_job_for_same_checksum_source_file
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client, database_url = _setup_client(tmp_path, monkeypatch)
    _make_same_checksum(
        database_url,
        source_file_id="file_batch_02",
        checksum="checksum-file-batch-01",
    )

    first = client.post(
        "/ocr/batch",
        headers=_auth_headers(),
        json=_batch_payload(source_batch_id="batch_checksum_seed", file_ids=["file_batch_01"]),
    )
    assert first.status_code == 202
    _process_ocr_job(
        database_url=database_url,
        source_file_id="file_batch_01",
        result=_build_parse_result(
            verification_status="PASS",
            required_action_type=None,
            checker_message="OCR confirmed",
        ),
    )
    existing_job_id = _ocr_job_id(database_url, "file_batch_01")

    reused = client.post(
        "/ocr/batch",
        headers=_auth_headers(),
        json=_batch_payload(source_batch_id="batch_checksum_reuse", file_ids=["file_batch_02"]),
    )

    assert reused.status_code == 202
    payload = reused.json()
    assert payload["auto_confirmed_count"] == 1
    assert payload["failed_count"] == 0
    assert payload["items"] == [
        {
            "file_id": "file_batch_02",
            "job_id": existing_job_id,
            "status": "confirmed",
            "next_action": None,
            "error_code": None,
            "failure_reason": None,
        }
    ]
    assert _count_jobs(database_url, "invoice_ocr") == 1


def test_completed_batch_counts_seventeen_confirmed_two_actions_and_one_failed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_completed_batch_counts_seventeen_confirmed_two_actions_and_one_failed
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client, database_url = _setup_client(tmp_path, monkeypatch)
    file_ids = [f"file_batch_{index:02d}" for index in range(1, 21)]
    submit = client.post(
        "/ocr/batch",
        headers=_auth_headers(),
        json=_batch_payload(source_batch_id="batch_17_2_1", file_ids=file_ids),
    )
    assert submit.status_code == 202

    for source_file_id in file_ids[:17]:
        _process_ocr_job(
            database_url=database_url,
            source_file_id=source_file_id,
            result=_build_parse_result(
                verification_status="PASS",
                required_action_type=None,
                checker_message="OCR confirmed",
            ),
        )
    for source_file_id in file_ids[17:19]:
        _process_ocr_job(
            database_url=database_url,
            source_file_id=source_file_id,
            result=_build_parse_result(
                verification_status="WARN",
                required_action_type="confirm_fields",
                checker_message="Finance review required",
                reason_codes=["legal_risk:siret_missing"],
            ),
        )
    _process_ocr_job(
        database_url=database_url,
        source_file_id=file_ids[19],
        result=_build_parse_result(
            verification_status="FAIL",
            required_action_type="mark_invalid",
            checker_message="Document is not a formal invoice",
            reason_codes=["non_formal_document"],
        ),
    )

    response = client.get("/ocr/batch/batch_17_2_1", headers=_auth_headers())

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "completed"
    assert payload["total_files"] == 20
    assert payload["auto_confirmed_count"] == 17
    assert payload["requires_user_action_count"] == 2
    assert payload["failed_count"] == 1
    failed_items = [item for item in payload["items"] if item["status"] == "failed"]
    assert failed_items == [
        {
            "file_id": "file_batch_20",
            "job_id": _ocr_job_id(database_url, "file_batch_20"),
            "status": "failed",
            "next_action": "mark_invalid",
            "error_code": "NON_FORMAL_DOCUMENT",
            "failure_reason": "OCR result failed verification",
        }
    ]


def test_succeeded_warn_without_required_action_is_confirmed_in_batch_views(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_succeeded_warn_without_required_action_is_confirmed_in_batch_views
    确认 finance 已确认后的 succeeded/WARN OCR 结果不会在批量视图里重新显示
    confirm_fields 待办。
    若失败通常说明批量聚合把 verification warning 和 action lifecycle 混用了。
    """
    from keeya_api.application import batch_attachment, batch_ocr
    from keeya_api.infra.batch_attachment_store import OcrJobSnapshot
    from keeya_domain import TaskState, VerificationStatus

    snapshot = OcrJobSnapshot(
        source_file_id="file_batch_01",
        job_id="job_warn_confirmed",
        task_state=TaskState.SUCCEEDED,
        verification_status=VerificationStatus.WARN,
        required_action_type=None,
        error_code=None,
    )

    # 中文注释：/ocr/batch GET 通过 batch_ocr 的只读投影刷新单文件
    # snapshot；finance 确认后仍保留 WARN，但 required_action_type 为空，
    # 因此批量视图必须显示为已处理，而不是重新生成 confirm_fields。
    assert batch_ocr._item_from_snapshot(
        source_file_id=snapshot.source_file_id,
        job_id=snapshot.job_id,
        task_state=snapshot.task_state,
        verification_status=snapshot.verification_status,
        required_action_type=snapshot.required_action_type,
        error_code=snapshot.error_code,
    ) == {
        "file_id": "file_batch_01",
        "job_id": "job_warn_confirmed",
        "status": "confirmed",
        "next_action": None,
        "error_code": None,
        "failure_reason": None,
    }

    # 中文注释：/ocr/batch POST 通过 batch_attachment 投影已有 OCR snapshot；
    # 同一状态在这条路径也必须是 confirmed，避免新建批次展示旧动作。
    assert batch_attachment._project_snapshot(snapshot) == {
        "file_id": "file_batch_01",
        "job_ref": "invoice_ocr:job_warn_confirmed",
        "status": "confirmed",
        "next_action": None,
        "error_code": None,
        "failure_reason": None,
    }


def test_desktop_filter_returns_abnormal_items_without_changing_counts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_desktop_filter_returns_abnormal_items_without_changing_counts
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client, database_url = _setup_client(tmp_path, monkeypatch)
    submit = client.post(
        "/ocr/batch",
        headers=_auth_headers(),
        json=_batch_payload(
            source_batch_id="batch_filter_abnormal",
            file_ids=["file_batch_01", "file_batch_02", "file_batch_03"],
        ),
    )
    assert submit.status_code == 202

    _process_ocr_job(
        database_url=database_url,
        source_file_id="file_batch_01",
        result=_build_parse_result(
            verification_status="PASS",
            required_action_type=None,
            checker_message="OCR confirmed",
        ),
    )
    _process_ocr_job(
        database_url=database_url,
        source_file_id="file_batch_02",
        result=_build_parse_result(
            verification_status="WARN",
            required_action_type="confirm_fields",
            checker_message="Finance review required",
            reason_codes=["legal_risk:siret_missing"],
        ),
    )
    _process_ocr_job(
        database_url=database_url,
        source_file_id="file_batch_03",
        result=_build_parse_result(
            verification_status="FAIL",
            required_action_type="mark_invalid",
            checker_message="Document is not a formal invoice",
            reason_codes=["non_formal_document"],
        ),
    )

    response = client.get(
        "/ocr/batch/batch_filter_abnormal",
        headers=_auth_headers(),
        params={"item_status": "abnormal"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["total_files"] == 3
    assert payload["auto_confirmed_count"] == 1
    assert payload["requires_user_action_count"] == 1
    assert payload["failed_count"] == 1
    assert [item["file_id"] for item in payload["items"]] == [
        "file_batch_02",
        "file_batch_03",
    ]


def test_employee_team_bot_gets_compact_personal_actions_without_full_items(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_employee_team_bot_gets_compact_personal_actions_without_full_items
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client, database_url = _setup_client(tmp_path, monkeypatch)
    submit = client.post(
        "/ocr/batch",
        headers=_auth_headers(),
        json=_batch_payload(
            source_batch_id="batch_team_compact",
            file_ids=["file_batch_02", "file_batch_03"],
        ),
    )
    assert submit.status_code == 202
    _process_ocr_job(
        database_url=database_url,
        source_file_id="file_batch_02",
        result=_build_parse_result(
            verification_status="WARN",
            required_action_type="upload_missing_file",
            checker_message="Employee supplement required",
            reason_codes=["core_field_missing"],
        ),
    )
    _process_ocr_job(
        database_url=database_url,
        source_file_id="file_batch_03",
        result=_build_parse_result(
            verification_status="FAIL",
            required_action_type="mark_invalid",
            checker_message="Finance-only failed file",
            reason_codes=["non_formal_document"],
        ),
    )

    response = client.get(
        "/ocr/batch/batch_team_compact",
        headers=_auth_headers(
            actor_id="user_employee_1",
            role="employee",
            channel="team_bot",
        ),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["view"] == "team_bot_compact"
    assert "items" not in payload
    assert "failure_reason" not in str(payload)
    assert len(payload["summary_messages"]) <= 3
    assert payload["personal_actions"] == [
        {
            "file_id": "file_batch_02",
            "job_id": _ocr_job_id(database_url, "file_batch_02"),
            "next_action": "upload_missing_file",
            "error_code": None,
        }
    ]


def test_get_batch_summary_is_read_only_and_does_not_create_ocr_jobs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_get_batch_summary_is_read_only_and_does_not_create_ocr_jobs
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client, database_url = _setup_client(tmp_path, monkeypatch)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    _create_read_only_manifest("batch_read_only", ["file_batch_01"])
    parent = _parent_batch_job(database_url, "batch_read_only")
    parent_before = dict(parent)
    manifest_before = _parent_manifest_rows(database_url, str(parent["id"]))
    notifications_before = _count_parent_notifications(database_url, str(parent["id"]))

    response = client.get("/ocr/batch/batch_read_only", headers=_auth_headers())

    assert response.status_code == 200
    assert response.json()["items"] == [
        {
            "file_id": "file_batch_01",
            "job_id": None,
            "status": "processing",
            "next_action": None,
            "error_code": None,
            "failure_reason": None,
        }
    ]
    assert _count_jobs(database_url, "batch_attachment_process") == 1
    assert _count_jobs(database_url, "invoice_ocr") == 0
    parent_after = _parent_batch_job(database_url, "batch_read_only")
    manifest_after = _parent_manifest_rows(database_url, str(parent["id"]))
    notifications_after = _count_parent_notifications(database_url, str(parent["id"]))
    assert parent_after["task_state"] == parent_before["task_state"]
    assert parent_after["verification_status"] == parent_before["verification_status"]
    assert parent_after["current_job_item_id"] == parent_before["current_job_item_id"]
    assert [
        (row["id"], row["task_state"], row["last_error"]) for row in manifest_after
    ] == [
        (row["id"], row["task_state"], row["last_error"]) for row in manifest_before
    ]
    assert notifications_after == notifications_before == (0, 0)


def test_batch_ocr_runtime_uses_sixty_second_deadline() -> None:
    """
    测试说明：
    测试场景标识：
    test_batch_ocr_runtime_uses_sixty_second_deadline
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime.batch_ocr import BATCH_OCR_TIMEOUT_SECONDS

    assert BATCH_OCR_TIMEOUT_SECONDS == 60


def test_batch_ocr_runtime_stops_dispatching_when_deadline_is_reached(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_batch_ocr_runtime_stops_dispatching_when_deadline_is_reached
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime import batch_ocr

    calls: list[str] = []
    perf_values = iter([0.0, 0.0, 60.0])

    monkeypatch.setattr(batch_ocr, "perf_counter", lambda: next(perf_values))
    monkeypatch.setattr(
        batch_ocr,
        "process_queued_ocr_job",
        lambda job_id: calls.append(job_id) is None or True,
    )

    result = batch_ocr.process_batch_ocr_jobs(["job_1", "job_2"], timeout_seconds=60)

    assert result.processed_count == 1
    assert result.timed_out is True
    assert calls == ["job_1"]


def test_batch_attachment_runtime_timeout_returns_partial_processed_without_new_task_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_batch_attachment_runtime_timeout_returns_partial_processed_without_new_task_state
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client, database_url = _setup_client(tmp_path, monkeypatch)
    submit = client.post(
        "/ocr/batch",
        headers=_auth_headers(),
        json=_batch_payload(
            source_batch_id="batch_timeout_runtime",
            file_ids=["file_batch_01", "file_batch_02"],
        ),
    )
    assert submit.status_code == 202
    parent_job_id = submit.json()["batch_id"]

    from keeya_worker.runtime.batch_attachment import BatchAttachmentRuntime

    calls: list[str] = []
    timer_values = iter([0.0, 0.0, 60.0])
    runtime = BatchAttachmentRuntime(
        child_executor=lambda job_id: calls.append(job_id) is None or True,
        timer=lambda: next(timer_values),
    )

    result = runtime.process(parent_job_id)

    assert result is not None
    assert result.outcome == "partial_processed"
    assert result.processed_count == 1
    parent = _parent_batch_job(database_url, "batch_timeout_runtime")
    assert parent["task_state"] == "running"
    assert parent["timeout_reason"] == "batch_partial_processed_timeout"
    manifest_states = {
        str(row["task_state"]) for row in _parent_manifest_rows(database_url, parent_job_id)
    }
    assert manifest_states <= {
        "pending",
        "queued",
        "running",
        "requires_user_action",
        "succeeded",
        "failed",
        "cancelled",
        "expired",
    }
    assert "partial_processed" not in manifest_states
    assert len(calls) == 1


def test_batch_attachment_runtime_sends_parent_summary_notification_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_batch_attachment_runtime_sends_parent_summary_notification_once
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client, database_url = _setup_client(tmp_path, monkeypatch)
    submit = client.post(
        "/ocr/batch",
        headers=_auth_headers(),
        json=_batch_payload(
            source_batch_id="batch_terminal_notification",
            file_ids=["file_batch_01", "file_batch_02"],
        ),
    )
    assert submit.status_code == 202
    parent_job_id = submit.json()["batch_id"]
    assert _count_parent_notifications(database_url, parent_job_id) == (0, 0)
    for source_file_id in ["file_batch_01", "file_batch_02"]:
        _process_ocr_job(
            database_url=database_url,
            source_file_id=source_file_id,
            result=_build_parse_result(
                verification_status="PASS",
                required_action_type=None,
                checker_message="OCR confirmed",
            ),
        )

    from keeya_worker.runtime.batch_attachment import BatchAttachmentRuntime

    runtime = BatchAttachmentRuntime()
    first = runtime.process(parent_job_id)
    second = runtime.process(parent_job_id)

    assert first is not None
    assert first.outcome == "succeeded"
    assert second is None
    assert _count_parent_notifications(database_url, parent_job_id) == (1, 1)
    notification = _parent_notifications(database_url, parent_job_id)[0]
    assert notification["event_type"] == "completed"
    assert notification["message_version"] == 1
    assert notification["dedupe_key"].startswith(f"{parent_job_id}:completed:")
