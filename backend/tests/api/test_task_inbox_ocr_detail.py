from __future__ import annotations

import logging

from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from keeya_api.infra.ocr_invoice_record_store import ocr_invoice_records
from migrations.schema import job_check_results
from tests.api import task_inbox_test_utils as inbox_utils

PAST = inbox_utils.PAST
_auth_headers = inbox_utils.auth_headers
_env_database_url = inbox_utils.env_database_url
_insert_current_item = inbox_utils.insert_current_item
_insert_job = inbox_utils.insert_job
_insert_notification = inbox_utils.insert_notification
_insert_work_item = inbox_utils.insert_work_item

inbox_client = inbox_utils.inbox_client


def test_ocr_task_detail_projects_normalized_candidate_fields(
    inbox_client: TestClient,
    monkeypatch,
) -> None:
    """
    测试说明：
    Task Detail 是 Pending 处理入口，不能只展示 job/work_item 通用字段。
    OCR `confirm_fields` 场景必须把 normalized values 作为“待确认候选值”
    暴露给前端，同时保留 reason_codes；这些值仍不是 confirmed_fields。
    """
    database_url = _env_database_url(monkeypatch)
    _insert_current_item(
        database_url,
        item_id="item-ocr-candidate",
        job_id="job-ocr-candidate",
        action_token="token-ocr-candidate",
    )
    _insert_job(
        database_url,
        job_id="job-ocr-candidate",
        initiator_id="user_owner_1",
        required_actor_role="finance",
        required_actor_ref="user_owner_1",
        current_job_item_id="item-ocr-candidate",
        business_ref_type="source_file",
        business_ref_id="file-ocr-candidate",
    )
    _insert_work_item(
        database_url,
        work_item_id="wi-ocr-candidate",
        job_id="job-ocr-candidate",
        object_type="invoice",
        object_id="invoice-ocr-candidate",
        assignee_user_id="user_owner_1",
        assignee_role="finance",
        summary="Confirm OCR candidate fields",
    )
    _insert_notification(
        database_url,
        notification_id="notif-ocr-candidate",
        job_id="job-ocr-candidate",
        recipient_id="user_owner_1",
        channel="desktop",
        summary="Confirm OCR candidate fields",
    )
    engine = create_engine(database_url)
    with engine.begin() as connection:
        ocr_invoice_records.metadata.create_all(bind=connection, checkfirst=True)
        connection.execute(
            ocr_invoice_records.insert().values(
                id="ocr-record-candidate",
                company_id="company_demo",
                invoice_id="invoice-ocr-candidate",
                source_file_id="file-ocr-candidate",
                job_id="job-ocr-candidate",
                raw_values_json={"supplier_name": "raw supplier"},
                normalized_values_json={
                    "supplier_name": "WeWork India Management Private Limited",
                    "supplier_tva_no": "06AADCH8710J1ZK",
                    "invoice_number": "2022041483393",
                    "invoice_date": "2022-04-14",
                    "amount_ht": 4590.0,
                    "tva_rate": 18.0,
                    "tva_amount": 826.2,
                    "amount_ttc": 5416.2,
                    "currency": "INR",
                    "document_type": "invoice",
                    "parsing_notes": "GST invoice requires finance confirmation.",
                },
                confirmed_fields_json=None,
                created_at=PAST,
                updated_at=PAST,
            )
        )
        connection.execute(
            job_check_results.insert().values(
                id="check-ocr-candidate",
                job_id="job-ocr-candidate",
                checker_name="invoice_parse_checker",
                status="WARN",
                reason_code="LEGAL_ELEMENT_RISK",
                summary="Legal elements require review",
                details_json={
                    "source_file_id": "file-ocr-candidate",
                    "blocker_surface": "checker",
                    "reason_codes": ["LEGAL_ELEMENT_RISK", "TVA_RATE_OUT_OF_RANGE"],
                    "reason_message": "Legal elements require review",
                },
                checked_version=1,
                rule_version="test",
                checked_at=PAST,
                created_at=PAST,
            )
        )
    engine.dispose()

    response = inbox_client.get(
        "/tasks/inbox/job-ocr-candidate?ref_type=job&surface=desktop",
        headers=_auth_headers(
            actor_id="user_owner_1",
            role="owner",
            channel="desktop",
        ),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["action_state"] == "actionable"
    assert payload["ocr_candidate"]["source"] == "normalized_value"
    assert payload["ocr_candidate"]["confirmation_status"] == "candidate"
    assert payload["ocr_candidate"]["confirmed_fields_present"] is False
    assert payload["ocr_candidate"]["reason_codes"] == [
        "LEGAL_ELEMENT_RISK",
        "TVA_RATE_OUT_OF_RANGE",
    ]
    fields_by_key = {
        field["key"]: field for field in payload["ocr_candidate"]["fields"]
    }
    assert fields_by_key["supplier_name"]["value"] == "WeWork India Management Private Limited"
    assert fields_by_key["supplier_tva_no"]["label"] == "Supplier tax ID"
    assert fields_by_key["invoice_number"]["value"] == "2022041483393"
    assert fields_by_key["amount_ht"]["label"] == "Amount excl. tax"
    assert fields_by_key["tva_rate"]["label"] == "Tax rate"
    assert fields_by_key["tva_amount"]["label"] == "Tax amount"
    assert fields_by_key["amount_ttc"]["label"] == "Amount incl. tax"
    assert fields_by_key["amount_ttc"]["value"] == 5416.2
    assert fields_by_key["parsing_notes"]["value"] == "GST invoice requires finance confirmation."


def test_ocr_task_detail_projects_confirmed_status_for_completed_task(
    inbox_client: TestClient,
    monkeypatch,
) -> None:
    """
    测试说明：
    已完成的 OCR confirm_fields 任务重新打开时，详情页必须由后端 confirmed_fields
    数据驱动为 confirmed/readonly，而不是继续显示候选待确认态。
    """
    database_url = _env_database_url(monkeypatch)
    _insert_current_item(
        database_url,
        item_id="item-ocr-confirmed",
        job_id="job-ocr-confirmed",
        action_token=None,
        blocked_action_type=None,
        task_state="succeeded",
    )
    _insert_job(
        database_url,
        job_id="job-ocr-confirmed",
        initiator_id="user_owner_1",
        required_actor_role=None,
        required_actor_ref=None,
        current_job_item_id="item-ocr-confirmed",
        business_ref_type="source_file",
        business_ref_id="file-ocr-confirmed",
        task_state="succeeded",
        verification_status="WARN",
    )
    _insert_work_item(
        database_url,
        work_item_id="wi-ocr-confirmed",
        job_id="job-ocr-confirmed",
        object_type="invoice",
        object_id="invoice-ocr-confirmed",
        assignee_user_id="user_owner_1",
        assignee_role="finance",
        summary="OCR confirmation completed",
        closed_at=PAST,
    )
    _insert_notification(
        database_url,
        notification_id="notif-ocr-confirmed",
        job_id="job-ocr-confirmed",
        recipient_id="user_owner_1",
        channel="desktop",
        event_type="completed_with_warning",
        task_state="succeeded",
        next_action=None,
        summary="invoice OCR confirmation completed",
    )
    engine = create_engine(database_url)
    with engine.begin() as connection:
        ocr_invoice_records.metadata.create_all(bind=connection, checkfirst=True)
        connection.execute(
            ocr_invoice_records.insert().values(
                id="ocr-record-confirmed",
                company_id="company_demo",
                invoice_id="invoice-ocr-confirmed",
                source_file_id="file-ocr-confirmed",
                job_id="job-ocr-confirmed",
                raw_values_json={"supplier_name": "raw supplier"},
                normalized_values_json={
                    "supplier_name": "WeWork India Management Private Limited",
                    "amount_ttc": 5416.2,
                    "currency": "INR",
                },
                confirmed_fields_json={
                    "supplier_name": "WeWork India Management Private Limited",
                    "amount_ttc": 5416.2,
                    "currency": "INR",
                },
                created_at=PAST,
                updated_at=PAST,
            )
        )
    engine.dispose()

    response = inbox_client.get(
        "/tasks/inbox/job-ocr-confirmed?ref_type=job&surface=desktop",
        headers=_auth_headers(
            actor_id="user_owner_1",
            role="owner",
            channel="desktop",
        ),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["job_state"] == "succeeded"
    assert payload["action_state"] == "readonly"
    assert payload["ocr_candidate"]["confirmation_status"] == "confirmed"
    assert payload["ocr_candidate"]["confirmed_fields_present"] is True


def test_ocr_inbox_list_batches_invoice_record_lookup(
    inbox_client: TestClient,
    monkeypatch,
    caplog,
) -> None:
    """
    测试说明：
    Pending 列表一次会渲染多条 OCR 待办，必须批量读取 OCR side table。
    如果每条 item 都单独查询 `ocr_invoice_records`，真实列表会出现明显 N+1 SQL。
    """

    database_url = _env_database_url(monkeypatch)
    for index in range(2):
        job_id = f"job-ocr-batch-{index}"
        source_file_id = f"file-ocr-batch-{index}"
        _insert_current_item(
            database_url,
            item_id=f"item-ocr-batch-{index}",
            job_id=job_id,
            action_token=f"token-ocr-batch-{index}",
        )
        _insert_job(
            database_url,
            job_id=job_id,
            initiator_id="user_finance_1",
            required_actor_role="finance",
            required_actor_ref="user_finance_1",
            current_job_item_id=f"item-ocr-batch-{index}",
            business_ref_type="source_file",
            business_ref_id=source_file_id,
        )
        _insert_work_item(
            database_url,
            work_item_id=f"wi-ocr-batch-{index}",
            job_id=job_id,
            object_type="invoice",
            object_id=f"invoice-ocr-batch-{index}",
            assignee_user_id="user_finance_1",
            assignee_role="finance",
            summary=f"Confirm OCR candidate {index}",
        )
        _insert_notification(
            database_url,
            notification_id=f"notif-ocr-batch-{index}",
            job_id=job_id,
            recipient_id="user_finance_1",
            channel="desktop",
            summary=f"Confirm OCR candidate {index}",
        )

    engine = create_engine(database_url)
    with engine.begin() as connection:
        ocr_invoice_records.metadata.create_all(bind=connection, checkfirst=True)
        for index in range(2):
            job_id = f"job-ocr-batch-{index}"
            source_file_id = f"file-ocr-batch-{index}"
            connection.execute(
                ocr_invoice_records.insert().values(
                    id=f"ocr-record-batch-{index}",
                    company_id="company_demo",
                    invoice_id=f"invoice-ocr-batch-{index}",
                    source_file_id=source_file_id,
                    job_id=job_id,
                    raw_values_json={"supplier_name": f"raw supplier {index}"},
                    normalized_values_json={
                        "supplier_name": f"Batch Supplier {index}",
                        "amount_ttc": 100 + index,
                    },
                    confirmed_fields_json=None,
                    created_at=PAST,
                    updated_at=PAST,
                )
            )
    engine.dispose()
    caplog.set_level(logging.DEBUG, logger="keeya_api.infra.sql_debug_logging")

    response = inbox_client.get(
        "/tasks/inbox?surface=desktop&page=1&page_size=10",
        headers=_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
    )

    assert response.status_code == 200
    payload = response.json()
    assert [item["job_id"] for item in payload["items"]] == [
        "job-ocr-batch-0",
        "job-ocr-batch-1",
    ]
    assert payload["items"][0]["ocr_candidate"]["fields"][0]["value"] == "Batch Supplier 0"
    assert payload["items"][1]["ocr_candidate"]["fields"][0]["value"] == "Batch Supplier 1"
    # AI 编辑注释：这里直接检查 SQL 日志数量，守护列表页不会随着 OCR 待办数量
    # 增长而一条条查 `ocr_invoice_records`。
    ocr_record_query_count = sum(
        1
        for record in caplog.records
        if record.name == "keeya_api.infra.sql_debug_logging"
        and "FROM ocr_invoice_records" in record.getMessage()
    )
    assert ocr_record_query_count == 1
