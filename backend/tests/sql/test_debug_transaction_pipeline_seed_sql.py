from __future__ import annotations

import re
from pathlib import Path

import pytest

from keeya_api.constants.posting import EVENT_TEMPLATE_CODE_BY_EVENT_TYPE
from keeya_domain import AccountingEventType

REPO_ROOT = Path(__file__).resolve().parents[3]
pytestmark = pytest.mark.skipif(
    not (REPO_ROOT / "docs/sql").exists(),
    reason="SQL reference docs are not present in this checkout",
)
DEBUG_SQL_DIR = REPO_ROOT / "docs/sql/09-pcg-classification-reconciliation"
DEBUG_SEED_SQL = DEBUG_SQL_DIR / "07_dml_debug_transaction_pipeline_seed.sql"
REMOVED_EXTENDED_DEBUG_SEED_SQLS = (
    DEBUG_SQL_DIR / "07.01_dml_debug_transaction_pipeline_extended_seed.sql",
    DEBUG_SQL_DIR / "09.01_dml_debug_transaction_pipeline_extended_seed.sql",
)
BULK_APPROVAL_SEED_SQL = (
    DEBUG_SQL_DIR / "09_dml_debug_transaction_pipeline_bulk_approval_transaction_seed.sql"
)
DEBUG_CLEANUP_SQL = DEBUG_SQL_DIR / "08_dml_debug_transaction_pipeline_cleanup.sql"
BULK_CLEANUP_SQL = (
    DEBUG_SQL_DIR / "10_dml_debug_transaction_pipeline_bulk_approval_transaction_cleanup.sql"
)
BATCH_OPEN_ITEM_SEED_SQL = (
    REPO_ROOT
    / "docs/sql/11-approval-general-ledger-reporting/"
    / "08_dml_debug_batch_approval_open_item_pipeline_seed.sql"
)


