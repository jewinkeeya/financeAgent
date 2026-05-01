from __future__ import annotations

from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
pytestmark = pytest.mark.skipif(
    not (REPO_ROOT / "docs/sql").exists(),
    reason="SQL reference docs are not present in this checkout",
)
PCG_MASTER_DDL_PATH = (
    REPO_ROOT
    / "docs/sql/09-pcg-classification-reconciliation/01_ddl_pcg_master.sql"
)
RECONCILIATION_DDL_PATH = (
    REPO_ROOT
    / "docs/sql/09-pcg-classification-reconciliation/03_ddl_reconciliation_and_classification.sql"
)
APPROVAL_BRIDGE_DDL_PATH = (
    REPO_ROOT
    / "docs/sql/11-approval-general-ledger-reporting/01_ddl_approval_reconciliation_bridge.sql"
)
LEDGER_CORE_DDL_PATH = (
    REPO_ROOT / "docs/sql/11-approval-general-ledger-reporting/02_ddl_general_ledger_core.sql"
)
FULL_INIT_SQL_PATH = REPO_ROOT / "docs/sql/financedemo_db_init.sql"
AUTH_UPGRADE_SQL_PATH = (
    REPO_ROOT / "docs/sql/06-auth-onboarding/06_postgres_upgrade_users_user_company_access.sql"
)


def test_related_sql_scripts_use_string_company_id() -> None:
    """09/11 模块与总初始化 SQL 中的 company_id 都必须是字符串类型。

    这条断言直接守护用户可能执行的 SQL 文档，避免 Wave B / Wave D 的建表脚本
    再把 `company_id` 回退成 BIGINT / int8，导致它们与 `companies.id`
    的字符串业务主键再次漂移。
    """

    pcg_master_ddl = PCG_MASTER_DDL_PATH.read_text(encoding="utf-8")
    reconciliation_ddl = RECONCILIATION_DDL_PATH.read_text(encoding="utf-8")
    approval_bridge_ddl = APPROVAL_BRIDGE_DDL_PATH.read_text(encoding="utf-8")
    ledger_core_ddl = LEDGER_CORE_DDL_PATH.read_text(encoding="utf-8")
    full_init_sql = FULL_INIT_SQL_PATH.read_text(encoding="utf-8")

    assert "company_id VARCHAR(64) PRIMARY KEY" in pcg_master_ddl
    assert "company_id BIGINT PRIMARY KEY" not in pcg_master_ddl
    assert "company_id BIGINT NOT NULL" not in reconciliation_ddl
    assert "company_id BIGINT NOT NULL" not in approval_bridge_ddl
    assert "company_id BIGINT NOT NULL" not in ledger_core_ddl
    assert "company_id VARCHAR(64) NOT NULL" in reconciliation_ddl
    assert "company_id VARCHAR(64) NOT NULL" in approval_bridge_ddl
    assert "company_id VARCHAR(64) NOT NULL" in ledger_core_ddl
    assert '"company_id" varchar(64) COLLATE "pg_catalog"."default" NOT NULL' in full_init_sql
    assert '"company_id" int8 NOT NULL' not in full_init_sql


def test_finance_sql_scripts_use_string_transaction_links() -> None:
    """分类/对账链路的交易关联列必须统一使用字符串 ID。

    这条断言专门守护本次 `bigint = varchar` 故障涉及的三条关键外键链路：
    - `classifications.transaction_id`
    - `approval_transaction_matches.transaction_id`
    - `reconciliation_allocations.bank_transaction_id`

    只要 docs/sql 再把这些列回退成 BIGINT，当前 FastAPI 读路径中的 join / where
    就会重新触发 PostgreSQL 的类型不兼容错误。
    """

    reconciliation_ddl = RECONCILIATION_DDL_PATH.read_text(encoding="utf-8")
    approval_bridge_ddl = APPROVAL_BRIDGE_DDL_PATH.read_text(encoding="utf-8")

    assert "approval_ticket_id VARCHAR(64)" in reconciliation_ddl
    assert "transaction_id VARCHAR(64)" in reconciliation_ddl
    assert "transaction_id BIGINT" not in reconciliation_ddl
    assert "evidence_invoice_id VARCHAR(64)" not in reconciliation_ddl
    assert "evidence_invoice_id BIGINT" not in reconciliation_ddl

    assert "bank_transaction_id VARCHAR(64) NOT NULL" in approval_bridge_ddl
    assert "allocated_amount_minor INTEGER NOT NULL" in approval_bridge_ddl
    assert "bank_transaction_id BIGINT" not in approval_bridge_ddl
    assert "allocated_amount_eur NUMERIC(18,2)" not in approval_bridge_ddl
    assert (
        "CHECK (match_mode IN ('auto_1_1', 'auto_1_n', 'auto_n_1', 'manual'))"
        in approval_bridge_ddl
    )


def test_auth_upgrade_sql_avoids_on_conflict_before_unique_constraint() -> None:
    """用户可执行的 PostgreSQL 升级脚本必须避免提前使用 ON CONFLICT 复合键。"""

    auth_upgrade_sql = AUTH_UPGRADE_SQL_PATH.read_text(encoding="utf-8")

    assert "ON CONFLICT (company_id, user_id)" not in auth_upgrade_sql
    assert "DELETE FROM user_company_access uca" in auth_upgrade_sql
    assert "ADD CONSTRAINT uq_user_company_access_company_user UNIQUE (company_id, user_id)" in auth_upgrade_sql
