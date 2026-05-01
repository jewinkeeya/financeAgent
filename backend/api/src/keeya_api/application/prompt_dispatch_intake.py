from __future__ import annotations

from collections.abc import Mapping, Sequence

from keeya_api.application.prompt_dispatch_models import AttachmentIntakeContext


def extract_latest_user_message(request_payload: Mapping[str, object]) -> str:
    """从 AG-UI 消息数组中提取最后一条用户文本。"""

    return normalize_message_content(extract_latest_user_content(request_payload))


def extract_latest_user_content(request_payload: Mapping[str, object]) -> object:
    """从 AG-UI 消息数组中提取最后一条用户原始 content。"""

    messages = request_payload.get("messages")
    if not isinstance(messages, Sequence) or isinstance(messages, (str, bytes, bytearray)):
        return ""
    for message in reversed(messages):
        if isinstance(message, Mapping) and message.get("role") == "user":
            return message.get("content")
    return ""


def normalize_message_content(raw_content: object) -> str:
    """兼容 CopilotKit string / content-part 两种文本格式。"""

    if isinstance(raw_content, str):
        return raw_content.strip()
    if not isinstance(raw_content, Sequence) or isinstance(raw_content, (bytes, bytearray)):
        return ""
    text_parts: list[str] = []
    for part in raw_content:
        if isinstance(part, str):
            normalized_part = part.strip()
            if normalized_part:
                text_parts.append(normalized_part)
            continue
        if (
            isinstance(part, Mapping)
            and part.get("type") == "text"
            and isinstance(part.get("text"), str)
            and str(part.get("text")).strip()
        ):
            text_parts.append(str(part["text"]).strip())
    return " ".join(text_parts)


def extract_attachment_intake_context(
    request_payload: Mapping[str, object],
) -> AttachmentIntakeContext:
    """只读取后端已返回的 SourceFile/job 引用，不读取文件正文或展示名。"""

    candidates: list[object] = [
        request_payload.get("forwardedProps"),
        request_payload.get("state"),
        request_payload.get("context"),
        extract_latest_user_content(request_payload),
    ]
    source_file_id: str | None = None
    auto_dispatched_job: dict[str, str] | None = None
    auto_dispatch_skipped_reason: str | None = None
    for candidate in candidates:
        source_file_id = source_file_id or _find_source_file_id(candidate)
        auto_dispatched_job = auto_dispatched_job or _find_auto_dispatched_job(candidate)
        auto_dispatch_skipped_reason = (
            auto_dispatch_skipped_reason or _find_auto_dispatch_skipped_reason(candidate)
        )
    return AttachmentIntakeContext(
        auto_dispatch_skipped_reason=auto_dispatch_skipped_reason,
        auto_dispatched_job=auto_dispatched_job,
        source_file_id=source_file_id,
    )


def extract_module_hint(value: object) -> str | None:
    # 中文注释：provider tool 注入只读取结构化 payload 中显式 module_hint，
    # 不从自由聊天文本猜测。缺失时由调用方归为 general 空工具集。
    if isinstance(value, Mapping):
        for key in ("module_hint", "moduleHint", "module"):
            raw_value = value.get(key)
            if isinstance(raw_value, str) and raw_value.strip():
                return raw_value.strip()
        for nested_value in value.values():
            module_hint = extract_module_hint(nested_value)
            if module_hint is not None:
                return module_hint
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for nested_value in value:
            module_hint = extract_module_hint(nested_value)
            if module_hint is not None:
                return module_hint
    return None


def _find_source_file_id(value: object) -> str | None:
    if isinstance(value, Mapping):
        for key in ("source_file_id", "sourceFileId", "file_id", "fileId"):
            raw_value = value.get(key)
            if isinstance(raw_value, str) and raw_value.strip():
                return raw_value.strip()
        for nested_value in value.values():
            source_file_id = _find_source_file_id(nested_value)
            if source_file_id is not None:
                return source_file_id
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for nested_value in value:
            source_file_id = _find_source_file_id(nested_value)
            if source_file_id is not None:
                return source_file_id
    return None


def _find_auto_dispatched_job(value: object) -> dict[str, str] | None:
    if isinstance(value, Mapping):
        normalized_job = _normalize_auto_dispatched_job(
            value.get("auto_dispatched_job") or value.get("autoDispatchedJob")
        )
        if normalized_job is not None:
            return normalized_job
        for nested_value in value.values():
            nested_job = _find_auto_dispatched_job(nested_value)
            if nested_job is not None:
                return nested_job
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for nested_value in value:
            nested_job = _find_auto_dispatched_job(nested_value)
            if nested_job is not None:
                return nested_job
    return None


def _normalize_auto_dispatched_job(value: object) -> dict[str, str] | None:
    if not isinstance(value, Mapping):
        return None
    job_id = value.get("job_id") or value.get("jobId")
    job_type = value.get("job_type") or value.get("jobType")
    task_state = value.get("task_state") or value.get("taskState")
    if not (
        isinstance(job_id, str)
        and job_id.strip()
        and isinstance(job_type, str)
        and job_type.strip()
        and isinstance(task_state, str)
        and task_state.strip()
    ):
        return None
    return {
        "job_id": job_id.strip(),
        "job_type": job_type.strip(),
        "task_state": task_state.strip(),
    }


def _find_auto_dispatch_skipped_reason(value: object) -> str | None:
    if isinstance(value, Mapping):
        reason_code = _normalize_auto_dispatch_skipped_reason(
            value.get("auto_dispatch_skipped") or value.get("autoDispatchSkipped")
        )
        if reason_code is not None:
            return reason_code
        for nested_value in value.values():
            nested_reason_code = _find_auto_dispatch_skipped_reason(nested_value)
            if nested_reason_code is not None:
                return nested_reason_code
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for nested_value in value:
            nested_reason_code = _find_auto_dispatch_skipped_reason(nested_value)
            if nested_reason_code is not None:
                return nested_reason_code
    return None


def _normalize_auto_dispatch_skipped_reason(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if not isinstance(value, Mapping):
        return None
    raw_reason_code = value.get("reason_code") or value.get("reasonCode")
    if isinstance(raw_reason_code, str) and raw_reason_code.strip():
        return raw_reason_code.strip()
    return None
