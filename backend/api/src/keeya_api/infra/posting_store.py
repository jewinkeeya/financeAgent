"""Posting/ledger 相关存储访问层。

这一层只负责把 PRD16 里的正式记账链路映射成稳定 SQL 读写：
1. 读取审批单、交易、分类、分摊与 posting template；
2. 维护 `accounting_events`、`approval_posting_links`、`journal_entries`、
   `journal_lines`、`ledger_account_balances` 等正式表；
3. 为应用服务提供最小幂等查询入口，避免业务层自己拼 SQL。

这里不做业务决策。所有模板路由、状态推进、fallback 与口径选择都留在 application 层。
"""

from __future__ import annotations

from calendar import monthrange
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, time
from decimal import ROUND_HALF_UP, Decimal
from hashlib import sha1

from sqlalchemy import (
    BigInteger,
    Date,
    DateTime,
    Integer,
    MetaData,
    SmallInteger,
    Table,
    delete,
    select,
    update,
)
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.utils.posting import build_stable_object_id
from migrations.schema import (
    accounting_events,
    accounting_periods,
    approval_posting_links,
    approval_tickets,
    classifications,
    collection_revenue_links,
    company_accounting_profiles,
    journal_entries,
    journal_lines,
    ledger_account_balances,
    posting_batches,
    posting_rule_templates,
    reconciliation_allocations,
    transactions,
)

_POSTING_RUNTIME_TABLES = {
    "accounting_events": accounting_events,
    "accounting_periods": accounting_periods,
    "approval_posting_links": approval_posting_links,
    "journal_entries": journal_entries,
    "journal_lines": journal_lines,
    "ledger_account_balances": ledger_account_balances,
    "posting_batches": posting_batches,
    "posting_rule_templates": posting_rule_templates,
}

_POSTING_RUNTIME_COLUMN_ALIASES = {
    "accounting_periods": {
        "id": "period_id",
    },
    "approval_posting_links": {
        "id": "link_id",
    },
    "journal_entries": {
        "id": "entry_id",
        "posting_batch_id": "batch_id",
        "total_debit_minor": "total_debit_eur",
        "total_credit_minor": "total_credit_eur",
    },
    "journal_lines": {
        "id": "line_id",
        "debit_amount_minor": "debit_amount_eur",
        "credit_amount_minor": "credit_amount_eur",
    },
    "ledger_account_balances": {
        "id": "balance_id",
        "opening_debit_minor": "opening_debit_eur",
        "opening_credit_minor": "opening_credit_eur",
        "period_debit_minor": "period_debit_eur",
        "period_credit_minor": "period_credit_eur",
        "closing_debit_minor": "closing_debit_eur",
        "closing_credit_minor": "closing_credit_eur",
    },
    "posting_batches": {
        "id": "batch_id",
        "source_event_ids_json": "source_event_ids",
        "template_codes_json": "template_codes",
    },
    "posting_rule_templates": {
        "id": "template_id",
    },
}

_ACCOUNTING_PERIOD_OPTIONAL_DEFAULTS = {
    "closed_by": None,
    "close_reason": None,
    "reopened_by": None,
    "reopen_reason": None,
    "reopened_at": None,
}


def _get_runtime_table(connection: Connection, table_name: str) -> Table:
    """反射 posting 相关运行时表结构。

    中文注释：
    这里故意不用 `migrations.schema` 里的静态 Table 直接做 posting 表读写，
    因为本地 SQLite 测试库和真实 PostgreSQL 运行库当前存在两套列名/类型口径：
    - 测试库仍然是 string id + *_minor；
    - 真实库已经是 bigint id + *_eur / legacy bridge 列名。
    反射真实连接上的表定义后，store 才能在一个边界里完成兼容，而不把分支判断散落到
    application/router 层。
    """

    cache = connection.info.setdefault("posting_runtime_table_cache", {})
    cached = cache.get(table_name)
    if cached is not None:
        return cached
    reflected_metadata = connection.info.setdefault(
        "posting_runtime_metadata",
        MetaData(),
    )
    table = Table(
        table_name,
        reflected_metadata,
        autoload_with=connection,
        extend_existing=True,
    )
    cache[table_name] = table
    return table


def _resolve_runtime_column_name(
    connection: Connection,
    table_name: str,
    canonical_name: str,
) -> str | None:
    runtime_table = _get_runtime_table(connection, table_name)
    if canonical_name in runtime_table.c:
        return canonical_name
    alias = _POSTING_RUNTIME_COLUMN_ALIASES.get(table_name, {}).get(canonical_name)
    if alias is not None and alias in runtime_table.c:
        return alias
    return None


def _resolve_runtime_column(
    connection: Connection,
    table_name: str,
    canonical_name: str,
):
    runtime_column_name = _resolve_runtime_column_name(
        connection,
        table_name,
        canonical_name,
    )
    if runtime_column_name is None:
        return None
    return _get_runtime_table(connection, table_name).c[runtime_column_name]


def _is_integer_like(column) -> bool:
    return isinstance(column.type, (Integer, BigInteger, SmallInteger))


def _is_date_like(column) -> bool:
    return isinstance(column.type, Date) and not isinstance(column.type, DateTime)


def _stable_bigint(value: object) -> int:
    """把字符串业务键映射成稳定 bigint。

    中文注释：
    真实 PostgreSQL 的 posting 链路仍然使用 bigint 主键/外键，但审批单、交易和我们新的
    debug seed 业务对象主键都是字符串。这里统一把“跨表追踪用的稳定字符串 ID”哈希成正整数，
    让 runtime 可以安全落到 legacy bigint 列，同时保证：
    1. 同一个业务键在多张 posting 表里总能映射成同一个 bigint；
    2. 不需要在 debug pipeline 里额外引入一层人工映射表；
    3. SQLite 新结构测试仍然保持原样，不会受影响。
    """

    normalized = str(value)
    if normalized.isdigit():
        return int(normalized)
    digest = sha1(normalized.encode("utf-8"), usedforsecurity=False).digest()
    candidate = int.from_bytes(digest[:8], "big") & ((1 << 63) - 1)
    return candidate or 1


def _stable_short_text(*, prefix: str, value: object, max_length: int) -> str:
    normalized = str(value)
    if len(normalized) <= max_length:
        return normalized
    digest = sha1(normalized.encode("utf-8"), usedforsecurity=False).hexdigest()
    shortened = f"{prefix}{digest}"
    return shortened[:max_length]


