#!/usr/bin/env python3
"""Dry-run / apply 历史 invoice 分类建议回填。

执行示例：

    cd backend
    .venv/bin/python scripts/backfill_invoice_category_suggestions.py
    .venv/bin/python scripts/backfill_invoice_category_suggestions.py --company-id company_demo
    .venv/bin/python scripts/backfill_invoice_category_suggestions.py --apply
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from keeya_api.application.invoice_category_backfill import (
    InvoiceCategoryBackfillProposal,
    apply_invoice_category_backfill,
    build_invoice_category_backfill_proposals,
)
from keeya_api.infra.database import resolve_runtime_database_url


def parse_args() -> argparse.Namespace:
    """解析命令行参数。"""

    parser = argparse.ArgumentParser(
        description="Backfill invoices.suggested_category_id / suggested_pcg_code.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="真正执行 update；默认只 dry-run 打印拟更新内容。",
    )
    parser.add_argument(
        "--company-id",
        help="仅处理单个 company_id；默认扫描所有公司。",
    )
    parser.add_argument(
        "--limit",
        type=int,
        help="限制扫描候选 invoice 数，便于小批量 dry-run / apply。",
    )
    parser.add_argument(
        "--format",
        choices=("table", "json"),
        default="table",
        help="输出格式。",
    )
    parser.add_argument(
        "--max-rows",
        type=int,
        default=50,
        help="table 模式最多打印的 proposal 行数。",
    )
    parser.add_argument(
        "--sslmode",
        choices=("disable", "allow", "prefer", "require", "verify-ca", "verify-full"),
        help="PostgreSQL sslmode；未提供时尊重 URL / 驱动默认值。",
    )
    parser.add_argument(
        "--database-url",
        help="显式数据库 URL；默认使用 KEEYA_DATABASE_URL / KEEYA_DB_* 运行时配置。",
    )
    parser.add_argument(
        "--repair-existing",
        action="store_true",
        help="额外生成既有分类与当前强规则冲突的修复 proposal；默认不覆盖既有值。",
    )
    return parser.parse_args()


def main() -> int:
    """运行 dry-run 或 apply。"""

    args = parse_args()
    database_url = _runtime_database_url(
        explicit_database_url=args.database_url,
        sslmode=args.sslmode,
    )
    engine = create_engine(database_url, future=True)
    updated_count = 0
    try:
        if args.apply:
            with engine.begin() as connection:
                proposals = build_invoice_category_backfill_proposals(
                    connection,
                    company_id=args.company_id,
                    limit=args.limit,
                    include_existing_conflicts=args.repair_existing,
                )
                updated_count = apply_invoice_category_backfill(
                    connection,
                    proposals,
                    now=datetime.now(UTC),
                )
        else:
            with engine.connect() as connection:
                proposals = build_invoice_category_backfill_proposals(
                    connection,
                    company_id=args.company_id,
                    limit=args.limit,
                    include_existing_conflicts=args.repair_existing,
                )
    except SQLAlchemyError as exc:
        print(
            "database_error: "
            f"{_compact_database_error(exc)}; database={_redact_database_url(database_url)}",
            file=sys.stderr,
        )
        return 2
    finally:
        engine.dispose()
    payload = _build_report_payload(
        proposals,
        apply=args.apply,
        updated_count=updated_count,
        database_url=database_url,
    )
    if args.format == "json":
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        _print_table_report(payload, max_rows=args.max_rows)
    return 0


def _build_report_payload(
    proposals: list[InvoiceCategoryBackfillProposal],
    *,
    apply: bool,
    updated_count: int,
    database_url: str,
) -> dict[str, Any]:
    return {
        "mode": "apply" if apply else "dry_run",
        "database": _redact_database_url(database_url),
        "proposal_count": len(proposals),
        "updated_count": updated_count if apply else None,
        "proposals": [proposal.to_report_row() for proposal in proposals],
    }


def _print_table_report(payload: dict[str, Any], *, max_rows: int) -> None:
    print(f"mode: {payload['mode']}")
    print(f"database: {payload['database']}")
    print(f"proposal_count: {payload['proposal_count']}")
    if payload["updated_count"] is not None:
        print(f"updated_count: {payload['updated_count']}")
    proposals = list(payload["proposals"])
    for proposal in proposals[:max_rows]:
        keywords = ",".join(str(keyword) for keyword in proposal["matched_keywords"])
        print(
            "proposal: "
            f"invoice_id={proposal['invoice_id']} "
            f"company_id={proposal['company_id']} "
            f"category={proposal['suggested_category_id']} "
            f"pcg={proposal['suggested_pcg_code'] or proposal['previous_pcg_code']} "
            f"reason={proposal['reason_code']} "
            f"overwrite={proposal['overwrite_existing']} "
            f"keywords={keywords or '-'}"
        )
    remaining = len(proposals) - max_rows
    if remaining > 0:
        print(f"... {remaining} more proposals omitted; use --format json or --max-rows.")


def _redact_database_url(database_url: str) -> str:
    parsed_url = make_url(database_url)
    if parsed_url.password is None:
        return str(parsed_url)
    return str(parsed_url.set(password="***"))


def _runtime_database_url(
    *,
    explicit_database_url: str | None,
    sslmode: str | None,
) -> str:
    database_url = explicit_database_url or resolve_runtime_database_url()
    parsed_url = make_url(database_url)
    if (
        sslmode is not None
        and parsed_url.drivername.startswith("postgresql")
        and "sslmode" not in parsed_url.query
    ):
        # 中文注释：不同部署的 PostgreSQL/RDS 对 SSL 支持不一致；脚本只在调用方显式传入
        # --sslmode 时改写 query，默认完全尊重运行时配置，避免误判线上连接策略。
        parsed_url = parsed_url.update_query_dict({"sslmode": sslmode})
    return parsed_url.render_as_string(hide_password=False)


def _compact_database_error(exc: SQLAlchemyError) -> str:
    message = str(exc).splitlines()[0].strip()
    return message or exc.__class__.__name__


if __name__ == "__main__":
    raise SystemExit(main())
