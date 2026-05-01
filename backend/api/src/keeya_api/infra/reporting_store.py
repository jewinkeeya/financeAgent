"""Reporting 相关存储访问层。

这一层只负责报表生成需要的基础读写：
1. 读取 company profile 与 bank account enterprise_type；
2. 读取 ledger、posted journal、classified transaction 三类候选数据源；
3. 持久化 `report_artifacts` 与 PRD 12.9 三表（`report_snapshots/report_versions/report_files`）；
4. 维护 period/version 辅助规则。

模板路由、fallback 口径与严格模式阻断统一留在 application 层处理。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, date, datetime
from typing import Any, cast
from uuid import uuid4

from sqlalchemy import Integer, MetaData, Select, Table, and_, case, func, or_, select
from sqlalchemy import cast as sa_cast
from sqlalchemy.engine import Connection, RowMapping
from sqlalchemy.exc import NoSuchTableError

from migrations.schema import (
    audit_logs,
    bank_accounts,
    classifications,
    company_accounting_profiles,
    report_artifacts,
    report_files,
    report_snapshots,
    report_versions,
    transactions,
)


def get_reporting_profile(connection: Connection, company_id: str) -> RowMapping | None:
    """读取公司级 reporting profile。

    这里故意只读取 company profile，不把 `report_regime` 当成模板真相源。
    service 层会把它当成“公司默认展示/兼容上下文”，真正模板路由仍由
    `bank_accounts.enterprise_type` 决定。
    """

    return (
        connection.execute(
            select(company_accounting_profiles).where(
                company_accounting_profiles.c.company_id == company_id
            )
        )
        .mappings()
        .one_or_none()
    )


def list_bank_account_enterprise_types(connection: Connection, company_id: str) -> list[str]:
    """收集公司下所有已设置的企业规模。

    reporting API 是 company-scoped，但模板真相源冻结在 `bank_accounts.enterprise_type`。
    因此这里返回去重后的规模集合，由 service 层判断“唯一值 / 缺失 / 冲突”三种情况。
    """

    rows = connection.execute(
        select(bank_accounts.c.enterprise_type).where(bank_accounts.c.company_id == company_id)
    ).all()
    return sorted(
        {
            str(row[0])
            for row in rows
            if isinstance(row[0], str) and row[0].strip()
        }
    )


def list_ledger_rows_for_period(
    connection: Connection,
    *,
    company_id: str,
    period_key: str,
) -> list[RowMapping]:
    """按 period_key 读取 ledger 快照行。

    当前最小实现按月 period_key 读取 `ledger_account_balances`，这与测试夹具保持一致。
    后续若支持季度/年度，可继续在 service 层扩 period_key 解析策略，而无需改 store 契约。
    """

    runtime_ledger = _runtime_ledger_table(connection)
    rows = (
        connection.execute(
            select(
                _runtime_column(runtime_ledger, "company_id").label("company_id"),
                _runtime_column(runtime_ledger, "fiscal_year").label("fiscal_year"),
                _runtime_column(runtime_ledger, "period_key").label("period_key"),
                _runtime_column(runtime_ledger, "pcg_code").label("pcg_code"),
                _runtime_minor_amount_column(
                    runtime_ledger,
                    "opening_debit_minor",
                    "opening_debit_eur",
                ).label("opening_debit_minor"),
                _runtime_minor_amount_column(
                    runtime_ledger,
                    "opening_credit_minor",
                    "opening_credit_eur",
                ).label("opening_credit_minor"),
                _runtime_minor_amount_column(
                    runtime_ledger,
                    "period_debit_minor",
                    "period_debit_eur",
                ).label("period_debit_minor"),
                _runtime_minor_amount_column(
                    runtime_ledger,
                    "period_credit_minor",
                    "period_credit_eur",
                ).label("period_credit_minor"),
                _runtime_minor_amount_column(
                    runtime_ledger,
                    "closing_debit_minor",
                    "closing_debit_eur",
                ).label("closing_debit_minor"),
                _runtime_minor_amount_column(
                    runtime_ledger,
                    "closing_credit_minor",
                    "closing_credit_eur",
                ).label("closing_credit_minor"),
            ).where(
                _runtime_column(runtime_ledger, "company_id") == company_id,
                _runtime_column(runtime_ledger, "period_key") == period_key,
            )
        )
        .mappings()
        .all()
    )
    return cast(list[RowMapping], list(rows))


def list_posted_journal_rows_for_period(
    connection: Connection,
    *,
    company_id: str,
    period_from: datetime,
    period_to: datetime,
) -> list[RowMapping]:
    """读取期间内已过账 journal line。

    journal fallback 只消费 `posted` 分录，避免把未完成 posting 的记录误报成正式报表事实。
    """

    runtime_entries, runtime_lines = _runtime_journal_tables(connection)
    entry_id_column = _runtime_column(runtime_entries, "id", "entry_id")
    line_entry_id_column = _runtime_column(runtime_lines, "entry_id")
    entry_date_column = _runtime_column(runtime_entries, "entry_date")
    entry_company_column = _runtime_column(runtime_entries, "company_id")
    entry_status_column = _runtime_column(runtime_entries, "status")
    line_no_column = _runtime_column(runtime_lines, "line_no")

    statement: Select[tuple[Any, ...]] = (
        select(
            entry_date_column.label("entry_date"),
            _runtime_column(runtime_lines, "pcg_code").label("pcg_code"),
            _runtime_minor_amount_column(
                runtime_lines,
                "debit_amount_minor",
                "debit_amount_eur",
            ).label("debit_amount_minor"),
            _runtime_minor_amount_column(
                runtime_lines,
                "credit_amount_minor",
                "credit_amount_eur",
            ).label("credit_amount_minor"),
        )
        .select_from(
            runtime_lines.join(
                runtime_entries,
                line_entry_id_column == entry_id_column,
            )
        )
        .where(
            entry_company_column == company_id,
            entry_status_column == "posted",
            entry_date_column >= period_from,
            entry_date_column <= period_to,
        )
        .order_by(entry_date_column.asc(), line_no_column.asc())
    )
    rows = connection.execute(statement).mappings().all()
    return cast(list[RowMapping], list(rows))


def list_posted_journal_rows_through_period_end(
    connection: Connection,
    *,
    company_id: str,
    period_to: datetime,
) -> list[RowMapping]:
    """读取截至 period_to 的全部已过账 journal line。

    Bilan 计算依赖“截至期末余额”而不是“当期发生额”，
    因此需要一份 `<= period_to` 的全量已过账分录集合。
    P&L / cash flow 的当期口径会在 service 层再按 period_from 过滤。
    """

    runtime_entries, runtime_lines = _runtime_journal_tables(connection)
    entry_id_column = _runtime_column(runtime_entries, "id", "entry_id")
    line_entry_id_column = _runtime_column(runtime_lines, "entry_id")
    entry_date_column = _runtime_column(runtime_entries, "entry_date")
    entry_company_column = _runtime_column(runtime_entries, "company_id")
    entry_status_column = _runtime_column(runtime_entries, "status")
    line_no_column = _runtime_column(runtime_lines, "line_no")

    statement: Select[tuple[Any, ...]] = (
        select(
            entry_id_column.label("entry_id"),
            entry_date_column.label("entry_date"),
            _runtime_column(runtime_lines, "pcg_code").label("pcg_code"),
            _runtime_minor_amount_column(
                runtime_lines,
                "debit_amount_minor",
                "debit_amount_eur",
            ).label("debit_amount_minor"),
            _runtime_minor_amount_column(
                runtime_lines,
                "credit_amount_minor",
                "credit_amount_eur",
            ).label("credit_amount_minor"),
        )
        .select_from(
            runtime_lines.join(
                runtime_entries,
                line_entry_id_column == entry_id_column,
            )
        )
        .where(
            entry_company_column == company_id,
            entry_status_column == "posted",
            entry_date_column <= period_to,
        )
        .order_by(entry_date_column.asc(), line_no_column.asc())
    )
    rows = connection.execute(statement).mappings().all()
    return cast(list[RowMapping], list(rows))


def list_classified_transaction_rows_for_period(
    connection: Connection,
    *,
    company_id: str,
    period_from: datetime,
    period_to: datetime,
) -> list[RowMapping]:
    """读取期间内已分类交易，用于 operating fallback。

    这里不会尝试“补齐未分类交易”，只返回已经存在稳定 `pcg_code` 的记录，
    让 service 层显式附加 operating warning / disclaimer。
    """

    statement: Select[tuple[Any, ...]] = (
        select(
            transactions.c.id.label("transaction_id"),
            classifications.c.id.label("classification_id"),
            transactions.c.booked_at,
            transactions.c.amount_minor,
            transactions.c.currency,
            classifications.c.pcg_code,
            classifications.c.status.label("classification_status"),
        )
        .select_from(
            transactions.join(
                classifications,
                classifications.c.transaction_id == transactions.c.id,
            )
        )
        .where(
            transactions.c.company_id == company_id,
            transactions.c.booked_at >= period_from,
            transactions.c.booked_at <= period_to,
            classifications.c.pcg_code.is_not(None),
            classifications.c.status != "pending",
        )
        .order_by(transactions.c.booked_at.asc(), transactions.c.id.asc())
    )
    rows = connection.execute(statement).mappings().all()
    return cast(list[RowMapping], list(rows))


def list_classified_transaction_rows_through_period_end(
    connection: Connection,
    *,
    company_id: str,
    period_to: datetime,
) -> list[RowMapping]:
    """读取截至 period_to 的全部已分类交易，用于 operating fallback 的余额计算。"""

    statement: Select[tuple[Any, ...]] = (
        select(
            transactions.c.id.label("transaction_id"),
            classifications.c.id.label("classification_id"),
            transactions.c.booked_at,
            transactions.c.amount_minor,
            transactions.c.currency,
            classifications.c.pcg_code,
            classifications.c.status.label("classification_status"),
        )
        .select_from(
            transactions.join(
                classifications,
                classifications.c.transaction_id == transactions.c.id,
            )
        )
        .where(
            transactions.c.company_id == company_id,
            transactions.c.booked_at <= period_to,
            classifications.c.pcg_code.is_not(None),
            classifications.c.status != "pending",
        )
        .order_by(transactions.c.booked_at.asc(), transactions.c.id.asc())
    )
    rows = connection.execute(statement).mappings().all()
    return cast(list[RowMapping], list(rows))


def get_period_transaction_classification_counts(
    connection: Connection,
    *,
    company_id: str,
    period_from: datetime,
    period_to: datetime,
) -> RowMapping:
    """统计期间内交易总数、已分类数、待分类数。

    这里把“无分类记录”和“分类状态 pending”都计入待分类，
    方便 service 层统一做 operating warning 与 strict/statutory 阻断判断。
    """

    statement: Select[tuple[Any, ...]] = (
        select(
            func.count(transactions.c.id).label("total_tx_count"),
            func.sum(
                case(
                    (
                        and_(
                            classifications.c.id.is_not(None),
                            classifications.c.pcg_code.is_not(None),
                            classifications.c.status != "pending",
                        ),
                        1,
                    ),
                    else_=0,
                )
            ).label("classified_tx_count"),
            func.sum(
                case(
                    (
                        or_(
                            classifications.c.id.is_(None),
                            classifications.c.pcg_code.is_(None),
                            classifications.c.status == "pending",
                        ),
                        1,
                    ),
                    else_=0,
                )
            ).label("unclassified_tx_count"),
        )
        .select_from(
            transactions.outerjoin(
                classifications,
                and_(
                    classifications.c.transaction_id == transactions.c.id,
                    classifications.c.company_id == transactions.c.company_id,
                ),
            )
        )
        .where(
            transactions.c.company_id == company_id,
            transactions.c.booked_at >= period_from,
            transactions.c.booked_at <= period_to,
        )
    )
    return connection.execute(statement).mappings().one()


def count_pending_postings_for_period(
    connection: Connection,
    *,
    company_id: str,
    period_from: datetime,
    period_to: datetime,
) -> int:
    """统计期间内 draft/pending_posting 的分录头数量。"""

    runtime_entries, _runtime_lines = _runtime_journal_tables(connection)
    entry_id_column = _runtime_column(runtime_entries, "id", "entry_id")
    entry_date_column = _runtime_column(runtime_entries, "entry_date")
    value = connection.execute(
        select(func.count(entry_id_column)).where(
            _runtime_column(runtime_entries, "company_id") == company_id,
            entry_date_column >= period_from,
            entry_date_column <= period_to,
            _runtime_column(runtime_entries, "status").in_(("draft", "pending_posting")),
        )
    ).scalar_one()
    return int(value or 0)


def count_pending_accounting_events_for_period(
    connection: Connection,
    *,
    company_id: str,
    period_from: datetime,
    period_to: datetime,
) -> int:
    """统计期间内尚未进入正式分录的会计事件数量。"""

    try:
        runtime_events = Table("accounting_events", MetaData(), autoload_with=connection)
    except NoSuchTableError:
        return 0
    # AI 编辑注释：
    # 09.05 后 recognition/settlement 先在 accounting_events 冻结业务事实，
    # 再由 posting 写 journal。strict/statutory 报表必须同时确认事件层没有
    # draft/pending/failed 悬挂项，避免报表跳过已审批但尚未过账的应付/应收。
    value = connection.execute(
        select(func.count(_runtime_column(runtime_events, "event_id", "id"))).where(
            _runtime_column(runtime_events, "company_id") == company_id,
            _runtime_column(runtime_events, "accounting_date") >= period_from,
            _runtime_column(runtime_events, "accounting_date") <= period_to,
            _runtime_column(runtime_events, "status").in_(
                ("pending", "drafted", "validated", "failed")
            ),
        )
    ).scalar_one()
    return int(value or 0)


def count_untraceable_clearing_lines_for_period(
    connection: Connection,
    *,
    company_id: str,
    period_from: datetime,
    period_to: datetime,
) -> int:
    """统计缺少审批或 allocation 追溯锚点的往来清算科目行。"""

    runtime_entries, runtime_lines = _runtime_journal_tables(connection)
    entry_id_column = _runtime_column(runtime_entries, "id", "entry_id")
    line_entry_column = _runtime_column(runtime_lines, "entry_id")
    line_id_column = _runtime_column(runtime_lines, "id", "line_id")
    # AI 编辑注释：
    # `401/411/4671` 是 09.05 的应付、应收和员工往来清算科目。strict/statutory
    # 报表可以存在未清余额，但每一行必须能追溯到审批单或 allocation group；
    # 如果两者都为空，报表无法解释这笔余额来源，应阻断正式口径。
    value = connection.execute(
        select(func.count(line_id_column))
        .select_from(runtime_lines.join(runtime_entries, line_entry_column == entry_id_column))
        .where(
            _runtime_column(runtime_entries, "company_id") == company_id,
            _runtime_column(runtime_entries, "entry_date") >= period_from,
            _runtime_column(runtime_entries, "entry_date") <= period_to,
            _runtime_column(runtime_entries, "status") == "posted",
            _runtime_column(runtime_lines, "pcg_code").in_(("401", "411", "4671")),
            _runtime_column(runtime_lines, "ticket_id").is_(None),
            _runtime_column(runtime_lines, "allocation_group_id").is_(None),
        )
    ).scalar_one()
    return int(value or 0)


def _runtime_journal_tables(connection: Connection) -> tuple[Table, Table]:
    """按当前数据库结构反射 journal 表。

    本地调试库仍可能暴露 `entry_id` / `*_amount_eur` 这类运行时列名；
    这里在存储层一次性收敛成报表引擎需要的稳定字段，避免计算层混入表结构判断。
    """

    runtime_metadata = MetaData()
    return (
        Table("journal_entries", runtime_metadata, autoload_with=connection),
        Table("journal_lines", runtime_metadata, autoload_with=connection),
    )


def _runtime_ledger_table(connection: Connection) -> Table:
    """按当前数据库结构反射 ledger 快照表，并交由读取函数做列名收敛。"""

    return Table("ledger_account_balances", MetaData(), autoload_with=connection)


def _runtime_column(table: Table, canonical_name: str, legacy_name: str | None = None) -> Any:
    """读取运行时列，优先使用当前模型列名，再落到本地调试库列名。"""

    column = table.c.get(canonical_name)
    if column is not None:
        return column
    if legacy_name is not None:
        legacy_column = table.c.get(legacy_name)
        if legacy_column is not None:
            return legacy_column
    raise KeyError(f"{table.name}.{canonical_name} column is required for reporting runtime")


def _runtime_minor_amount_column(table: Table, canonical_name: str, legacy_name: str) -> Any:
    """把 journal line 金额统一成 minor unit 输出。

    当前模型直接存 `*_amount_minor`；本地调试库的 `*_amount_eur` 是欧元小数，
    需要乘以 100 并四舍五入，保证上游计算始终拿到整数分值。
    """

    column = table.c.get(canonical_name)
    if column is not None:
        return column
    legacy_column = _runtime_column(table, legacy_name)
    return sa_cast(func.round(legacy_column * 100), Integer)


def get_next_report_version(
    connection: Connection,
    *,
    company_id: str,
    report_type: str,
    period_key: str,
) -> int:
    """计算下一个 report artifact 版本号。"""

    current_version = connection.execute(
        select(func.max(report_artifacts.c.version_no)).where(
            report_artifacts.c.company_id == company_id,
            report_artifacts.c.report_type == report_type,
            report_artifacts.c.period_key == period_key,
        )
    ).scalar_one()
    return int(current_version or 0) + 1


def insert_report_artifact(
    connection: Connection,
    *,
    payload: Mapping[str, object],
) -> None:
    """写入不可变 report artifact 快照。"""

    connection.execute(report_artifacts.insert().values(**payload))


def ensure_report_snapshot(
    connection: Connection,
    *,
    payload: Mapping[str, object],
) -> None:
    """按 `snapshot_id` 幂等写入 `report_snapshots`。

    这里用“先查后写”而不是方言特定 UPSERT，原因是当前项目测试同时覆盖
    SQLite / PostgreSQL；统一逻辑能减少不同方言下的行为分叉。
    """

    snapshot_id = str(payload["snapshot_id"])
    existing = connection.execute(
        select(report_snapshots.c.snapshot_id).where(report_snapshots.c.snapshot_id == snapshot_id)
    ).scalar_one_or_none()
    if existing is not None:
        return
    connection.execute(report_snapshots.insert().values(**payload))


def insert_report_version(
    connection: Connection,
    *,
    payload: Mapping[str, object],
) -> None:
    """写入定稿版本记录。"""

    connection.execute(report_versions.insert().values(**payload))


def insert_report_files(
    connection: Connection,
    *,
    payloads: list[Mapping[str, object]],
) -> None:
    """批量写入版本文件记录。"""

    if not payloads:
        return
    connection.execute(report_files.insert().values(list(payloads)))


def get_report_version_row_by_artifact_id(
    connection: Connection,
    *,
    artifact_id: str,
) -> RowMapping | None:
    """按 artifact_id 读取版本追溯记录。"""

    return (
        connection.execute(
            select(report_versions).where(report_versions.c.artifact_id == artifact_id)
        )
        .mappings()
        .one_or_none()
    )


def get_report_snapshot_row_by_snapshot_id(
    connection: Connection,
    *,
    snapshot_id: str,
) -> RowMapping | None:
    """按 snapshot_id 读取快照元信息。"""

    return (
        connection.execute(
            select(report_snapshots).where(report_snapshots.c.snapshot_id == snapshot_id)
        )
        .mappings()
        .one_or_none()
    )


def list_report_file_rows_by_version_id(
    connection: Connection,
    *,
    version_id: str,
) -> list[RowMapping]:
    """读取某个版本下的文件清单。"""

    rows = (
        connection.execute(
            select(report_files)
            .where(report_files.c.version_id == version_id)
            .order_by(report_files.c.file_type.asc())
        )
        .mappings()
        .all()
    )
    return cast(list[RowMapping], list(rows))


def backfill_report_file_materialization(
    connection: Connection,
    *,
    artifact_id: str,
    export_format: str,
    file_path: str,
    file_hash: str | None,
    file_size: int | None,
) -> bool:
    """回填 `report_files` 的实体文件校验信息。

    设计要点：
    1. `export_prepare` 产出的格式是 `pdf/xlsx`，而 `report_files.file_type` 使用
       `pdf/excel`，这里统一做一次映射；
    2. 旧数据可能还没有 `report_versions/report_files` 记录，缺失时直接返回 False，
       不影响本次导出成功路径；
    3. 若版本存在但缺文件行，会自动补插一行，保证回填具备自愈能力。
    """

    target_file_type = {
        "pdf": "pdf",
        "xlsx": "excel",
    }.get(export_format.strip().lower())
    if target_file_type is None:
        return False
    version_row = get_report_version_row_by_artifact_id(
        connection,
        artifact_id=artifact_id,
    )
    if version_row is None:
        return False
    version_id = str(version_row["id"])
    existing_row = (
        connection.execute(
            select(report_files).where(
                report_files.c.version_id == version_id,
                report_files.c.file_type == target_file_type,
            )
        )
        .mappings()
        .one_or_none()
    )
    if existing_row is None:
        connection.execute(
            report_files.insert().values(
                version_id=version_id,
                file_type=target_file_type,
                file_path=file_path,
                file_hash=file_hash,
                file_size=file_size,
            )
        )
        return True
    connection.execute(
        report_files.update()
        .where(
            report_files.c.version_id == version_id,
            report_files.c.file_type == target_file_type,
        )
        .values(
            file_path=file_path,
            file_hash=file_hash,
            file_size=file_size,
        )
    )
    return True


def list_report_artifact_rows(
    connection: Connection,
    company_id: str,
    *,
    report_type: str | None = None,
    offset: int = 0,
    limit: int | None = None,
) -> tuple[list[RowMapping], int]:
    """按生成时间和版本倒序分页读取 artifact 列表。"""

    archived_version_exists = (
        select(report_versions.c.id)
        .where(
            report_versions.c.artifact_id == report_artifacts.c.id,
            report_versions.c.status == "archived",
        )
        .exists()
    )
    filters = [
        report_artifacts.c.company_id == company_id,
        ~archived_version_exists,
    ]
    if report_type is not None:
        filters.append(report_artifacts.c.report_type == report_type)
    statement = (
        select(report_artifacts)
        .where(*filters)
        .order_by(
            report_artifacts.c.generated_at.desc(),
            report_artifacts.c.version_no.desc(),
        )
    )
    if limit is not None:
        # 分页下推到数据库，保证列表页的分类按钮拿到的是“该分类第 N 页”，
        # 而不是“全部报表第一页里的某个分类子集”。
        statement = statement.limit(limit).offset(offset)
    count_statement = select(func.count(report_artifacts.c.id)).where(*filters)
    rows = (
        connection.execute(statement)
        .mappings()
        .all()
    )
    total = int(connection.execute(count_statement).scalar_one())
    return cast(list[RowMapping], list(rows)), total


def archive_report_artifact_row(
    connection: Connection,
    *,
    actor_id: str,
    actor_role: str,
    company_id: str,
    artifact_id: str,
    request_source: str,
) -> RowMapping | None:
    """把报表从普通 Reports 列表归档隐藏。

    Delete 操作不能物理删除已生成的财务快照。这里等效于：
    1. 读取 company-scoped artifact；
    2. 确保它拥有 report_versions 状态行；
    3. 将版本状态更新为 archived；
    4. 写入 audit_logs，便于后续追踪是谁从列表移除了它。
    """

    artifact_row = get_report_artifact_row(
        connection,
        company_id=company_id,
        artifact_id=artifact_id,
    )
    if artifact_row is None:
        return None

    version_row = get_report_version_row_by_artifact_id(connection, artifact_id=artifact_id)
    if version_row is None:
        _create_archive_version_row(
            connection,
            actor_id=actor_id,
            artifact_row=artifact_row,
        )
    else:
        connection.execute(
            report_versions.update()
            .where(report_versions.c.artifact_id == artifact_id)
            .values(status="archived")
        )

    _insert_report_archive_audit_log(
        connection,
        actor_id=actor_id,
        actor_role=actor_role,
        company_id=company_id,
        artifact_id=artifact_id,
        request_source=request_source,
    )
    return artifact_row


def is_report_artifact_archived(connection: Connection, *, artifact_id: str) -> bool:
    """判断 artifact 是否已被 Reports 列表归档隐藏。"""

    status = connection.execute(
        select(report_versions.c.status).where(report_versions.c.artifact_id == artifact_id)
    ).scalar_one_or_none()
    return status == "archived"


def get_active_report_artifact_row(
    connection: Connection,
    *,
    company_id: str,
    artifact_id: str,
) -> RowMapping | None:
    """读取未归档的单个 artifact 快照。

    等效于先调用 `get_report_artifact_row(connection, company_id, artifact_id)`，
    再调用 `is_report_artifact_archived(connection, artifact_id)` 做隐藏判断；这里只把两步
    合并到一条 SQL，避免远程数据库场景下多一次网络往返。
    """

    archived_version_exists = (
        select(report_versions.c.id)
        .where(
            report_versions.c.artifact_id == report_artifacts.c.id,
            report_versions.c.status == "archived",
        )
        .exists()
    )
    return (
        connection.execute(
            select(report_artifacts).where(
                report_artifacts.c.company_id == company_id,
                report_artifacts.c.id == artifact_id,
                ~archived_version_exists,
            )
        )
        .mappings()
        .one_or_none()
    )


def get_report_artifact_row(
    connection: Connection,
    *,
    company_id: str,
    artifact_id: str,
) -> RowMapping | None:
    """读取单个 artifact 快照。"""

    return (
        connection.execute(
            select(report_artifacts).where(
                report_artifacts.c.company_id == company_id,
                report_artifacts.c.id == artifact_id,
            )
        )
        .mappings()
        .one_or_none()
    )


def _create_archive_version_row(
    connection: Connection,
    *,
    actor_id: str,
    artifact_row: RowMapping,
) -> None:
    """为缺少版本账本的 artifact 补一条 archived 状态行。

    本项目当前状态字段放在 report_versions.status 上。少量早期 artifact
    可能只有 report_artifacts 快照；归档时先按现有数据补齐最小版本行，
    避免为了隐藏列表项去物理删除报表快照。
    """

    artifact_id = str(artifact_row["id"])
    snapshot_id = f"snapshot_archive_{artifact_id}"[:96]
    input_digest = hashlib.sha256(
        f"{artifact_id}:{artifact_row['source_version']}".encode()
    ).hexdigest()
    ensure_report_snapshot(
        connection,
        payload={
            "snapshot_id": snapshot_id,
            "company_id": str(artifact_row["company_id"]),
            "period_start": str(artifact_row["period_from"]),
            "period_end": str(artifact_row["period_to"]),
            "report_family": str(artifact_row["report_family"]),
            "input_digest": input_digest,
            "tx_count": 0,
            "created_at": datetime.now(UTC),
        },
    )
    insert_report_version(
        connection,
        payload={
            "id": f"version_archive_{hashlib.sha256(artifact_id.encode()).hexdigest()[:24]}",
            "artifact_id": artifact_id,
            "version_no": int(artifact_row["version_no"]),
            "snapshot_id": snapshot_id,
            "rule_version": f"trace_v{int(artifact_row['trace_version'])}",
            "engine_version": "archive_backfill",
            "status": "archived",
            "created_at": datetime.now(UTC),
            "created_by": actor_id,
        },
    )


def _insert_report_archive_audit_log(
    connection: Connection,
    *,
    actor_id: str,
    actor_role: str,
    company_id: str,
    artifact_id: str,
    request_source: str,
) -> None:
    """写入 Reports 删除/归档审计日志。"""

    connection.execute(
        audit_logs.insert().values(
            id=f"audit_report_archive_{uuid4().hex[:20]}",
            company_id=company_id,
            actor_id=actor_id,
            actor_role=actor_role,
            action="report.archive",
            object_type="report_artifact",
            object_id=artifact_id,
            request_source=request_source,
            job_id=None,
            reason=json.dumps(
                {
                    "schema": "report_archive_audit_v1",
                    "artifact_id": artifact_id,
                    "archive_behavior": "hide_from_reports_list",
                    "preserve_snapshot": True,
                },
                ensure_ascii=False,
                sort_keys=True,
            ),
            created_at=datetime.now(UTC),
        )
    )


def build_period_key(*, period_from: date, period_to: date) -> str:
    """把请求期间规范化成当前最小 artifact period_key。

    目前测试与 runtime 都按“同月 period -> YYYY-MM”约定。
    若后续引入季度/年度 period，只需要在这里扩 period_key 规则，并保持
    artifact 版本唯一键继续成立。
    """

    if period_from.year == period_to.year and period_from.month == period_to.month:
        return f"{period_from.year:04d}-{period_from.month:02d}"
    return f"{period_from.isoformat()}_{period_to.isoformat()}"


def to_utc_datetime(period_value: date, *, end_of_day: bool) -> datetime:
    """把 date 请求参数映射成 UTC datetime，统一供 store 查询使用。"""

    if end_of_day:
        return datetime(
            period_value.year,
            period_value.month,
            period_value.day,
            23,
            59,
            59,
            tzinfo=UTC,
        )
    return datetime(period_value.year, period_value.month, period_value.day, tzinfo=UTC)