def _resolve_accounting_event_runtime_id(
    connection: Connection,
    event_id: object,
) -> object:
    """把 application 层事件 ID 解析成 accounting_events 真实主键值。

    AI 编辑注释：
    legacy PostgreSQL 的 `accounting_events.event_id` 是 bigint，而 application 层回显的是
    `aevt_*` canonical ID。长 `idempotency_key` 会被压缩后存库，导致“按原始 key 生成的
    bigint”与“按压缩 key 回显的 canonical ID 再生成的 bigint”不一致。这里先尝试直接命中
    当前 canonical ID 对应的 bigint；如果没命中，再扫描已存事件的压缩幂等键，找到真正存在的
    父表主键，保证 `journal_entries.source_event_id` 和后续事件更新不会写出悬空外键。
    """

    if event_id is None:
        return None
    runtime_event_id_column = _resolve_runtime_column(
        connection,
        "accounting_events",
        "event_id",
    )
    if runtime_event_id_column is None or not _is_integer_like(runtime_event_id_column):
        return event_id

    candidate_event_id = _stable_bigint(event_id)
    runtime_table = _get_runtime_table(connection, "accounting_events")
    existing_row = (
        connection.execute(
            select(runtime_event_id_column).where(
                runtime_event_id_column == candidate_event_id
            )
        )
        .mappings()
        .one_or_none()
    )
    if existing_row is not None:
        return candidate_event_id

    canonical_event_id = str(event_id)
    idempotency_key_column = runtime_table.c.get("idempotency_key")
    if idempotency_key_column is None:
        return candidate_event_id
    for row in (
        connection.execute(
            select(runtime_event_id_column, idempotency_key_column).where(
                idempotency_key_column.is_not(None)
            )
        )
        .mappings()
        .all()
    ):
        if build_stable_object_id("aevt_", row[idempotency_key_column.name]) == canonical_event_id:
            return row[runtime_event_id_column.name]
    return candidate_event_id


def _minor_to_eur_decimal(value: object) -> Decimal:
    minor_value = Decimal(str(value))
    return (minor_value / Decimal("100")).quantize(
        Decimal("0.01"),
        rounding=ROUND_HALF_UP,
    )


