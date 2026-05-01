from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from keeya_api.constants.posting import SUPPORTED_APPROVAL_POSTING_LINK_TICKET_TYPES
from keeya_api.infra import posting_store
from keeya_api.utils.posting import build_stable_object_id


def _create_legacy_posting_schema(database_path: Path) -> str:
    """构造一套接近真实 PostgreSQL 的 legacy posting 表结构。

    中文注释：
    这个测试不依赖当前 `migrations.schema`，而是手工创建“bigint 主键 + *_eur 列名”的
    旧 runtime posting 结构，用来验证 store 兼容层是否真的能把字符串业务键、安全金额和
    period/batch/journal 这些写入统一映射过去。
    这样即使 sqlite 单元测试本身不会像 PostgreSQL 一样严格报 datatype mismatch，
    我们仍然能通过真实列名与 `typeof(...)` 断言把兼容行为锁住。
    """

    database_url = f"sqlite:///{database_path}"
    engine = create_engine(database_url, future=True)
    statements = [
        """
        CREATE TABLE accounting_periods (
            period_id INTEGER PRIMARY KEY,
            company_id TEXT NOT NULL,
            fiscal_year INTEGER NOT NULL,
            period_key TEXT NOT NULL,
            period_from DATE NOT NULL,
            period_to DATE NOT NULL,
            status TEXT NOT NULL,
            lock_version INTEGER NOT NULL,
            closed_at TIMESTAMP NULL,
            created_at TIMESTAMP NOT NULL,
            updated_at TIMESTAMP NOT NULL
        )
        """,
        """
        CREATE TABLE accounting_events (
            event_id INTEGER PRIMARY KEY,
            company_id TEXT NOT NULL,
            period_id INTEGER NULL,
            event_type TEXT NOT NULL,
            source_type TEXT NOT NULL CHECK (
                source_type IN (
                    'approval_ticket',
                    'approval_voucher',
                    'bank_transaction',
                    'allocation_group',
                    'manual_adjustment',
                    'close_run'
                )
            ),
            source_id TEXT NOT NULL,
            source_version INTEGER NOT NULL,
            scenario_code TEXT NOT NULL,
            accounting_date DATE NOT NULL,
            amount_eur NUMERIC(18, 2) NOT NULL,
            currency TEXT NOT NULL,
            idempotency_key VARCHAR(128) NOT NULL,
            status TEXT NOT NULL,
            posted_batch_id INTEGER NULL,
            payload_json JSON NOT NULL,
            created_by TEXT NOT NULL,
            created_at TIMESTAMP NOT NULL,
            updated_at TIMESTAMP NOT NULL,
            amount_minor NUMERIC(18, 2) NULL
        )
        """,
        """
        CREATE TABLE approval_posting_links (
            link_id INTEGER PRIMARY KEY,
            company_id TEXT NOT NULL,
            ticket_id INTEGER NOT NULL,
            ticket_type TEXT NOT NULL CHECK (
                ticket_type IN (
                    'expense',
                    'external_service_purchase',
                    'vendor_payment',
                    'reimbursement',
                    'customer_collection',
                    'revenue'
                )
            ),
            allocation_group_id TEXT NULL,
            posting_status TEXT NOT NULL,
            posting_refs_json JSON NOT NULL,
            last_posted_at TIMESTAMP NULL,
            notes TEXT NULL,
            created_at TIMESTAMP NOT NULL,
            updated_at TIMESTAMP NOT NULL,
            payment_export_batch_no TEXT NULL
        )
        """,
        """
        CREATE TABLE posting_batches (
            batch_id INTEGER PRIMARY KEY,
            company_id TEXT NOT NULL,
            period_id INTEGER NOT NULL,
            batch_code TEXT NOT NULL,
            trigger_mode TEXT NOT NULL,
            source_event_ids JSON NOT NULL,
            template_codes JSON NOT NULL,
            status TEXT NOT NULL,
            posted_at TIMESTAMP NULL,
            error_code TEXT NULL,
            error_message TEXT NULL,
            created_by TEXT NOT NULL,
            created_at TIMESTAMP NOT NULL,
            updated_at TIMESTAMP NOT NULL
        )
        """,
        """
        CREATE TABLE posting_rule_templates (
            template_id INTEGER PRIMARY KEY,
            company_id TEXT NOT NULL,
            template_code TEXT NOT NULL,
            event_type TEXT NOT NULL,
            scenario_code TEXT NOT NULL,
            entry_mode TEXT NOT NULL,
            line_matrix_json JSON NOT NULL,
            dimension_policy_json JSON NOT NULL,
            active_version INTEGER NOT NULL,
            is_active BOOLEAN NOT NULL,
            created_at TIMESTAMP NOT NULL,
            updated_at TIMESTAMP NOT NULL
        )
        """,
        """
        CREATE TABLE journal_entries (
            entry_id INTEGER PRIMARY KEY,
            company_id TEXT NOT NULL,
            batch_id INTEGER NOT NULL,
            source_event_id INTEGER NOT NULL,
            entry_no TEXT NOT NULL,
            entry_date DATE NOT NULL,
            entry_type TEXT NOT NULL,
            status TEXT NOT NULL,
            currency TEXT NOT NULL,
            description TEXT NULL,
            reversal_of_entry_id INTEGER NULL,
            total_debit_eur NUMERIC(18, 2) NOT NULL,
            total_credit_eur NUMERIC(18, 2) NOT NULL,
            is_balanced BOOLEAN NOT NULL,
            posted_at TIMESTAMP NULL,
            created_at TIMESTAMP NOT NULL,
            updated_at TIMESTAMP NOT NULL
        )
        """,
        """
        CREATE TABLE journal_lines (
            line_id INTEGER PRIMARY KEY,
            entry_id INTEGER NOT NULL,
            line_no INTEGER NOT NULL,
            pcg_code TEXT NOT NULL,
            debit_amount_eur NUMERIC(18, 2) NOT NULL,
            credit_amount_eur NUMERIC(18, 2) NOT NULL,
            description TEXT NULL,
            counterparty_type TEXT NULL,
            counterparty_id INTEGER NULL,
            ticket_id INTEGER NULL,
            invoice_id INTEGER NULL,
            bank_transaction_id INTEGER NULL,
            allocation_group_id TEXT NULL,
            created_at TIMESTAMP NOT NULL
        )
        """,
        """
        CREATE TABLE ledger_account_balances (
            balance_id INTEGER PRIMARY KEY,
            company_id TEXT NOT NULL,
            fiscal_year INTEGER NOT NULL,
            period_key TEXT NOT NULL,
            pcg_code TEXT NOT NULL,
            opening_debit_eur NUMERIC(18, 2) NOT NULL,
            opening_credit_eur NUMERIC(18, 2) NOT NULL,
            period_debit_eur NUMERIC(18, 2) NOT NULL,
            period_credit_eur NUMERIC(18, 2) NOT NULL,
            closing_debit_eur NUMERIC(18, 2) NOT NULL,
            closing_credit_eur NUMERIC(18, 2) NOT NULL,
            source_close_run_id INTEGER NULL,
            updated_at TIMESTAMP NOT NULL
        )
        """,
    ]
    with engine.begin() as connection:
        for statement in statements:
            connection.exec_driver_sql(statement)
    engine.dispose()
    return database_url


