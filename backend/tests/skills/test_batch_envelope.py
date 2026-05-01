import json
from pathlib import Path
from typing import cast

import pytest

from keeya_skills.ingestion.batch_envelope import (
    aggregate_batch,
    ensure_all_failures_visible,
    ensure_failed_items_are_actionable,
    project_for_desktop,
    project_for_team_bot,
    project_for_team_bot_compact,
)
from keeya_skills.ingestion.batch_summary_schema import (
    BATCH_SIZE_EXCEEDED,
    BatchSummary,
    FileResult,
)

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "batch"


def _load_fixture(name: str) -> dict[str, object]:
    return cast(dict[str, object], json.loads((FIXTURE_DIR / name).read_text()))


def _file_results(name: str) -> list[FileResult]:
    payload = _load_fixture(name)
    return cast(list[FileResult], payload["file_results"])


def test_aggregate_batch_returns_completed_summary_for_all_confirmed_results() -> None:
    """
    测试说明：
    测试场景标识：
    test_aggregate_batch_returns_completed_summary_for_all_confirmed_results
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    payload = _load_fixture("batch_all_confirmed.json")

    summary = aggregate_batch(
        source_batch_id=cast(str, payload["source_batch_id"]),
        file_results=_file_results("batch_all_confirmed.json"),
    )

    assert summary != BATCH_SIZE_EXCEEDED
    assert summary == {
        "status": "completed",
        "source_batch_id": "batch_2026_04_ocr_all_confirmed",
        "total_files": 3,
        "auto_confirmed_count": 3,
        "requires_user_action_count": 0,
        "failed_count": 0,
        "items": [
            {
                "file_id": "file_01",
                "status": "confirmed",
                "next_action": None,
                "error_code": None,
            },
            {
                "file_id": "file_02",
                "status": "confirmed",
                "next_action": None,
                "error_code": None,
            },
            {
                "file_id": "file_03",
                "status": "confirmed",
                "next_action": None,
                "error_code": None,
            },
        ],
    }


def test_aggregate_batch_counts_mixed_terminal_results_and_preserves_item_details() -> None:
    """
    测试说明：
    测试场景标识：
    test_aggregate_batch_counts_mixed_terminal_results_and_preserves_item_details
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    payload = _load_fixture("batch_mixed.json")

    summary = aggregate_batch(
        source_batch_id=cast(str, payload["source_batch_id"]),
        file_results=_file_results("batch_mixed.json"),
    )

    assert summary != BATCH_SIZE_EXCEEDED
    assert summary == {
        "status": "completed",
        "source_batch_id": "batch_2026_04_ocr_mixed",
        "total_files": 4,
        "auto_confirmed_count": 2,
        "requires_user_action_count": 1,
        "failed_count": 1,
        "items": [
            {
                "file_id": "file_01",
                "status": "confirmed",
                "next_action": None,
                "error_code": None,
            },
            {
                "file_id": "file_02",
                "status": "confirmed",
                "next_action": None,
                "error_code": None,
            },
            {
                "file_id": "file_03",
                "status": "requires_user_action",
                "next_action": "confirm_fields",
                "error_code": None,
            },
            {
                "file_id": "file_04",
                "status": "failed",
                "next_action": "upload_missing_file",
                "error_code": "NON_VOUCHER_DOCUMENT",
            },
        ],
    }


def test_aggregate_batch_rejects_processing_items_instead_of_marking_completed() -> None:
    # processing 只属于批量 API 的即时快照态，表示单文件仍在既有
    # invoice_ocr 主链中推进。aggregate_batch 只允许聚合终态结果，避免把未完成
    # OCR 文件包装成 completed summary 后被桌面端误认为业务已收口。
    """
    测试说明：
    测试场景标识：
    test_aggregate_batch_rejects_processing_items_instead_of_marking_completed
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    with pytest.raises(ValueError, match="BATCH_REQUIRES_TERMINAL_ITEMS"):
        aggregate_batch(
            source_batch_id="batch_processing_snapshot",
            file_results=[
                {
                    "file_id": "file_processing",
                    "status": "processing",
                    "next_action": None,
                    "error_code": None,
                },
                {
                    "file_id": "file_confirmed",
                    "status": "confirmed",
                    "next_action": None,
                    "error_code": None,
                },
            ],
        )


def test_aggregate_batch_accepts_exactly_twenty_terminal_files() -> None:
    # PRD 08 将单批上限固定为 20；这个边界用例确保实现不会把
    # “等于 20”误判为超限，同时仍只使用已收口的终态 file result。
    """
    测试说明：
    测试场景标识：
    test_aggregate_batch_accepts_exactly_twenty_terminal_files
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    summary = aggregate_batch(
        source_batch_id="batch_exactly_twenty",
        file_results=[
            {
                "file_id": f"file_{index:02d}",
                "status": "confirmed",
                "next_action": None,
                "error_code": None,
            }
            for index in range(20)
        ],
    )

    assert summary != BATCH_SIZE_EXCEEDED
    assert summary["status"] == "completed"
    assert summary["total_files"] == 20
    assert summary["auto_confirmed_count"] == 20