def _eur_to_minor_int(value: object) -> int:
    eur_value = Decimal(str(value))
    return int((eur_value * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _normalize_datetime_like(value: object) -> object:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)
    if isinstance(value, date):
        return datetime.combine(value, time.min, tzinfo=UTC)
    return value


def _serialize_runtime_value(
    connection: Connection,
    table_name: str,
    canonical_name: str,
    actual_name: str,
    value: object,
) -> object:
    """按真实列类型把 canonical 值转成可写入 runtime 表的值。"""

    if value is None:
        return None
    runtime_column = _get_runtime_table(connection, table_name).c[actual_name]
    if actual_name.endswith("_eur"):
        return _minor_to_eur_decimal(value)
    if _is_integer_like(runtime_column):
        return _stable_bigint(value)
    if (
        canonical_name == "idempotency_key"
        and hasattr(runtime_column.type, "length")
        and runtime_column.type.length is not None
    ):
        # 中文注释：
        # 真实 PostgreSQL 的 legacy `accounting_events.idempotency_key` 只有 128 长度，
        # 但新 settlement 组合键可能超过这个上限。这里把超长业务键压缩成稳定摘要，
        # 保证：
        # 1. prepare / run / rebuild 查询都会命中同一个键；
        # 2. 不会因为 runtime 库长度较短而在真实调试链路上再次 500。
        return _stable_short_text(
            prefix="idem_",
            value=value,
            max_length=runtime_column.type.length,
        )
    if _is_date_like(runtime_column):
        normalized_datetime = _normalize_datetime_like(value)
        if isinstance(normalized_datetime, datetime):
            return normalized_datetime.date()
        if isinstance(normalized_datetime, date):
            return normalized_datetime
    if canonical_name == "amount_minor" and table_name == "accounting_events":
        # 中文注释：
        # 真实库里 `accounting_events.amount_minor` 目前是 `NUMERIC(18, 2)`，
        # 但它表达的仍然是“分”而不是“欧元”。这里显式写成整分值的 Decimal，
        # 避免被数据库驱动当成浮点再做二次格式化。
        return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return value


def _prepare_runtime_values(
    connection: Connection,
    table_name: str,
    values: Mapping[str, object],
) -> dict[str, object]:
    """把 canonical payload 映射成当前 runtime 表真正存在的列集合。"""

    runtime_table = _get_runtime_table(connection, table_name)
    prepared: dict[str, object] = {}
    for canonical_name, value in values.items():
        actual_name = _resolve_runtime_column_name(connection, table_name, canonical_name)
        if actual_name is None or actual_name not in runtime_table.c:
            continue
        if table_name == "journal_entries" and canonical_name == "source_event_id":
            # AI 编辑注释：
            # `journal_entries.source_event_id` 是真实 FK，不能简单把回显用的 canonical
            # `aevt_*` 再 hash 一次；长幂等键压缩后会造成父子表 bigint 分叉。
            # 这里统一反查父表已存在的 runtime event_id，覆盖 1:1、N:1 与旧草稿重跑场景。
            prepared[actual_name] = _resolve_accounting_event_runtime_id(connection, value)
            continue
        prepared[actual_name] = _serialize_runtime_value(
            connection,
            table_name,
            canonical_name,
            actual_name,
            value,
        )

    if table_name == "accounting_periods":
        # 中文注释：
        # 真实 PostgreSQL 期间表要求 `period_from/period_to`，但较新的 sqlite/runtime
        # 口径只靠 `period_key` 推导。这里在 store 侧补齐自然月区间，确保 posting gate
        # 在两套库结构上都能稳定运行，而不需要 application 再感知底层差异。
        period_key = values.get("period_key")
        if (
            isinstance(period_key, str)
            and "period_from" in runtime_table.c
            and "period_to" in runtime_table.c
        ):
            year, month = _parse_period_key(period_key)
            prepared.setdefault("period_from", date(year, month, 1))
            prepared.setdefault("period_to", date(year, month, monthrange(year, month)[1]))

    if table_name == "accounting_events":
        # 中文注释：
        # legacy PostgreSQL 的 `accounting_events` 同时要求 `amount_eur` 非空，
        # 但新 runtime/application 只传 canonical `amount_minor`。
        # 这里补一份欧元列，保证 prepare 在真实库上不会先因为金额列名差异失败。
        if (
            "amount_eur" in runtime_table.c
            and "amount_eur" not in prepared
            and values.get("amount_minor") is not None
        ):
            prepared["amount_eur"] = _minor_to_eur_decimal(values["amount_minor"])
        source_type_value = values.get("source_type")
        if isinstance(source_type_value, str) and "source_type" in runtime_table.c:
            # 中文注释：
            # 09.05 已通过 migration 把 `allocation_group` 纳入正式 source_type。
            # 这里只保留旧调用方传入 `transaction` / `journal_entry` 时的命名收敛，
            # 不再把 settlement 的 allocation_group 折叠成 bank_transaction，
            # 否则清账事件会丢失金额分摊这个正式真相源。
            normalized_source_type = {
                "transaction": "bank_transaction",
                "journal_entry": "manual_adjustment",
            }.get(source_type_value, source_type_value)
            prepared["source_type"] = normalized_source_type
            if normalized_source_type == "bank_transaction":
                payload_json = values.get("payload_json")
                transaction_id_override = None
                if isinstance(payload_json, Mapping):
                    if payload_json.get("transaction_id") is not None:
                        transaction_id_override = payload_json["transaction_id"]
                    else:
                        bank_transaction_ids = payload_json.get("bank_transaction_ids")
                        if isinstance(bank_transaction_ids, list) and bank_transaction_ids:
                            transaction_id_override = bank_transaction_ids[0]
                if transaction_id_override is not None and "source_id" in runtime_table.c:
                    prepared["source_id"] = _serialize_runtime_value(
                        connection,
                        "accounting_events",
                        "source_id",
                        "source_id",
                        transaction_id_override,
                    )
        actual_event_id_column_name = _resolve_runtime_column_name(
            connection,
            "accounting_events",
            "event_id",
        )
        actual_idempotency_key_column_name = _resolve_runtime_column_name(
            connection,
            "accounting_events",
            "idempotency_key",
        )
        if (
            actual_event_id_column_name is not None
            and actual_idempotency_key_column_name is not None
            and actual_event_id_column_name in prepared
            and actual_idempotency_key_column_name in prepared
            and _is_integer_like(runtime_table.c[actual_event_id_column_name])
        ):
            # AI 编辑注释：
            # 新写入 legacy bigint 事件时，以“实际存库后的 idempotency_key”生成 event_id。
            # 这样即便长 key 被压缩，读路径按压缩 key 回显出的 canonical `aevt_*`，也能和
            # 后续 `journal_entries.source_event_id` 使用同一套 bigint，避免 FK 分叉。
            prepared[actual_event_id_column_name] = _stable_bigint(
                build_stable_object_id(
                    "aevt_",
                    prepared[actual_idempotency_key_column_name],
                )
            )
        if "period_id" in runtime_table.c and "period_id" not in prepared:
            accounting_date = _normalize_datetime_like(values.get("accounting_date"))
            company_id = values.get("company_id")
            if isinstance(accounting_date, datetime) and isinstance(company_id, str):
                period_row = get_accounting_period(
                    connection,
                    company_id=company_id,
                    period_key=accounting_date.strftime("%Y-%m"),
                )
                if period_row is not None:
                    prepared["period_id"] = _serialize_runtime_value(
                        connection,
                        "accounting_events",
                        "period_id",
                        "period_id",
                        period_row["id"],
                    )

    if table_name == "posting_batches":
        # 中文注释：
        # 真实 PostgreSQL 要求 `created_by` 非空；而新 runtime 允许 actor 为空。
        # 这里保底写成 `system`，避免 debug/重试场景只因为调用方没有显式 actor
        # 就把整笔过账事务卡在 batch 元数据这一层。
        prepared.setdefault("created_by", str(values.get("created_by") or "system"))
        if "posted_at" in runtime_table.c and "posted_at" not in prepared:
            prepared["posted_at"] = values.get("created_at") or values.get("updated_at")

    if table_name == "approval_posting_links" and isinstance(values.get("ticket_type"), str):
        # 中文注释：
        # 新项目 schema 中 `approval_posting_links.ticket_type` 直接承接
        # `approval_tickets.ticket_type` 的正式业务枚举；这里不再折叠成旧的
        # `payment / collection` 桥接大类，避免数据库真相与 application 口径分叉。
        prepared["ticket_type"] = str(values["ticket_type"])
    return prepared


def _normalize_runtime_row(
    connection: Connection,
    table_name: str,
    row: Mapping[str, object] | None,
    *,
    context: Mapping[str, object] | None = None,
) -> Mapping[str, object] | None:
    """把真实 runtime 行标准化回当前 application 层使用的 canonical 口径。"""

    if row is None:
        return None
    normalized = dict(row)
    for canonical_name, actual_name in _POSTING_RUNTIME_COLUMN_ALIASES.get(table_name, {}).items():
        if canonical_name not in normalized and actual_name in normalized:
            normalized[canonical_name] = normalized[actual_name]

    if table_name == "accounting_events":
        normalized["accounting_date"] = _normalize_datetime_like(normalized.get("accounting_date"))
        if "amount_minor" in normalized and normalized["amount_minor"] is not None:
            normalized["amount_minor"] = int(Decimal(str(normalized["amount_minor"])))
        event_id = normalized.get("event_id")
        if (
            normalized.get("idempotency_key") is not None
            and _is_integer_like(
                _resolve_runtime_column(connection, "accounting_events", "event_id")
            )
            and not str(event_id).startswith("aevt_")
        ):
            normalized["event_id"] = build_stable_object_id(
                "aevt_",
                normalized["idempotency_key"],
            )
        payload_json = normalized.get("payload_json")
        if isinstance(payload_json, Mapping):
            source_id_override = None
            event_type = str(normalized.get("event_type") or "")
            source_type = str(normalized.get("source_type") or "")
            if (
                payload_json.get("allocation_group_id") is not None
                and ("settlement" in event_type or "collection" in event_type)
            ):
                source_id_override = payload_json.get("allocation_group_id")
            elif source_type == "approval_ticket":
                source_id_override = payload_json.get("ticket_id")
            else:
                source_id_override = payload_json.get("transaction_id")
                if source_id_override is None:
                    bank_transaction_ids = payload_json.get("bank_transaction_ids")
                    if isinstance(bank_transaction_ids, list) and bank_transaction_ids:
                        source_id_override = bank_transaction_ids[0]
            if source_id_override is not None:
                normalized["source_id"] = str(source_id_override)

    if table_name == "accounting_periods":
        if _is_integer_like(_resolve_runtime_column(connection, "accounting_periods", "id")):
            normalized["id"] = build_stable_object_id(
                "period_",
                normalized["company_id"],
                normalized["period_key"],
            )
        for field_name, fallback_value in _ACCOUNTING_PERIOD_OPTIONAL_DEFAULTS.items():
            normalized.setdefault(field_name, fallback_value)

    if table_name == "approval_posting_links":
        ticket_id_override = None
        if context is not None and context.get("ticket_id") is not None:
            ticket_id_override = str(context["ticket_id"])
        elif normalized.get("ticket_id") is not None and not str(normalized["ticket_id"]).isdigit():
            ticket_id_override = str(normalized["ticket_id"])
        if ticket_id_override is not None:
            normalized["ticket_id"] = ticket_id_override
        if context is not None and context.get("ticket_type") is not None:
            normalized["ticket_type"] = str(context["ticket_type"])
        elif normalized.get("ticket_type") is not None:
            # 中文注释：
            # 读取无调用上下文的历史/调试行时也保持库内正式 ticket_type 原样返回；
            # 旧 `payment -> vendor_payment`、`collection -> customer_collection` 的猜测映射
            # 已不符合新项目表结构，不能继续在读路径静默改写。
            normalized["ticket_type"] = str(normalized["ticket_type"])
        if normalized.get("ticket_id") is not None:
            normalized["id"] = build_stable_object_id(
                "plink_",
                normalized["company_id"],
                normalized["ticket_id"],
                normalized["ticket_type"],
            )
        normalized.setdefault("payment_execution_ref", None)
        normalized.setdefault("approval_display_ref", normalized.get("ticket_id"))
        normalized.setdefault("bank_reference_json", None)

    if table_name == "posting_batches":
        batch_code = normalized.get("batch_code")
        if (
            _is_integer_like(_resolve_runtime_column(connection, "posting_batches", "id"))
            and isinstance(batch_code, str)
            and batch_code.startswith("pbatch_")
        ):
            normalized["id"] = batch_code
        elif normalized.get("id") is not None:
            normalized["id"] = str(normalized["id"])

    if table_name == "journal_entries":
        normalized["entry_date"] = _normalize_datetime_like(normalized.get("entry_date"))
        if "total_debit_minor" in normalized and normalized["total_debit_minor"] is not None:
            normalized["total_debit_minor"] = _eur_to_minor_int(normalized["total_debit_minor"])
        if "total_credit_minor" in normalized and normalized["total_credit_minor"] is not None:
            normalized["total_credit_minor"] = _eur_to_minor_int(normalized["total_credit_minor"])
        source_event_override = None
        if context is not None and context.get("source_event_id") is not None:
            source_event_override = str(context["source_event_id"])
        elif (
            normalized.get("source_event_id") is not None
            and _is_integer_like(
                _resolve_runtime_column(connection, "journal_entries", "source_event_id")
            )
        ):
            source_event_override = _load_stable_accounting_event_id(
                connection,
                normalized["source_event_id"],
            )
        if source_event_override is not None:
            normalized["source_event_id"] = source_event_override
        if (
            normalized.get("source_event_id") is not None
            and _is_integer_like(_resolve_runtime_column(connection, "journal_entries", "id"))
        ):
            normalized["id"] = build_stable_object_id(
                "jentry_",
                normalized["source_event_id"],
            )

    if table_name == "journal_lines":
        if "debit_amount_minor" in normalized and normalized["debit_amount_minor"] is not None:
            normalized["debit_amount_minor"] = _eur_to_minor_int(normalized["debit_amount_minor"])
        if "credit_amount_minor" in normalized and normalized["credit_amount_minor"] is not None:
            normalized["credit_amount_minor"] = _eur_to_minor_int(normalized["credit_amount_minor"])
        if context is not None and context.get("entry_id") is not None:
            normalized["entry_id"] = str(context["entry_id"])
        if (
            normalized.get("entry_id") is not None
            and _is_integer_like(_resolve_runtime_column(connection, "journal_lines", "id"))
        ):
            normalized["id"] = build_stable_object_id(
                "jline_",
                normalized["entry_id"],
                normalized["line_no"],
            )

    if table_name == "ledger_account_balances":
        for field_name in (
            "opening_debit_minor",
            "opening_credit_minor",
            "period_debit_minor",
            "period_credit_minor",
            "closing_debit_minor",
            "closing_credit_minor",
        ):
            if field_name in normalized and normalized[field_name] is not None:
                normalized[field_name] = _eur_to_minor_int(normalized[field_name])
        if _is_integer_like(_resolve_runtime_column(connection, "ledger_account_balances", "id")):
            normalized["id"] = build_stable_object_id(
                "lbal_",
                normalized["company_id"],
                normalized["fiscal_year"],
                normalized["period_key"],
                normalized["pcg_code"],
            )

    if table_name == "posting_rule_templates" and normalized.get("id") is not None:
        normalized["id"] = str(normalized["id"])

    return normalized


def _load_stable_accounting_event_id(connection: Connection, actual_event_id: object) -> str:
    """按真实库里的 numeric event_id 反查 canonical 稳定事件 ID。"""

    runtime_table = _get_runtime_table(connection, "accounting_events")
    runtime_event_id_column = _resolve_runtime_column(connection, "accounting_events", "event_id")
    row = (
        connection.execute(
            select(runtime_table.c.idempotency_key).where(
                runtime_event_id_column == _serialize_runtime_value(
                    connection,
                    "accounting_events",
                    "event_id",
                    runtime_event_id_column.name,
                    actual_event_id,
                )
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None or row.get("idempotency_key") is None:
        return str(actual_event_id)
    return build_stable_object_id("aevt_", row["idempotency_key"])


def _parse_period_key(period_key: str) -> tuple[int, int]:
    year_text, month_text = period_key.split("-", maxsplit=1)
    return int(year_text), int(month_text)


def _one_or_none_runtime_row(
    connection: Connection,
    statement,
    *,
    table_name: str,
    context: Mapping[str, object] | None = None,
) -> RowMapping | None:
    return _normalize_runtime_row(
        connection,
        table_name,
        connection.execute(statement).mappings().one_or_none(),
        context=context,
    )


def _all_runtime_rows(
    connection: Connection,
    statement,
    *,
    table_name: str,
    context: Mapping[str, object] | None = None,
) -> list[RowMapping]:
    return [
        _normalize_runtime_row(connection, table_name, row, context=context)
        for row in connection.execute(statement).mappings().all()
    ]


def get_company_profile(connection: Connection, company_id: str) -> RowMapping | None:
    """读取公司会计画像，用于 posting 前的币种与制度边界校验。"""

    return (
        connection.execute(
            select(company_accounting_profiles).where(
                company_accounting_profiles.c.company_id == company_id
            )
        )
        .mappings()
        .one_or_none()
    )


def get_accounting_period(
    connection: Connection,
    *,
    company_id: str,
    period_key: str,
) -> RowMapping | None:
    """按 `company_id + period_key` 读取会计期间。"""

    runtime_table = _get_runtime_table(connection, "accounting_periods")
    return _one_or_none_runtime_row(
        connection,
        select(runtime_table).where(
            runtime_table.c.company_id == company_id,
            runtime_table.c.period_key == period_key,
        ),
        table_name="accounting_periods",
    )


def upsert_accounting_period(
    connection: Connection,
    *,
    period_id: str,
    values: Mapping[str, object],
) -> RowMapping:
    """按 period 主键写入或更新会计期间记录。"""

    runtime_table = _get_runtime_table(connection, "accounting_periods")
    actual_values = _prepare_runtime_values(connection, "accounting_periods", values)
    existing = (
        connection.execute(
            select(runtime_table).where(
                runtime_table.c.company_id == values["company_id"],
                runtime_table.c.period_key == values["period_key"],
            )
        )
        .mappings()
        .one_or_none()
    )
    if existing is None:
        actual_period_id_column_name = _resolve_runtime_column_name(
            connection,
            "accounting_periods",
            "id",
        )
        if actual_period_id_column_name is not None:
            actual_values.setdefault(
                actual_period_id_column_name,
                _serialize_runtime_value(
                    connection,
                    "accounting_periods",
                    "id",
                    actual_period_id_column_name,
                    period_id,
                ),
            )
        connection.execute(runtime_table.insert().values(**actual_values))
    else:
        connection.execute(
            update(runtime_table)
            .where(
                _resolve_runtime_column(connection, "accounting_periods", "id")
                == existing[_resolve_runtime_column_name(connection, "accounting_periods", "id")]
            )
            .values(**actual_values)
        )
    return _one_or_none_runtime_row(
        connection,
        select(runtime_table).where(
            runtime_table.c.company_id == values["company_id"],
            runtime_table.c.period_key == values["period_key"],
        ),
        table_name="accounting_periods",
    )


def insert_posting_batch(connection: Connection, *, values: Mapping[str, object]) -> RowMapping:
    """插入一次正式 posting run 的 batch 锚点。"""

    runtime_table = _get_runtime_table(connection, "posting_batches")
    actual_values = _prepare_runtime_values(connection, "posting_batches", values)
    connection.execute(runtime_table.insert().values(**actual_values))
    return _one_or_none_runtime_row(
        connection,
        select(runtime_table).where(runtime_table.c.batch_code == values["batch_code"]),
        table_name="posting_batches",
        context={"id": values["id"]},
    )


def get_posting_batch(
    connection: Connection,
    *,
    posting_batch_id: str,
) -> RowMapping | None:
    """按 batch ID 读取 posting batch。"""

    runtime_table = _get_runtime_table(connection, "posting_batches")
    runtime_id_column = _resolve_runtime_column(connection, "posting_batches", "id")
    return _one_or_none_runtime_row(
        connection,
        select(runtime_table).where(
            (runtime_id_column == _serialize_runtime_value(
                connection,
                "posting_batches",
                "id",
                runtime_id_column.name,
                posting_batch_id,
            ))
            | (runtime_table.c.batch_code == posting_batch_id)
        ),
        table_name="posting_batches",
        context={"id": posting_batch_id},
    )


def get_approval_ticket(
    connection: Connection,
    *,
    company_id: str,
    ticket_id: str,
) -> RowMapping | None:
    """读取单张审批单，用于 approval-backed posting 主链。"""

    return (
        connection.execute(
            select(approval_tickets).where(
                approval_tickets.c.company_id == company_id,
                approval_tickets.c.id == ticket_id,
            )
        )
        .mappings()
        .one_or_none()
    )


def get_approval_by_transaction(
    connection: Connection,
    *,
    company_id: str,
    transaction_id: str,
) -> RowMapping | None:
    """按已匹配流水反查审批单。"""

    return (
        connection.execute(
            select(approval_tickets).where(
                approval_tickets.c.company_id == company_id,
                approval_tickets.c.matched_transaction_id == transaction_id,
            )
        )
        .mappings()
        .one_or_none()
    )


def get_transaction(
    connection: Connection,
    *,
    company_id: str,
    transaction_id: str,
) -> RowMapping | None:
    """读取银行流水主记录。"""

    return (
        connection.execute(
            select(transactions).where(
                transactions.c.company_id == company_id,
                transactions.c.id == transaction_id,
            )
        )
        .mappings()
        .one_or_none()
    )


def get_classification_for_transaction(
    connection: Connection,
    *,
    company_id: str,
    transaction_id: str,
) -> RowMapping | None:
    """读取流水对应的分类结果。"""

    return (
        connection.execute(
            select(classifications).where(
                classifications.c.company_id == company_id,
                classifications.c.transaction_id == transaction_id,
            )
        )
        .mappings()
        .one_or_none()
    )


def list_confirmed_allocations_for_transaction(
    connection: Connection,
    *,
    company_id: str,
    transaction_id: str,
) -> list[RowMapping]:
    return list(
        connection.execute(
            select(reconciliation_allocations).where(
                reconciliation_allocations.c.company_id == company_id,
                reconciliation_allocations.c.bank_transaction_id == transaction_id,
                reconciliation_allocations.c.status == "confirmed",
            )
        )
        .mappings()
        .all()
    )


def list_allocations_for_group(
    connection: Connection,
    *,
    company_id: str,
    allocation_group_id: str,
) -> list[RowMapping]:
    return list(
        connection.execute(
            select(reconciliation_allocations).where(
                reconciliation_allocations.c.company_id == company_id,
                reconciliation_allocations.c.allocation_group_id == allocation_group_id,
                reconciliation_allocations.c.status == "confirmed",
            )
        )
        .mappings()
        .all()
    )


def list_collection_revenue_links_for_collection_ticket(
    connection: Connection,
    *,
    company_id: str,
    collection_ticket_id: str,
) -> list[RowMapping]:
    """读取当前收款审批单关联的全部 revenue bridge rows。

    这里故意只暴露 ticket-pair bridge，不返回 amount / allocation / posting refs，
    因为这些事实分别由 `reconciliation_allocations` 与 `approval_posting_links`
    继续独立承载。store helper 的职责只是把 bridge 真相源按票据维度稳定读出来。
    """

    return list(
        connection.execute(
            select(collection_revenue_links)
            .where(
                collection_revenue_links.c.company_id == company_id,
                collection_revenue_links.c.collection_ticket_id == collection_ticket_id,
            )
            .order_by(
                collection_revenue_links.c.linked_at.desc(),
                collection_revenue_links.c.id.desc(),
            )
        )
        .mappings()
        .all()
    )


def list_collection_revenue_links_for_revenue_ticket(
    connection: Connection,
    *,
    company_id: str,
    revenue_ticket_id: str,
) -> list[RowMapping]:
    """读取当前收入审批单关联的全部 collection bridge rows。"""

    return list(
        connection.execute(
            select(collection_revenue_links)
            .where(
                collection_revenue_links.c.company_id == company_id,
                collection_revenue_links.c.revenue_ticket_id == revenue_ticket_id,
            )
            .order_by(
                collection_revenue_links.c.linked_at.desc(),
                collection_revenue_links.c.id.desc(),
            )
        )
        .mappings()
        .all()
    )


def get_collection_revenue_link(
    connection: Connection,
    *,
    company_id: str,
    collection_ticket_id: str,
    revenue_ticket_id: str,
) -> RowMapping | None:
    """按唯一 pair 读取 bridge row，保证幂等写入能够先看见已有记录。"""

    return (
        connection.execute(
            select(collection_revenue_links).where(
                collection_revenue_links.c.company_id == company_id,
                collection_revenue_links.c.collection_ticket_id == collection_ticket_id,
                collection_revenue_links.c.revenue_ticket_id == revenue_ticket_id,
            )
        )
        .mappings()
        .one_or_none()
    )


def upsert_collection_revenue_link(
    connection: Connection,
    *,
    link_id: str,
    values: Mapping[str, object],
) -> RowMapping:
    """按 ticket pair 做最小幂等 upsert。

    当前 bridge 的 canonical grain 是 `(company_id, collection_ticket_id, revenue_ticket_id)`。
    这里不提供按金额、allocation group 或 posting refs 的更新入口，避免调用方误把
    bridge helper 当成第二套 allocation/posting truth。
    """

    existing = get_collection_revenue_link(
        connection,
        company_id=str(values["company_id"]),
        collection_ticket_id=str(values["collection_ticket_id"]),
        revenue_ticket_id=str(values["revenue_ticket_id"]),
    )
    if existing is None:
        connection.execute(collection_revenue_links.insert().values(id=link_id, **values))
        row_id = link_id
    else:
        connection.execute(
            update(collection_revenue_links)
            .where(collection_revenue_links.c.id == existing["id"])
            .values(**values)
        )
        row_id = str(existing["id"])
    return (
        connection.execute(
            select(collection_revenue_links).where(collection_revenue_links.c.id == row_id)
        )
        .mappings()
        .one()
    )


def get_posting_link_by_ticket(
    connection: Connection,
    *,
    company_id: str,
    ticket_id: str,
) -> RowMapping | None:
    """按审批单读取 posting bridge 记录。"""

    runtime_table = _get_runtime_table(connection, "approval_posting_links")
    runtime_ticket_id_column = _resolve_runtime_column(
        connection,
        "approval_posting_links",
        "ticket_id",
    )
    return _one_or_none_runtime_row(
        connection,
        select(runtime_table).where(
            runtime_table.c.company_id == company_id,
            runtime_ticket_id_column == _serialize_runtime_value(
                connection,
                "approval_posting_links",
                "ticket_id",
                runtime_ticket_id_column.name,
                ticket_id,
            ),
        ),
        table_name="approval_posting_links",
        context={"ticket_id": ticket_id},
    )


def upsert_posting_link(
    connection: Connection,
    *,
    link_id: str,
    values: Mapping[str, object],
) -> RowMapping:
    """按稳定 `link_id` 写入或更新审批到过账的桥接记录。"""

    runtime_table = _get_runtime_table(connection, "approval_posting_links")
    actual_values = _prepare_runtime_values(connection, "approval_posting_links", values)
    existing = (
        connection.execute(
            select(runtime_table).where(
                runtime_table.c.company_id == values["company_id"],
                _resolve_runtime_column(connection, "approval_posting_links", "ticket_id")
                == _serialize_runtime_value(
                    connection,
                    "approval_posting_links",
                    "ticket_id",
                    _resolve_runtime_column(connection, "approval_posting_links", "ticket_id").name,
                    values["ticket_id"],
                ),
            )
        )
        .mappings()
        .one_or_none()
    )
    if existing is None:
        actual_id_column_name = _resolve_runtime_column_name(
            connection,
            "approval_posting_links",
            "id",
        )
        if actual_id_column_name is not None:
            actual_values.setdefault(
                actual_id_column_name,
                _serialize_runtime_value(
                    connection,
                    "approval_posting_links",
                    "id",
                    actual_id_column_name,
                    link_id,
                ),
            )
        connection.execute(runtime_table.insert().values(**actual_values))
    else:
        connection.execute(
            update(runtime_table)
            .where(
                _resolve_runtime_column(connection, "approval_posting_links", "id")
                == existing[
                    _resolve_runtime_column_name(
                        connection,
                        "approval_posting_links",
                        "id",
                    )
                ]
            )
            .values(**actual_values)
        )
    return _one_or_none_runtime_row(
        connection,
        select(runtime_table).where(
            runtime_table.c.company_id == values["company_id"],
            _resolve_runtime_column(connection, "approval_posting_links", "ticket_id")
            == _serialize_runtime_value(
                connection,
                "approval_posting_links",
                "ticket_id",
                _resolve_runtime_column(connection, "approval_posting_links", "ticket_id").name,
                values["ticket_id"],
            ),
        ),
        table_name="approval_posting_links",
        context={
            "ticket_id": values["ticket_id"],
            "ticket_type": values["ticket_type"],
        },
    )


def get_accounting_event_by_idempotency_key(
    connection: Connection,
    *,
    idempotency_key: str,
) -> RowMapping | None:
    """按幂等键读取会计事件草稿或已过账事件。"""

    runtime_table = _get_runtime_table(connection, "accounting_events")
    return _one_or_none_runtime_row(
        connection,
        select(runtime_table).where(
            runtime_table.c.idempotency_key
            == _serialize_runtime_value(
                connection,
                "accounting_events",
                "idempotency_key",
                "idempotency_key",
                idempotency_key,
            )
        ),
        table_name="accounting_events",
    )


def update_accounting_event(
    connection: Connection,
    *,
    event_id: str,
    values: Mapping[str, object],
) -> RowMapping:
    """更新单条会计事件并返回最新行。"""

    runtime_table = _get_runtime_table(connection, "accounting_events")
    runtime_event_id_column = _resolve_runtime_column(connection, "accounting_events", "event_id")
    actual_values = _prepare_runtime_values(connection, "accounting_events", values)
    actual_event_id = _resolve_accounting_event_runtime_id(connection, event_id)
    connection.execute(
        update(runtime_table)
        .where(
            runtime_event_id_column == actual_event_id
        )
        .values(**actual_values)
    )
    return _one_or_none_runtime_row(
        connection,
        select(runtime_table).where(
            runtime_table.c.idempotency_key
            == _serialize_runtime_value(
                connection,
                "accounting_events",
                "idempotency_key",
                "idempotency_key",
                values["idempotency_key"],
            )
        )
        if "idempotency_key" in values
        else select(runtime_table).where(
            runtime_event_id_column == actual_event_id
        ),
        table_name="accounting_events",
    )


def insert_accounting_event(connection: Connection, *, values: Mapping[str, object]) -> RowMapping:
    """插入新的会计事件草稿。"""

    runtime_table = _get_runtime_table(connection, "accounting_events")
    actual_values = _prepare_runtime_values(connection, "accounting_events", values)
    connection.execute(runtime_table.insert().values(**actual_values))
    return _one_or_none_runtime_row(
        connection,
        select(runtime_table).where(
            runtime_table.c.idempotency_key
            == _serialize_runtime_value(
                connection,
                "accounting_events",
                "idempotency_key",
                "idempotency_key",
                values["idempotency_key"],
            )
        ),
        table_name="accounting_events",
    )


def get_posting_rule_template(
    connection: Connection,
    *,
    company_id: str,
    template_code: str,
) -> RowMapping | None:
    """读取启用中的 posting 模板。"""

    runtime_table = _get_runtime_table(connection, "posting_rule_templates")
    return _one_or_none_runtime_row(
        connection,
        select(runtime_table).where(
            runtime_table.c.company_id == company_id,
            runtime_table.c.template_code == template_code,
            runtime_table.c.is_active.is_(True),
        ),
        table_name="posting_rule_templates",
    )


def get_journal_entry_by_source_event(
    connection: Connection,
    *,
    company_id: str,
    source_event_id: str,
) -> RowMapping | None:
    """按 source_event 反查正式凭证，用于过账幂等复用。"""

    runtime_table = _get_runtime_table(connection, "journal_entries")
    runtime_source_event_id_column = _resolve_runtime_column(
        connection,
        "journal_entries",
        "source_event_id",
    )
    actual_source_event_id = _resolve_accounting_event_runtime_id(
        connection,
        source_event_id,
    )
    return _one_or_none_runtime_row(
        connection,
        select(runtime_table).where(
            runtime_table.c.company_id == company_id,
            runtime_source_event_id_column == actual_source_event_id,
        ),
        table_name="journal_entries",
        context={"source_event_id": source_event_id},
    )


def insert_journal_entry(connection: Connection, *, values: Mapping[str, object]) -> RowMapping:
    # 这些 store helper 只要求“可按 key 读取并展开为 SQL values 的映射”，
    # 不要求调用方一定传入可变 dict。
    # 把类型边界放宽为 Mapping 后，业务层就能安全传递经过类型收敛的 payload，
    # 同时不改变任何运行时 SQL 行为。
    runtime_table = _get_runtime_table(connection, "journal_entries")
    actual_values = _prepare_runtime_values(connection, "journal_entries", values)
    connection.execute(runtime_table.insert().values(**actual_values))
    return get_journal_entry_by_source_event(
        connection,
        company_id=str(values["company_id"]),
        source_event_id=str(values["source_event_id"]),
    )


def insert_journal_lines(
    connection: Connection,
    *,
    values: Sequence[Mapping[str, object]],
) -> list[RowMapping]:
    """批量插入凭证分录，并按行号返回最新结果。"""

    runtime_table = _get_runtime_table(connection, "journal_lines")
    if values:
        connection.execute(
            runtime_table.insert(),
            [
                _prepare_runtime_values(connection, "journal_lines", value_mapping)
                for value_mapping in values
            ],
        )
    entry_id = str(values[0]["entry_id"]) if values else ""
    return list_journal_lines(connection, entry_id=entry_id)


def list_journal_lines(connection: Connection, *, entry_id: str) -> list[RowMapping]:
    """按凭证 ID 读取分录行。"""

    runtime_table = _get_runtime_table(connection, "journal_lines")
    runtime_entry_id_column = _resolve_runtime_column(connection, "journal_lines", "entry_id")
    return _all_runtime_rows(
        connection,
        select(runtime_table)
        .where(
            runtime_entry_id_column
            == _serialize_runtime_value(
                connection,
                "journal_lines",
                "entry_id",
                runtime_entry_id_column.name,
                entry_id,
            )
        )
        .order_by(runtime_table.c.line_no.asc()),
        table_name="journal_lines",
        context={"entry_id": entry_id},
    )


def list_posted_lines_for_period(
    connection: Connection,
    *,
    company_id: str,
    period_start: datetime,
    period_end: datetime,
    pcg_codes: Sequence[str],
) -> list[RowMapping]:
    """读取指定期间、指定科目的已过账分录行。"""

    if not pcg_codes:
        return []
    runtime_entries = _get_runtime_table(connection, "journal_entries")
    runtime_lines = _get_runtime_table(connection, "journal_lines")
    entry_date_column = runtime_entries.c.entry_date
    debit_amount_column = _resolve_runtime_column(connection, "journal_lines", "debit_amount_minor")
    credit_amount_column = _resolve_runtime_column(
        connection,
        "journal_lines",
        "credit_amount_minor",
    )
    rows = (
        connection.execute(
            select(
                entry_date_column.label("entry_date"),
                runtime_lines.c.pcg_code.label("pcg_code"),
                debit_amount_column.label("debit_amount_runtime"),
                credit_amount_column.label("credit_amount_runtime"),
            )
            .select_from(
                runtime_entries.join(
                    runtime_lines,
                    _resolve_runtime_column(connection, "journal_lines", "entry_id")
                    == _resolve_runtime_column(connection, "journal_entries", "id"),
                )
            )
            .where(
                runtime_entries.c.company_id == company_id,
                runtime_entries.c.status == "posted",
                entry_date_column >= _serialize_runtime_value(
                    connection,
                    "journal_entries",
                    "entry_date",
                    entry_date_column.name,
                    period_start,
                ),
                entry_date_column < _serialize_runtime_value(
                    connection,
                    "journal_entries",
                    "entry_date",
                    entry_date_column.name,
                    period_end,
                ),
                runtime_lines.c.pcg_code.in_(list(pcg_codes)),
            )
        )
        .mappings()
        .all()
    )
    return [
        {
            "entry_date": _normalize_datetime_like(row["entry_date"]),
            "pcg_code": row["pcg_code"],
            "debit_amount_minor": (
                _eur_to_minor_int(row["debit_amount_runtime"])
                if debit_amount_column.name.endswith("_eur")
                else int(row["debit_amount_runtime"])
            ),
            "credit_amount_minor": (
                _eur_to_minor_int(row["credit_amount_runtime"])
                if credit_amount_column.name.endswith("_eur")
                else int(row["credit_amount_runtime"])
            ),
        }
        for row in rows
    ]


def list_posted_lines_for_codes(
    connection: Connection,
    *,
    company_id: str,
    pcg_codes: Sequence[str],
) -> list[RowMapping]:
    """读取指定科目的全部已过账分录行，用于余额累计重算。"""

    if not pcg_codes:
        return []
    runtime_entries = _get_runtime_table(connection, "journal_entries")
    runtime_lines = _get_runtime_table(connection, "journal_lines")
    entry_date_column = runtime_entries.c.entry_date
    debit_amount_column = _resolve_runtime_column(connection, "journal_lines", "debit_amount_minor")
    credit_amount_column = _resolve_runtime_column(
        connection,
        "journal_lines",
        "credit_amount_minor",
    )
    rows = (
        connection.execute(
            select(
                entry_date_column.label("entry_date"),
                runtime_lines.c.pcg_code.label("pcg_code"),
                debit_amount_column.label("debit_amount_runtime"),
                credit_amount_column.label("credit_amount_runtime"),
            )
            .select_from(
                runtime_entries.join(
                    runtime_lines,
                    _resolve_runtime_column(connection, "journal_lines", "entry_id")
                    == _resolve_runtime_column(connection, "journal_entries", "id"),
                )
            )
            .where(
                runtime_entries.c.company_id == company_id,
                runtime_entries.c.status == "posted",
                runtime_lines.c.pcg_code.in_(list(pcg_codes)),
            )
            .order_by(entry_date_column.asc(), runtime_lines.c.pcg_code.asc())
        )
        .mappings()
        .all()
    )
    return [
        {
            "entry_date": _normalize_datetime_like(row["entry_date"]),
            "pcg_code": row["pcg_code"],
            "debit_amount_minor": (
                _eur_to_minor_int(row["debit_amount_runtime"])
                if debit_amount_column.name.endswith("_eur")
                else int(row["debit_amount_runtime"])
            ),
            "credit_amount_minor": (
                _eur_to_minor_int(row["credit_amount_runtime"])
                if credit_amount_column.name.endswith("_eur")
                else int(row["credit_amount_runtime"])
            ),
        }
        for row in rows
    ]


def upsert_ledger_balance(
    connection: Connection,
    *,
    balance_id: str,
    values: Mapping[str, object],
) -> RowMapping:
    """按稳定余额主键写入或更新 `ledger_account_balances`。"""

    runtime_table = _get_runtime_table(connection, "ledger_account_balances")
    actual_values = _prepare_runtime_values(connection, "ledger_account_balances", values)
    existing = (
        connection.execute(
            select(runtime_table).where(
                runtime_table.c.company_id == values["company_id"],
                runtime_table.c.fiscal_year == values["fiscal_year"],
                runtime_table.c.period_key == values["period_key"],
                runtime_table.c.pcg_code == values["pcg_code"],
            )
        )
        .mappings()
        .one_or_none()
    )
    if existing is None:
        actual_id_column_name = _resolve_runtime_column_name(
            connection,
            "ledger_account_balances",
            "id",
        )
        if actual_id_column_name is not None:
            actual_values.setdefault(
                actual_id_column_name,
                _serialize_runtime_value(
                    connection,
                    "ledger_account_balances",
                    "id",
                    actual_id_column_name,
                    balance_id,
                ),
            )
        connection.execute(runtime_table.insert().values(**actual_values))
    else:
        connection.execute(
            update(runtime_table)
            .where(
                _resolve_runtime_column(connection, "ledger_account_balances", "id")
                == existing[
                    _resolve_runtime_column_name(
                        connection,
                        "ledger_account_balances",
                        "id",
                    )
                ]
            )
            .values(**actual_values)
        )
    return _one_or_none_runtime_row(
        connection,
        select(runtime_table).where(
            runtime_table.c.company_id == values["company_id"],
            runtime_table.c.fiscal_year == values["fiscal_year"],
            runtime_table.c.period_key == values["period_key"],
            runtime_table.c.pcg_code == values["pcg_code"],
        ),
        table_name="ledger_account_balances",
    )


def list_journal_entry_rows(
    connection: Connection,
    *,
    company_id: str,
    entry_id: str,
) -> tuple[RowMapping | None, list[RowMapping]]:
    """聚合读取凭证头与分录行，供详情接口直接消费。"""

    runtime_table = _get_runtime_table(connection, "journal_entries")
    runtime_entry_id_column = _resolve_runtime_column(connection, "journal_entries", "id")
    raw_entry_row = (
        connection.execute(
            select(runtime_table).where(
                runtime_table.c.company_id == company_id,
                runtime_entry_id_column
                == _serialize_runtime_value(
                    connection,
                    "journal_entries",
                    "id",
                    runtime_entry_id_column.name,
                    entry_id,
                ),
            )
        )
        .mappings()
        .one_or_none()
    )
    source_event_id_override = None
    if (
        raw_entry_row is not None
        and _is_integer_like(
            _resolve_runtime_column(connection, "journal_entries", "source_event_id")
        )
    ):
        source_event_id_override = _load_stable_accounting_event_id(
            connection,
            raw_entry_row["source_event_id"],
        )
    entry_row = _normalize_runtime_row(
        connection,
        "journal_entries",
        raw_entry_row,
        context={"id": entry_id, "source_event_id": source_event_id_override},
    )
    if entry_row is None:
        return None, []
    line_rows = list_journal_lines(connection, entry_id=entry_id)
    return entry_row, line_rows


def purge_journal_lines_for_entry(connection: Connection, *, entry_id: str) -> None:
    """删除凭证下既有分录行，供可重写事件重建使用。"""

    runtime_table = _get_runtime_table(connection, "journal_lines")
    runtime_entry_id_column = _resolve_runtime_column(connection, "journal_lines", "entry_id")
    connection.execute(
        delete(runtime_table).where(
            runtime_entry_id_column
            == _serialize_runtime_value(
                connection,
                "journal_lines",
                "entry_id",
                runtime_entry_id_column.name,
                entry_id,
            )
        )
    )


def update_journal_entry(
    connection: Connection,
    *,
    entry_id: str,
    values: Mapping[str, object],
) -> RowMapping:
    """更新凭证头并返回最新结果。"""

    runtime_table = _get_runtime_table(connection, "journal_entries")
    runtime_entry_id_column = _resolve_runtime_column(connection, "journal_entries", "id")
    actual_values = _prepare_runtime_values(connection, "journal_entries", values)
    connection.execute(
        update(runtime_table)
        .where(
            runtime_entry_id_column
            == _serialize_runtime_value(
                connection,
                "journal_entries",
                "id",
                runtime_entry_id_column.name,
                entry_id,
            )
        )
        .values(**actual_values)
    )
    return list_journal_entry_rows(
        connection,
        company_id=str(values["company_id"]),
        entry_id=entry_id,
    )[0]