def _read_sql(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _pcg_codes_inserted_by_debug_seed(sql: str) -> set[str]:
    """抽取 07 调试 seed 显式维护的 PCG 主数据编码。

    中文说明：
    run 模式会在同一个调试 company 下把 posting template 的固定 `pcg_selector`
    写入 `journal_lines.pcg_code`。这些编码如果没有随 07 一起进入 `pcg_categories`，
    PostgreSQL 会在正式过账阶段以外键错误中断整条 debug pipeline。
    """

    match = re.search(
        r"INSERT INTO pcg_categories\s*\(.*?\)\s*VALUES(?P<values>.*?)ON CONFLICT "
        r"\(pcg_code\)",
        sql,
        re.S,
    )
    assert match is not None, "07 debug seed must keep an explicit pcg_categories block"
    return set(re.findall(r"\(\s*'([^']+)'\s*,\s*\d+\s*,", match.group("values")))


def _literal_pcg_selectors_used_by_debug_templates(sql: str) -> set[str]:
    """抽取 posting 模板里会直接落入 journal_lines 的固定 PCG 编码。"""

    selectors = set(re.findall(r'"pcg_selector"\s*:\s*"([^"]+)"', sql))
    # `classification_pcg` 是运行期从分类结果带入的动态选择器，不要求在模板里静态展开。
    return {selector for selector in selectors if selector != "classification_pcg"}


def _pcg_codes_deleted_by_debug_cleanup(sql: str) -> set[str]:
    """抽取 08 cleanup 中显式清理的 debug PCG 编码。"""

    match = re.search(
        r"DELETE FROM pcg_categories\s*WHERE pcg_code IN\s*\((?P<values>.*?)\);",
        sql,
        re.S,
    )
    assert match is not None, "08 cleanup must explicitly list debug PCG codes"
    return set(re.findall(r"'([^']+)'", match.group("values")))


def _rule_ids_inserted_by_debug_seed(sql: str) -> set[str]:
    """抽取 07 调试 seed 维护的预置规则编码。"""

    match = re.search(
        r"INSERT INTO preset_keyword_rules\s*\(.*?\)\s*VALUES(?P<values>.*?)ON CONFLICT "
        r"\(rule_id\)",
        sql,
        re.S,
    )
    assert match is not None, "07 debug seed must keep an explicit preset_keyword_rules block"
    return set(re.findall(r"\(\s*'([^']+)'\s*,", match.group("values")))


def _rule_ids_deleted_by_debug_cleanup(sql: str) -> set[str]:
    """抽取 08 cleanup 中显式清理的 debug 预置规则编码。"""

    match = re.search(
        r"DELETE FROM preset_keyword_rules\s*WHERE rule_id IN\s*\((?P<values>.*?)\);",
        sql,
        re.S,
    )
    assert match is not None, "08 cleanup must explicitly list debug preset rule ids"
    return set(re.findall(r"'([^']+)'", match.group("values")))


def _ids_with_prefix(sql: str, prefix: str) -> set[str]:
    """从 SQL 字符串中抽取指定前缀的样例业务 ID。"""

    return set(re.findall(rf"'({re.escape(prefix)}[^']+)'", sql))


def _insert_values_block(sql: str, table_name: str) -> str:
    """抽取指定 INSERT 语句的 VALUES 到 ON CONFLICT 之间的主体。"""

    match = re.search(
        rf"INSERT INTO {re.escape(table_name)}\s*\(.*?\)\s*VALUES(?P<values>.*?)ON CONFLICT",
        sql,
        re.S,
    )
    assert match is not None, f"{table_name} seed block must exist"
    return match.group("values")


def _insert_statement_count(sql: str, table_name: str) -> int:
    """统计指定表在 seed 脚本里出现了多少个 INSERT 入口。"""

    return len(re.findall(rf"^INSERT INTO {re.escape(table_name)}\s*\(", sql, re.M))


def _value_row_for_id(values_block: str, row_id: str) -> str:
    """抽取 VALUES 主体里指定 ID 对应的一行或多行 tuple。"""

    match = re.search(
        rf"\(\s*'{re.escape(row_id)}'(?P<row>.*?)(?:\n\s*\)|\))",
        values_block,
        re.S,
    )
    assert match is not None, f"seed row {row_id} must exist"
    return match.group(0)


def test_debug_pipeline_seed_pcg_master_covers_posting_template_selectors() -> None:
    sql = _read_sql(DEBUG_SEED_SQL)

    inserted_pcg_codes = _pcg_codes_inserted_by_debug_seed(sql)
    literal_template_selectors = _literal_pcg_selectors_used_by_debug_templates(sql)

    assert literal_template_selectors <= inserted_pcg_codes


def test_debug_pipeline_seed_has_templates_for_bulk_revenue_run_mode() -> None:
    seed_sql = _read_sql(DEBUG_SEED_SQL)
    bulk_seed_sql = _read_sql(BULK_APPROVAL_SEED_SQL)

    assert "'revenue'" in bulk_seed_sql
    assert EVENT_TEMPLATE_CODE_BY_EVENT_TYPE[
        AccountingEventType.REVENUE_RECOGNITION
    ] in seed_sql
    assert EVENT_TEMPLATE_CODE_BY_EVENT_TYPE[
        AccountingEventType.CUSTOMER_COLLECTION
    ] in seed_sql


def test_debug_pipeline_cleanup_covers_seeded_pcg_and_keyword_rules() -> None:
    seed_sql = _read_sql(DEBUG_SEED_SQL)
    cleanup_sql = _read_sql(DEBUG_CLEANUP_SQL)

    # 中文说明：
    # 07/08 是一对调试脚本。只补 seed 不补 cleanup，会导致本地反复跑
    # `/api/debug/transactions/pipeline` 时残留旧主数据，后续故障排查会变得很“玄学”。
    assert _pcg_codes_inserted_by_debug_seed(seed_sql) <= _pcg_codes_deleted_by_debug_cleanup(
        cleanup_sql
    )
    assert _rule_ids_inserted_by_debug_seed(seed_sql) <= _rule_ids_deleted_by_debug_cleanup(
        cleanup_sql
    )


def test_bulk_debug_pipeline_seed_extends_pcg_and_rules_with_cleanup_coverage() -> None:
    seed_sql = _read_sql(BULK_APPROVAL_SEED_SQL)
    cleanup_sql = _read_sql(DEBUG_CLEANUP_SQL)

    # 中文说明：
    # 09 现在承接原 09.01 的扩展 PCG / keyword rules；这些主数据仍由 08 清理。
    # 如果只合并 seed 不扩展 cleanup，后续本地回放会留下额外科目或规则。
    assert _pcg_codes_inserted_by_debug_seed(seed_sql) <= _pcg_codes_deleted_by_debug_cleanup(
        cleanup_sql
    )
    assert _rule_ids_inserted_by_debug_seed(seed_sql) <= _rule_ids_deleted_by_debug_cleanup(
        cleanup_sql
    )


def test_bulk_debug_pipeline_seed_includes_extended_business_scenarios() -> None:
    sql = _read_sql(BULK_APPROVAL_SEED_SQL)

    assert "-- 覆盖场景：" in sql
    assert "INSERT INTO pcg_categories" in sql
    assert "INSERT INTO preset_keyword_rules" in sql
    assert "INSERT INTO source_files" in sql
    assert "INSERT INTO invoices" in sql
    assert "INSERT INTO ocr_invoice_records" in sql
    assert "INSERT INTO transactions" in sql
    assert "INSERT INTO approval_tickets" in sql
    assert len(_ids_with_prefix(sql, "txn_dbg_ext_")) >= 18
    assert len(_ids_with_prefix(sql, "approval_dbg_ext_")) >= 10
    assert len(_ids_with_prefix(sql, "file_dbg_ext_")) >= 12
    assert len(_ids_with_prefix(sql, "invoice_dbg_ext_")) >= 10
    for removed_path in REMOVED_EXTENDED_DEBUG_SEED_SQLS:
        assert not removed_path.exists()


def test_bulk_debug_pipeline_seed_keeps_single_insert_per_table() -> None:
    sql = _read_sql(BULK_APPROVAL_SEED_SQL)

    # 中文说明：
    # 同表多段 INSERT 很容易让 smoke / bulk / extended 三组样例的字段、默认值或
    # ON CONFLICT 行为漂移；这里把每张高频样例表压成单入口，降低后续维护成本。
    for table_name in (
        "pcg_categories",
        "preset_keyword_rules",
        "source_files",
        "invoices",
        "ocr_invoice_records",
        "transactions",
        "approval_tickets",
    ):
        assert _insert_statement_count(sql, table_name) == 1


def test_extended_debug_pipeline_seed_is_cleaned_by_bulk_cleanup() -> None:
    seed_sql = _read_sql(BULK_APPROVAL_SEED_SQL)
    cleanup_sql = _read_sql(BULK_CLEANUP_SQL)

    # 中文说明：
    # 原 09.01 扩展数据已经并入 09，但仍写入同一个 debug company。若 cleanup 没有
    # 同步覆盖，本地反复回放时会残留审批单、流水、OCR 或附件，导致匹配结果不可解释。
    assert _ids_with_prefix(seed_sql, "txn_dbg_ext_") <= _ids_with_prefix(
        cleanup_sql, "txn_dbg_ext_"
    )
    assert _ids_with_prefix(seed_sql, "approval_dbg_ext_") <= _ids_with_prefix(
        cleanup_sql, "approval_dbg_ext_"
    )
    assert _ids_with_prefix(seed_sql, "file_dbg_ext_") <= _ids_with_prefix(
        cleanup_sql, "file_dbg_ext_"
    )
    assert _ids_with_prefix(seed_sql, "invoice_dbg_ext_") <= _ids_with_prefix(
        cleanup_sql, "invoice_dbg_ext_"
    )


def test_extended_debug_pipeline_transactions_and_approvals_stay_in_april() -> None:
    sql = _read_sql(BULK_APPROVAL_SEED_SQL)

    transaction_block = _insert_values_block(sql, "transactions")
    approval_block = _insert_values_block(sql, "approval_tickets")
    transaction_ids = _ids_with_prefix(transaction_block, "txn_dbg_ext_")
    approval_ids = _ids_with_prefix(approval_block, "approval_dbg_ext_")

    # 中文说明：
    # 原 09.01 扩展样例合并进 09 后，仍保持 4 月业务日期，便于用 2026-04-01
    # 到 2026-04-30 单独调试这些边界场景。
    # 这里仅约束 transactions 与 approval_tickets 的业务日期；invoice/OCR 日期可以
    # 独立表达附件开票事实，不参与本条“4 月流水/审批样例”门禁。
    assert transaction_ids
    assert approval_ids
    for row_id in transaction_ids:
        row = _value_row_for_id(transaction_block, row_id)
        assert "2026-04-" in row
        assert "2026-06-" not in row
        assert "2026-07-" not in row
        assert "2026-08-" not in row
    for row_id in approval_ids:
        row = _value_row_for_id(approval_block, row_id)
        assert "2026-04-" in row
        assert "2026-06-" not in row
        assert "2026-07-" not in row
        assert "2026-08-" not in row


def test_batch_open_item_seed_covers_approval_posting_and_settlement_scenarios() -> None:
    sql = _read_sql(BATCH_OPEN_ITEM_SEED_SQL)

    # 中文说明：
    # 08 是给“批量审批确认 -> recognition open item -> transaction pipeline 清账”
    # 准备的专项数据包。这个测试不执行 SQL，只守住样例维度，避免后续删改时把
    # 员工报销、供应商应付、客户应收、多凭证、多审批单合并流水或直接银行费用漏掉。
    assert len(_ids_with_prefix(sql, "approval_boi_")) == 9
    assert len(_ids_with_prefix(sql, "txn_boi_")) == 7
    assert len(_ids_with_prefix(sql, "invoice_boi_")) == 10
    assert len(_ids_with_prefix(sql, "file_boi_")) == 11
    assert "company_debug_batch_open_items" in sql
    assert "'en-US'" in sql
    assert "ON CONFLICT (transaction_id)" in sql
    assert "uq_classifications_transaction_id" not in sql

    inserted_pcg_codes = _pcg_codes_inserted_by_debug_seed(sql)
    literal_template_selectors = _literal_pcg_selectors_used_by_debug_templates(sql)
    assert literal_template_selectors <= inserted_pcg_codes
    assert {"401", "411", "512", "4671", "6251", "6064", "6226", "6265", "706"} <= (
        inserted_pcg_codes
    )
    for scenario_ref in (
        "BOI-REIMB-MULTI",
        "BOI-REIMB-TRAVEL BOI-REIMB-OFFICE",
        "BOI-VENDOR-CLOUD BOI-VENDOR-OFFICE",
        "BOI-REV-SUPPORT BOI-REV-TRAINING",
        "BOI-BANK-FEE-JUNE",
    ):
        assert scenario_ref in sql
