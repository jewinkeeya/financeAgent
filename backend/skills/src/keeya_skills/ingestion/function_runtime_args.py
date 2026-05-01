from __future__ import annotations

from collections.abc import Mapping

from keeya_skills.context import SkillContext
from keeya_skills.ingestion.invoice_excel_mime import normalize_invoice_excel_mime_type

DEFAULT_INVOICE_PROMPT_REF = "backend/prompts/tasks/ingestion/parse_invoice_document.md"


def with_provider_runtime_arguments(
    context: SkillContext,
    arguments: Mapping[str, object],
) -> dict[str, object]:
    # 中文注释：function handler 只把 worker/prompt runtime 已有的文件路径、
    # mime、locale 和 prompt 引用整理成 service 可读参数；真实 provider 调用仍
    # 留在 service 的空候选判定之后，避免旧 OCR 候选被外部请求覆盖。
    effective_arguments = dict(arguments)
    source_file_path = _source_file_path(effective_arguments) or _metadata_source_file_path(context)
    if source_file_path is not None:
        effective_arguments["source_file_path"] = source_file_path

    mime_type = _mime_type(effective_arguments, context)
    if mime_type is not None:
        effective_arguments["mime_type"] = mime_type

    language_hints = _language_hints(effective_arguments, context)
    if language_hints:
        effective_arguments["language_hints"] = language_hints

    effective_arguments["prompt_ref"] = _prompt_ref(effective_arguments, context)
    return effective_arguments


def _source_file_path(arguments: Mapping[str, object]) -> str | None:
    for key in ("source_file_path", "preprocessed_file_path", "temporary_file_path"):
        value = _string_arg(arguments, key)
        if value is not None:
            return value
    return None


def _metadata_source_file_path(context: SkillContext) -> str | None:
    for metadata_key in ("ocr_preprocessing", "preprocessing_metadata"):
        metadata = _mapping_arg(context.metadata, metadata_key)
        if metadata is None:
            continue
        for path_key in ("temporary_file_path", "source_path"):
            value = _string_from_mapping(metadata, path_key)
            if value is not None:
                return value
    return None


def _mime_type(arguments: Mapping[str, object], context: SkillContext) -> str | None:
    source_file_path = _source_file_path(arguments) or _metadata_source_file_path(context)
    for key in ("mime_type", "source_mime_type"):
        value = _string_arg(arguments, key)
        if value is not None:
            return normalize_invoice_excel_mime_type(value, source_file_path=source_file_path)
    for metadata_key in ("preprocessing_metadata", "ocr_preprocessing"):
        metadata = _mapping_arg(arguments, metadata_key) or _mapping_arg(
            context.metadata,
            metadata_key,
        )
        if metadata is None:
            continue
        value = _string_from_mapping(metadata, "source_mime_type")
        if value is not None:
            return normalize_invoice_excel_mime_type(value, source_file_path=source_file_path)
        format_hint = _string_from_mapping(metadata, "output_format") or _string_from_mapping(
            metadata,
            "original_format",
        )
        value = _mime_type_from_format(format_hint)
        if value is not None:
            return normalize_invoice_excel_mime_type(value, source_file_path=source_file_path)
    return normalize_invoice_excel_mime_type(None, source_file_path=source_file_path)


def _language_hints(arguments: Mapping[str, object], context: SkillContext) -> tuple[str, ...]:
    value = arguments.get("language_hints")
    if isinstance(value, str):
        normalized_value = value.strip()
        return (normalized_value,) if normalized_value else ()
    if isinstance(value, tuple):
        return tuple(str(item).strip() for item in value if str(item).strip())
    if isinstance(value, list):
        return tuple(str(item).strip() for item in value if str(item).strip())
    language_hint = _string_arg(arguments, "language_hint")
    if language_hint is not None:
        return (language_hint,)
    return (context.locale,) if context.locale else ()


def _prompt_ref(arguments: Mapping[str, object], context: SkillContext) -> str:
    return (
        _string_arg(arguments, "prompt_ref")
        or _string_from_mapping(context.metadata, "prompt_path")
        or DEFAULT_INVOICE_PROMPT_REF
    )


def _mapping_arg(arguments: Mapping[str, object], key: str) -> Mapping[str, object] | None:
    value = arguments.get(key)
    if isinstance(value, Mapping):
        return value
    return None


def _string_arg(arguments: Mapping[str, object], key: str) -> str | None:
    value = arguments.get(key)
    if value is None:
        return None
    normalized_value = str(value).strip()
    return normalized_value or None


def _string_from_mapping(arguments: Mapping[str, object], key: str) -> str | None:
    value = arguments.get(key)
    if not isinstance(value, str):
        return None
    normalized_value = value.strip()
    return normalized_value or None


def _mime_type_from_format(format_hint: str | None) -> str | None:
    if format_hint is None:
        return None
    normalized = format_hint.casefold()
    if normalized == "pdf":
        return "application/pdf"
    if normalized in {"jpeg", "jpg"}:
        return "image/jpeg"
    if normalized == "png":
        return "image/png"
    return None
