from collections.abc import Sequence

from keeya_skills.ingestion.batch_summary_schema import (
    BATCH_SIZE_EXCEEDED,
    BATCH_SIZE_LIMIT,
    BatchItemFilter,
    BatchError,
    BatchSummary,
    FileResult,
    TeamBotBatchView,
    TeamBotCompactBatchView,
    TeamBotPersonalAction,
)


def aggregate_batch(
    source_batch_id: str,
    file_results: Sequence[FileResult],
) -> BatchSummary | BatchError:
    if len(file_results) > BATCH_SIZE_LIMIT:
        return BATCH_SIZE_EXCEEDED

    items: list[FileResult] = [_copy_file_result(file_result) for file_result in file_results]
    auto_confirmed_count = 0
    requires_user_action_count = 0
    failed_count = 0

    for item in items:
        status = item["status"]
        if status not in {"confirmed", "requires_user_action", "failed"}:
            # aggregate_batch 面向已收口的终态批次，不负责 API 的即时
            # processing/queued/running 快照；这里主动拒绝非终态，避免桌面端把
            # 未完成 OCR 的批次误读为 completed。
            raise ValueError("BATCH_REQUIRES_TERMINAL_ITEMS")
        if status == "confirmed":
            auto_confirmed_count += 1
        elif status == "requires_user_action":
            requires_user_action_count += 1
        else:
            failed_count += 1

    summary: BatchSummary = {
        "status": "completed",
        "source_batch_id": source_batch_id,
        "total_files": len(items),
        "auto_confirmed_count": auto_confirmed_count,
        "requires_user_action_count": requires_user_action_count,
        "failed_count": failed_count,
        "items": items,
    }
    return summary


def ensure_all_failures_visible(summary: BatchSummary) -> None:
    visible_failed_count = sum(1 for item in summary["items"] if item["status"] == "failed")
    assert summary["failed_count"] == visible_failed_count, (
        "failed_count must match visible failed items"
    )


def ensure_failed_items_are_actionable(summary: BatchSummary) -> None:
    # PRD 08 明确禁止批量完成时隐藏单文件失败；这里进一步要求失败项
    # 同时具备 error_code 与 next_action，确保桌面端和 Teams Bot 都能给出可执行下一步。
    for item in summary["items"]:
        if item["status"] == "failed":
            assert item["error_code"] and item["next_action"], (
                "failed items must include error_code and next_action"
            )


def project_for_desktop(
    summary: BatchSummary,
    *,
    item_status: BatchItemFilter | None = None,
) -> BatchSummary:
    # 桌面端筛选只改变返回的 items 视图，不重算批次统计；
    # 统计仍描述整批 source_batch_id 的收口结果，避免筛选失败项时 total/counts 被误解。
    projected = _copy_summary(summary)
    if item_status is None:
        return projected
    if item_status == "abnormal":
        projected["items"] = [
            item
            for item in projected["items"]
            if item["status"] in {"failed", "requires_user_action"}
        ]
        return projected
    projected["items"] = [
        item for item in projected["items"] if item["status"] == item_status
    ]
    return projected


def project_for_team_bot(summary: BatchSummary) -> TeamBotBatchView:
    personal_failures: list[FileResult] = [
        _copy_file_result(item) for item in summary["items"] if item["status"] == "failed"
    ]
    return {
        "total_files": summary["total_files"],
        "status": summary["status"],
        "personal_failures": personal_failures,
    }


def project_for_team_bot_compact(
    summary: BatchSummary,
    *,
    personal_file_ids: set[str],
    job_id_by_file_id: dict[str, str | None] | None = None,
) -> TeamBotCompactBatchView:
    # Teams Bot 只能承接本人相关的单文件补件动作，因此这里从 full
    # summary 中重新投影白名单字段，绝不返回完整 items、failure_reason 或企业级异常列表。
    job_id_lookup = job_id_by_file_id or {}
    personal_actions: list[TeamBotPersonalAction] = []
    for item in summary["items"]:
        if item["file_id"] not in personal_file_ids:
            continue
        if item["status"] not in {"failed", "requires_user_action"}:
            continue
        personal_actions.append(
            {
                "file_id": item["file_id"],
                "job_id": job_id_lookup.get(item["file_id"]),
                "next_action": item["next_action"],
                "error_code": item["error_code"],
            }
        )
    return {
        "view": "team_bot_compact",
        "status": summary["status"],
        "total_files": summary["total_files"],
        "summary_messages": _build_team_bot_summary_messages(summary, personal_actions),
        "personal_actions": personal_actions,
    }


def _copy_summary(summary: BatchSummary) -> BatchSummary:
    return {
        "status": summary["status"],
        "source_batch_id": summary["source_batch_id"],
        "total_files": summary["total_files"],
        "auto_confirmed_count": summary["auto_confirmed_count"],
        "requires_user_action_count": summary["requires_user_action_count"],
        "failed_count": summary["failed_count"],
        "items": [_copy_file_result(item) for item in summary["items"]],
    }


def _build_team_bot_summary_messages(
    summary: BatchSummary,
    personal_actions: list[TeamBotPersonalAction],
) -> list[str]:
    # 这些短句是后端 API 的 compact 消息投影，不是前端页面文案；
    # 保持三句以内，便于 Teams Bot 后续替换为 locale-keyed 模板。
    messages = [
        (
            f"Batch OCR {summary['status']}: {summary['total_files']} files, "
            f"{summary['auto_confirmed_count']} confirmed, "
            f"{summary['requires_user_action_count']} need action, "
            f"{summary['failed_count']} failed."
        )
    ]
    if personal_actions:
        messages.append(f"{len(personal_actions)} file action needs your attention.")
    else:
        messages.append("No file action is assigned to you.")
    return messages


def _copy_file_result(file_result: FileResult) -> FileResult:
    return {
        "file_id": file_result["file_id"],
        "status": file_result["status"],
        "next_action": file_result["next_action"],
        "error_code": file_result["error_code"],
    }
