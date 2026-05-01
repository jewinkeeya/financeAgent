"""Presentation helpers for controlled analysis query results."""

from __future__ import annotations

SUPPORTED_VISUALIZATIONS = frozenset(
    {
        "auto",
        "bar_chart",
        "line_chart",
        "pie_chart",
        "table",
        "number",
    }
)


def normalize_requested_visualization(requested_visualization: str) -> str:
    normalized = requested_visualization.strip().lower()
    if normalized in SUPPORTED_VISUALIZATIONS:
        return normalized
    return "auto"


def resolve_visualization(
    *,
    requested_visualization: str,
    rows: list[dict[str, object]],
) -> dict[str, object]:
    if requested_visualization != "auto":
        return {"type": requested_visualization, "config": {}}
    if not rows:
        return {"type": "table", "config": {"title": "No Data"}}

    first_row = rows[0]
    columns = list(first_row.keys())
    numeric_columns = [column for column in columns if _is_numeric_value(first_row.get(column))]
    temporal_columns = [
        column
        for column in columns
        if _looks_temporal_column(column_name=column, sample_value=first_row.get(column))
    ]

    # 中文注释：可视化类型由后端统一决策，Web/Desktop/Teams 只消费结构化配置，
    # 这样同一查询不会因为前端各自猜测数据形状而分叉。
    if len(rows) == 1 and len(numeric_columns) == 1:
        return {"type": "number", "config": {"value_field": numeric_columns[0]}}

    if temporal_columns and numeric_columns:
        x_field = temporal_columns[0]
        y_fields = [
            column for column in numeric_columns if column != x_field
        ] or [numeric_columns[0]]
        return {"type": "line_chart", "config": {"x_field": x_field, "y_fields": y_fields}}

    if len(columns) == 2 and len(numeric_columns) == 1:
        value_field = numeric_columns[0]
        label_field = columns[0] if columns[0] != value_field else columns[1]
        return {
            "type": "pie_chart" if len(rows) <= 8 else "bar_chart",
            "config": {"x_field": label_field, "y_field": value_field},
        }

    return {"type": "table", "config": {}}


def build_interpretation(
    *,
    status: str,
    row_count: int,
    query_intent: str,
    error_message: str | None,
    rows: list[dict[str, object]],
) -> str:
    if status != "success":
        if error_message == "当前账号只能查询本人提交或与本人相关的数据，不能查询公司全量数据。":
            return error_message
        readable_error = error_message or "query_failed"
        return f"查询未成功执行，原因：{readable_error}。"
    if row_count == 0:
        if query_intent == "report_data_availability":
            return "当前筛选范围内暂未查询到可生成报表的月份。"
        return "在当前筛选范围内未找到相关数据。"
    if query_intent == "expense_claim_approval_count":
        count = _first_int(rows, "expense_claim_approval_count")
        return f"在本系统中当前可查询到的报销审批申请有 {count} 个。"
    if query_intent == "company_employee_count":
        count = _first_int(rows, "company_user_count")
        return f"在本系统中当前可查询到你们公司有 {count} 人。"
    if query_intent == "report_data_availability":
        return _report_data_availability_interpretation(rows)
    if query_intent == "top_expenses":
        return f"已按当前可查询到的流水返回前 {row_count} 条支出记录。"
    if query_intent == "largest_expense":
        return "已按当前可查询到的流水返回最大的一笔支出记录。"
    if row_count == 1:
        return "已返回 1 条可查询结果。"
    return f"已返回 {row_count} 条可查询结果。"


def build_follow_up_question(
    *,
    status: str,
    row_count: int,
    query_intent: str,
) -> str | None:
    # 中文注释：追问建议只基于执行状态和意图，不从模型或页面缓存臆造财务结论。
    if status != "success":
        return "如果你愿意，我下一步可以帮你调整时间范围或口径后再查询一次。"
    if row_count == 0:
        return "如果你愿意，我下一步可以帮你放宽筛选条件后再试一次。"
    if query_intent in {"top_expenses", "largest_expense", "category_ranking"}:
        return "如果你愿意，我下一步可以继续按部门、商户或月份拆分这些支出。"
    return "如果你愿意，我下一步可以继续按其他维度下钻这批结果。"


def _is_numeric_value(value: object) -> bool:
    if isinstance(value, bool):
        return False
    return isinstance(value, int | float)


def _looks_temporal_column(*, column_name: str, sample_value: object) -> bool:
    lowered_name = column_name.lower()
    if any(
        token in lowered_name
        for token in ("date", "time", "month", "day", "week", "period", "booked_at")
    ):
        return True
    if not isinstance(sample_value, str):
        return False
    lowered_value = sample_value.lower()
    return "t" in lowered_value and ("+" in lowered_value or "z" in lowered_value)


def _first_int(rows: list[dict[str, object]], field_name: str) -> int:
    if not rows:
        return 0
    value = rows[0].get(field_name)
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return 0


def _report_data_availability_interpretation(rows: list[dict[str, object]]) -> str:
    available_months = _month_values(rows, "generatable_report_types")
    generated_months = _month_values(rows, "generated_report_types")
    display_year = _single_year(available_months or generated_months)
    available_text = _format_month_list(available_months, display_year=display_year)
    generated_text = _format_month_list(generated_months, display_year=display_year)
    report_type_text = _format_report_types(
        {
            report_type
            for row in rows
            for report_type in str(row.get("generatable_report_types") or "").split(",")
            if report_type
        }
    )
    if not report_type_text:
        report_type_text = "暂无"

    # 面向用户先说可生成月份，再补已生成月份和报表类型；内部查询来源、
    # 护栏标记和哈希留在结构化返回里，避免主聊天读起来像调试日志。
    prefix = f"{display_year}年目前" if display_year is not None else "当前筛选范围内目前"
    if available_months:
        sentence = f"{prefix}可生成报表的月份有：{available_text}。"
    else:
        sentence = f"{prefix}没有可生成报表的月份。"
    if generated_months:
        sentence += f"已生成报表的月份有：{generated_text}。"
    if report_type_text != "暂无":
        sentence += f"可生成的报表类型包括：{report_type_text}。"
    return sentence


def _month_values(rows: list[dict[str, object]], marker_field: str) -> list[str]:
    months = {
        str(row.get("month"))
        for row in rows
        if row.get(marker_field) and row.get("month") is not None
    }
    return sorted(months)


def _single_year(months: list[str]) -> str | None:
    years = {month[:4] for month in months if len(month) >= 7 and month[:4].isdigit()}
    if len(years) == 1:
        return next(iter(years))
    return None


def _format_month_list(months: list[str], *, display_year: str | None) -> str:
    if not months:
        return "暂无"
    labels: list[str] = []
    for month in months:
        if len(month) >= 7 and month[:4].isdigit() and month[5:7].isdigit():
            month_number = int(month[5:7])
            if display_year is not None and month.startswith(display_year):
                labels.append(f"{month_number}月")
            else:
                labels.append(f"{month[:4]}年{month_number}月")
        else:
            labels.append(month)
    return "、".join(labels)


def _format_report_types(report_types: set[str]) -> str:
    labels = {
        "pnl": "利润表",
        "bilan": "资产负债表",
        "cash_flow": "现金流量表",
    }
    ordered = ["pnl", "bilan", "cash_flow"]
    names = [labels[report_type] for report_type in ordered if report_type in report_types]
    return "、".join(names)