def test_posting_store_adapts_legacy_bigint_runtime_schema(tmp_path: Path) -> None:
    """
    测试说明：
    测试场景标识：
    test_posting_store_adapts_legacy_bigint_runtime_schema
    当 posting runtime 仍然是 legacy bigint/eur 结构时，store 兼容层必须把
    字符串业务 ID、minor 金额、period/batch/journal 主键全部稳定映射过去，
    同时对 application 层继续回显 canonical 口径。
    """

    database_url = _create_legacy_posting_schema(tmp_path / "posting_legacy_compat.db")
    engine = create_engine(database_url, future=True)
    now = datetime(2026, 4, 23, 10, 0, tzinfo=UTC)
    idempotency_key = "recognition:company_demo:approval_dbg_vendor_ready_1:expense_recognition:1"
    event_id = build_stable_object_id("aevt_", idempotency_key)

    with engine.begin() as connection:
        period_row = posting_store.upsert_accounting_period(
            connection,
            period_id="period_company_demo_2026-04",
            values={
                "company_id": "company_demo",
                "fiscal_year": 2026,
                "period_key": "2026-04",
                "status": "open",
                "lock_version": 0,
                "created_at": now,
                "updated_at": now,
            },
        )
        assert str(period_row["id"]).startswith("period_")

        event_row = posting_store.insert_accounting_event(
            connection,
            values={
                "event_id": event_id,
                "company_id": "company_demo",
                "event_type": "expense_recognition",
                "source_type": "approval_ticket",
                "source_id": "approval_dbg_vendor_ready_1",
                "source_version": 1,
                "scenario_code": "default",
                "accounting_date": now,
                "amount_minor": 12050,
                "currency": "EUR",
                "idempotency_key": idempotency_key,
                "status": "drafted",
                "payload_json": {
                    "ticket_id": "approval_dbg_vendor_ready_1",
                    "transaction_id": "txn_dbg_vendor_ready_1",
                    "template_code": "tpl_expense_recognition_v1",
                },
                "created_by": "user_finance_debug",
                "created_at": now,
                "updated_at": now,
            },
        )
        assert event_row["event_id"] == event_id
        assert event_row["source_id"] == "approval_dbg_vendor_ready_1"

        long_idempotency_key = (
            "settlement:company_demo:allocation-group:approval_dbg_vendor_ready_1:"
            "supplier_settlement:approval_dbg_vendor_ready_1:txn_dbg_vendor_ready_1"
        )
        long_event_row = posting_store.insert_accounting_event(
            connection,
            values={
                "event_id": build_stable_object_id("aevt_", long_idempotency_key),
                "company_id": "company_demo",
                "event_type": "supplier_settlement",
                "source_type": "allocation_group",
                "source_id": "allocation-group-vendor-1",
                "source_version": 2,
                "scenario_code": "default",
                "accounting_date": now,
                "amount_minor": 12050,
                "currency": "EUR",
                "idempotency_key": long_idempotency_key,
                "status": "drafted",
                "payload_json": {
                    "ticket_id": "approval_dbg_vendor_ready_1",
                    "transaction_id": "txn_dbg_vendor_ready_1",
                    "allocation_group_id": "allocation-group-vendor-1",
                    "template_code": "tpl_expense_recognition_v1",
                },
                "created_by": "user_finance_debug",
                "created_at": now,
                "updated_at": now,
            },
        )
        assert (
            posting_store.get_accounting_event_by_idempotency_key(
                connection,
                idempotency_key=long_idempotency_key,
            )["event_id"]
            == long_event_row["event_id"]
        )
        assert long_event_row["source_id"] == "allocation-group-vendor-1"
        stored_long_key_length = connection.execute(
            text(
                """
                SELECT length(idempotency_key)
                FROM accounting_events
                WHERE source_version = 2
                LIMIT 1
                """
            )
        ).scalar_one()
        assert stored_long_key_length <= 128

        connection.exec_driver_sql(
            """
            INSERT INTO posting_rule_templates (
                template_id, company_id, template_code, event_type, scenario_code,
                entry_mode, line_matrix_json, dimension_policy_json,
                active_version, is_active, created_at, updated_at
            ) VALUES (
                1, 'company_demo', 'tpl_expense_recognition_v1',
                'expense_recognition', 'default',
                'recognition',
                '[{"line_no":1,"side":"debit","pcg_selector":"626"},'
                || '{"line_no":2,"side":"credit","pcg_selector":"401"}]',
                '{}', 1, 1, ?, ?
            )
            """,
            (now, now),
        )
        template_row = posting_store.get_posting_rule_template(
            connection,
            company_id="company_demo",
            template_code="tpl_expense_recognition_v1",
        )
        assert template_row is not None
        assert template_row["template_code"] == "tpl_expense_recognition_v1"

        posting_link_row = posting_store.upsert_posting_link(
            connection,
            link_id="plink_company_demo_vendor_1",
            values={
                "company_id": "company_demo",
                "ticket_id": "approval_dbg_vendor_ready_1",
                "ticket_type": "vendor_payment",
                "allocation_group_id": "allocation-group-vendor-1",
                "posting_status": "pending_posting",
                "posting_refs_json": {"recognition_event_ids": [event_row["event_id"]]},
                "payment_export_batch_no": "export-batch-1",
                "created_at": now,
                "updated_at": now,
            },
        )
        assert posting_link_row["ticket_id"] == "approval_dbg_vendor_ready_1"
        assert posting_link_row["ticket_type"] == "vendor_payment"
        assert str(posting_link_row["id"]).startswith("plink_")

        batch_row = posting_store.insert_posting_batch(
            connection,
            values={
                "id": "pbatch_company_demo_1",
                "company_id": "company_demo",
                "period_id": period_row["id"],
                "batch_code": "pbatch_company_demo_1",
                "trigger_mode": "manual",
                "status": "posted",
                "source_event_ids_json": [event_row["event_id"]],
                "template_codes_json": ["tpl_expense_recognition_v1"],
                "created_by": "user_finance_debug",
                "created_at": now,
                "updated_at": now,
            },
        )
        assert batch_row["id"] == "pbatch_company_demo_1"

        entry_id = build_stable_object_id("jentry_", str(event_row["event_id"]))
        entry_row = posting_store.insert_journal_entry(
            connection,
            values={
                "id": entry_id,
                "company_id": "company_demo",
                "source_event_id": event_row["event_id"],
                "posting_batch_id": batch_row["id"],
                "entry_no": "JE-20260423-DEBUG01",
                "entry_date": now,
                "entry_type": "recognition",
                "status": "posted",
                "currency": "EUR",
                "description": "expense_recognition:Orange Business",
                "reversal_of_entry_id": None,
                "total_debit_minor": 12050,
                "total_credit_minor": 12050,
                "is_balanced": True,
                "posted_at": now,
                "created_at": now,
                "updated_at": now,
            },
        )
        assert entry_row["source_event_id"] == event_row["event_id"]
        assert str(entry_row["id"]).startswith("jentry_")

        line_rows = posting_store.insert_journal_lines(
            connection,
            values=[
                {
                    "id": "jline_event_debug_vendor_1_1",
                    "entry_id": entry_row["id"],
                    "line_no": 1,
                    "pcg_code": "626",
                    "debit_amount_minor": 12050,
                    "credit_amount_minor": 0,
                    "description": "626:Orange Business",
                    "counterparty_type": "supplier",
                    "counterparty_id": "approval_dbg_vendor_ready_1",
                    "ticket_id": "approval_dbg_vendor_ready_1",
                    "invoice_id": None,
                    "bank_transaction_id": "txn_dbg_vendor_ready_1",
                    "allocation_group_id": "allocation-group-vendor-1",
                    "created_at": now,
                },
                {
                    "id": "jline_event_debug_vendor_1_2",
                    "entry_id": entry_row["id"],
                    "line_no": 2,
                    "pcg_code": "401",
                    "debit_amount_minor": 0,
                    "credit_amount_minor": 12050,
                    "description": "401:Orange Business",
                    "counterparty_type": "supplier",
                    "counterparty_id": "approval_dbg_vendor_ready_1",
                    "ticket_id": "approval_dbg_vendor_ready_1",
                    "invoice_id": None,
                    "bank_transaction_id": "txn_dbg_vendor_ready_1",
                    "allocation_group_id": "allocation-group-vendor-1",
                    "created_at": now,
                },
            ],
        )
        assert [row["entry_id"] for row in line_rows] == [entry_row["id"], entry_row["id"]]
        assert [row["debit_amount_minor"] for row in line_rows] == [12050, 0]

        balance_row = posting_store.upsert_ledger_balance(
            connection,
            balance_id="lbal_company_demo_2026-04_626",
            values={
                "company_id": "company_demo",
                "fiscal_year": 2026,
                "period_key": "2026-04",
                "pcg_code": "626",
                "opening_debit_minor": 0,
                "opening_credit_minor": 0,
                "period_debit_minor": 12050,
                "period_credit_minor": 0,
                "closing_debit_minor": 12050,
                "closing_credit_minor": 0,
                "updated_at": now,
            },
        )
        assert balance_row["period_debit_minor"] == 12050

        detail_row, detail_lines = posting_store.list_journal_entry_rows(
            connection,
            company_id="company_demo",
            entry_id=entry_row["id"],
        )
        assert detail_row is not None
        assert detail_row["source_event_id"] == event_row["event_id"]
        assert [line["id"] for line in detail_lines] == [line_rows[0]["id"], line_rows[1]["id"]]

        stored_scalars = connection.execute(
            text(
                """
                SELECT
                    typeof(event_id) AS event_id_type,
                    typeof(source_id) AS source_id_type,
                    amount_eur,
                    period_id,
                    (SELECT typeof(link_id) FROM approval_posting_links LIMIT 1) AS link_id_type,
                    (SELECT typeof(entry_id) FROM journal_entries LIMIT 1) AS entry_id_type,
                    (
                        SELECT typeof(line_id)
                        FROM journal_lines
                        ORDER BY line_id ASC
                        LIMIT 1
                    ) AS line_id_type,
                    (
                        SELECT typeof(balance_id)
                        FROM ledger_account_balances
                        LIMIT 1
                    ) AS balance_id_type
                FROM accounting_events
                LIMIT 1
                """
            )
        ).mappings().one()
        assert stored_scalars["event_id_type"] == "integer"
        assert stored_scalars["source_id_type"] == "text"
        assert stored_scalars["link_id_type"] == "integer"
        assert stored_scalars["entry_id_type"] == "integer"
        assert stored_scalars["line_id_type"] == "integer"
        assert stored_scalars["balance_id_type"] == "integer"
        assert str(stored_scalars["amount_eur"]) == "120.5"
        assert stored_scalars["period_id"] is not None