def test_aggregate_batch_rejects_more_than_twenty_files() -> None:
    """
    测试说明：
    测试场景标识：
    test_aggregate_batch_rejects_more_than_twenty_files
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    payload = _load_fixture("batch_over_20_files.json")

    summary = aggregate_batch(
        source_batch_id=cast(str, payload["source_batch_id"]),
        file_results=_file_results("batch_over_20_files.json"),
    )

    assert summary == BATCH_SIZE_EXCEEDED


def test_ensure_all_failures_visible_accepts_consistent_summary() -> None:
    """
    测试说明：
    测试场景标识：
    test_ensure_all_failures_visible_accepts_consistent_summary
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    payload = _load_fixture("batch_mixed.json")
    summary = cast(
        BatchSummary,
        aggregate_batch(
            source_batch_id=cast(str, payload["source_batch_id"]),
            file_results=_file_results("batch_mixed.json"),
        ),
    )

    ensure_all_failures_visible(summary)


def test_ensure_all_failures_visible_raises_when_failed_items_are_silently_hidden() -> None:
    """
    测试说明：
    测试场景标识：
    test_ensure_all_failures_visible_raises_when_failed_items_are_silently_hidden
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    summary = cast(BatchSummary, _load_fixture("batch_silent_error.json"))

    with pytest.raises(AssertionError, match="failed_count must match visible failed items"):
        ensure_all_failures_visible(summary)


def test_project_for_team_bot_returns_compact_failure_view() -> None:
    """
    测试说明：
    测试场景标识：
    test_project_for_team_bot_returns_compact_failure_view
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    payload = _load_fixture("batch_mixed.json")
    summary = cast(
        BatchSummary,
        aggregate_batch(
            source_batch_id=cast(str, payload["source_batch_id"]),
            file_results=_file_results("batch_mixed.json"),
        ),
    )

    view = project_for_team_bot(summary)

    assert view == {
        "total_files": 4,
        "status": "completed",
        "personal_failures": [
            {
                "file_id": "file_04",
                "status": "failed",
                "next_action": "upload_missing_file",
                "error_code": "NON_VOUCHER_DOCUMENT",
            }
        ],
    }


def test_failed_items_must_include_error_code_and_next_action() -> None:
    """
    测试说明：
    测试场景标识：
    test_failed_items_must_include_error_code_and_next_action
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    summary = cast(
        BatchSummary,
        aggregate_batch(
            source_batch_id="batch_actionable_failures",
            file_results=[
                {
                    "file_id": "file_failed",
                    "status": "failed",
                    "next_action": "mark_invalid",
                    "error_code": "NON_VOUCHER_DOCUMENT",
                }
            ],
        ),
    )

    ensure_failed_items_are_actionable(summary)

    broken_summary: BatchSummary = {
        "status": "completed",
        "source_batch_id": "batch_broken_failures",
        "total_files": 1,
        "auto_confirmed_count": 0,
        "requires_user_action_count": 0,
        "failed_count": 1,
        "items": [
            {
                "file_id": "file_failed",
                "status": "failed",
                "next_action": None,
                "error_code": None,
            }
        ],
    }
    with pytest.raises(
        AssertionError,
        match="failed items must include error_code and " "next_action",
    ):
        ensure_failed_items_are_actionable(broken_summary)


def test_project_for_desktop_filters_abnormal_items_without_recounting_summary() -> None:
    """
    测试说明：
    测试场景标识：
    test_project_for_desktop_filters_abnormal_items_without_recounting_summary
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    summary = cast(
        BatchSummary,
        aggregate_batch(
            source_batch_id="batch_desktop_filter",
            file_results=[
                {
                    "file_id": "file_confirmed",
                    "status": "confirmed",
                    "next_action": None,
                    "error_code": None,
                },
                {
                    "file_id": "file_action",
                    "status": "requires_user_action",
                    "next_action": "confirm_fields",
                    "error_code": None,
                },
                {
                    "file_id": "file_failed",
                    "status": "failed",
                    "next_action": "mark_invalid",
                    "error_code": "NON_VOUCHER_DOCUMENT",
                },
            ],
        ),
    )

    view = project_for_desktop(summary, item_status="abnormal")

    assert view["total_files"] == 3
    assert view["auto_confirmed_count"] == 1
    assert view["requires_user_action_count"] == 1
    assert view["failed_count"] == 1
    assert [item["file_id"] for item in view["items"]] == ["file_action", "file_failed"]


def test_project_for_team_bot_compact_hides_full_batch_items() -> None:
    """
    测试说明：
    测试场景标识：
    test_project_for_team_bot_compact_hides_full_batch_items
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    summary = cast(
        BatchSummary,
        aggregate_batch(
            source_batch_id="batch_team_compact",
            file_results=[
                {
                    "file_id": "file_employee",
                    "status": "requires_user_action",
                    "next_action": "upload_missing_file",
                    "error_code": None,
                },
                {
                    "file_id": "file_finance_only",
                    "status": "failed",
                    "next_action": "mark_invalid",
                    "error_code": "NON_VOUCHER_DOCUMENT",
                },
            ],
        ),
    )

    view = project_for_team_bot_compact(
        summary,
        personal_file_ids={"file_employee"},
        job_id_by_file_id={"file_employee": "job_employee"},
    )

    assert set(view) == {"view", "status", "total_files", "summary_messages", "personal_actions"}
    assert len(view["summary_messages"]) <= 3
    assert view["personal_actions"] == [
        {
            "file_id": "file_employee",
            "job_id": "job_employee",
            "next_action": "upload_missing_file",
            "error_code": None,
        }
    ]