def test_legacy_bigint_journal_entry_reuses_parent_event_id_for_shortened_key(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    legacy_bigint_long_idempotency_event_fk
    legacy PostgreSQL 里 `accounting_events.event_id` 与 `journal_entries.source_event_id`
    都是 bigint 外键口径；当 settlement 幂等键超过旧库 `VARCHAR(128)` 后，store 会把
    `idempotency_key` 压缩存储。这个测试守住一个关键不变量：后续凭证头写入时不能根据
    压缩后的 canonical event_id 再算一套 bigint，而必须复用父表已经存在的真实 event_id。
    """

    database_url = _create_legacy_posting_schema(
        tmp_path / "posting_long_idempotency_fk_compat.db"
    )
    engine = create_engine(database_url, future=True)
    now = datetime(2026, 4, 25, 11, 0, tzinfo=UTC)
    long_idempotency_key = (
        "settlement:company_demo:allocation-group:approval_dbg_vendor_ready_1:"
        "supplier_settlement:approval_dbg_vendor_ready_1:txn_dbg_vendor_ready_1:"
        "manual-allocation:approval_dbg_vendor_ready_2:txn_dbg_vendor_ready_2"
    )

    with engine.begin() as connection:
        event_row = posting_store.insert_accounting_event(
            connection,
            values={
                "event_id": build_stable_object_id("aevt_", long_idempotency_key),
                "company_id": "company_demo",
                "event_type": "supplier_settlement",
                "source_type": "allocation_group",
                "source_id": "allocation-group-vendor-long-1",
                "source_version": 1,
                "scenario_code": "default",
                "accounting_date": now,
                "amount_minor": 12050,
                "currency": "EUR",
                "idempotency_key": long_idempotency_key,
                "status": "drafted",
                "payload_json": {
                    "ticket_id": "approval_dbg_vendor_ready_1",
                    "transaction_id": "txn_dbg_vendor_ready_1",
                    "allocation_group_id": "allocation-group-vendor-long-1",
                    "template_code": "tpl_supplier_settlement_v1",
                },
                "created_by": "user_finance_debug",
                "created_at": now,
                "updated_at": now,
            },
        )
        raw_parent_event_id = connection.execute(
            text(
                """
                SELECT event_id
                FROM accounting_events
                WHERE company_id = 'company_demo'
                  AND source_version = 1
                """
            )
        ).scalar_one()
        assert raw_parent_event_id == posting_store._stable_bigint(event_row["event_id"])

        legacy_parent_event_id = posting_store._stable_bigint(
            build_stable_object_id("aevt_", long_idempotency_key)
        )
        assert legacy_parent_event_id != raw_parent_event_id
        connection.execute(
            text(
                """
                UPDATE accounting_events
                SET event_id = :legacy_parent_event_id
                WHERE event_id = :raw_parent_event_id
                """
            ),
            {
                "legacy_parent_event_id": legacy_parent_event_id,
                "raw_parent_event_id": raw_parent_event_id,
            },
        )
        raw_parent_event_id = legacy_parent_event_id

        entry_row = posting_store.insert_journal_entry(
            connection,
            values={
                "id": build_stable_object_id("jentry_", event_row["event_id"]),
                "company_id": "company_demo",
                "source_event_id": event_row["event_id"],
                "posting_batch_id": "pbatch_company_demo_long_key_1",
                "entry_no": "JE-20260425-LONGKEY",
                "entry_date": now,
                "entry_type": "settlement",
                "status": "posted",
                "currency": "EUR",
                "description": "supplier_settlement:long-key",
                "reversal_of_entry_id": None,
                "total_debit_minor": 12050,
                "total_credit_minor": 12050,
                "is_balanced": True,
                "posted_at": now,
                "created_at": now,
                "updated_at": now,
            },
        )

        raw_child_source_event_id = connection.execute(
            text(
                """
                SELECT source_event_id
                FROM journal_entries
                WHERE entry_no = 'JE-20260425-LONGKEY'
                """
            )
        ).scalar_one()
        assert raw_child_source_event_id == raw_parent_event_id
        assert entry_row["source_event_id"] == event_row["event_id"]

        updated_event_row = posting_store.update_accounting_event(
            connection,
            event_id=event_row["event_id"],
            values={
                "status": "posted",
                "updated_at": now,
            },
        )
        raw_parent_status = connection.execute(
            text(
                """
                SELECT status
                FROM accounting_events
                WHERE event_id = :event_id
                """
            ),
            {"event_id": raw_parent_event_id},
        ).scalar_one()
        assert updated_event_row["status"] == "posted"
        assert raw_parent_status == "posted"


@pytest.mark.parametrize("ticket_type", SUPPORTED_APPROVAL_POSTING_LINK_TICKET_TYPES)
def test_posting_store_persists_formal_ticket_type_for_posting_link(
    tmp_path: Path,
    ticket_type: str,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_posting_store_persists_formal_ticket_type_for_posting_link
    新项目里 `approval_posting_links.ticket_type` 应直接承接正式审批单类型，
    不再把 `expense / vendor_payment / customer_collection` 折叠成旧桥接大类。
    该测试用 6 个 posting 支持的正式类型守住数据库约束和 store 写入口径一致性。
    """

    database_url = _create_legacy_posting_schema(
        tmp_path / f"posting_formal_{ticket_type}.db"
    )
    engine = create_engine(database_url, future=True)
    now = datetime(2026, 4, 25, 10, 0, tzinfo=UTC)
    ticket_id = f"approval_dbg_{ticket_type}_1"
    allocation_group_id = f"allocation-group:{ticket_id}"

    with engine.begin() as connection:
        posting_link_row = posting_store.upsert_posting_link(
            connection,
            link_id=f"plink_company_demo_{ticket_type}_1",
            values={
                "company_id": "company_demo",
                "ticket_id": ticket_id,
                "ticket_type": ticket_type,
                "allocation_group_id": allocation_group_id,
                "posting_status": "pending_posting",
                "posting_refs_json": {"recognition_event_ids": [f"aevt_debug_{ticket_type}"]},
                "created_at": now,
                "updated_at": now,
            },
        )

        assert posting_link_row["ticket_id"] == ticket_id
        assert posting_link_row["ticket_type"] == ticket_type
        stored_ticket_type = connection.execute(
            text(
                """
                SELECT ticket_type
                FROM approval_posting_links
                WHERE company_id = 'company_demo'
                  AND allocation_group_id = :allocation_group_id
                """
            ),
            {"allocation_group_id": allocation_group_id},
        ).scalar_one()
        assert stored_ticket_type == ticket_type
