"""Ingestion L6 result summary prompt fragment renderer.

本模块只把 manifest 声明的 result_summary fragment 渲染成聊天回复文本。
它不读取数据库、不调用 LLM、不判定 PASS/WARN/FAIL；状态与结构化字段必须来自
上游 checker / renderer payload。这里的安全边界是：模板只能使用简单 placeholder，
缺字段安全降级，任何表达式或代码执行都不被支持。
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from functools import cache
from pathlib import Path
from typing import Final, cast

REPO_ROOT = Path(__file__).resolve().parents[6]
INGESTION_MANIFEST_PATH = REPO_ROOT / "backend/prompts/tasks/ingestion/manifest.json"
# 中文注释：L6 只负责用户可见摘要。缺失供应商等 OCR 候选字段时用中性占位符，
# 避免把“待人工补充”放在句首伪装成供应商或动作主体。
_SAFE_MISSING_VALUE: Final = "—"
_SUPPORTED_STATUSES: Final = frozenset({"PASS", "WARN", "FAIL"})
_TASK_KIND_TO_FRAGMENT_ID: Final = {
    "ocr": "ocr.result_summary",
    "invoice_ocr": "ocr.result_summary",
    "bank_statement": "bank_statement.result_summary",
    "bank_statement_parse": "bank_statement.result_summary",
}
_SECTION_HEADING_RE: Final = re.compile(
    r"^##\s+(?P<fragment_id>[A-Za-z0-9_.]+)\s+(?P<status>PASS|WARN|FAIL)\s*$",
    re.MULTILINE,
)
_MUSTACHE_TOKEN_RE: Final = re.compile(r"{{\s*([^{}]+?)\s*}}")
_PLACEHOLDER_NAME_RE: Final = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def build_result_summary_layer(
    task_kind: str,
    verification_status: str,
    payload: Mapping[str, object],
) -> str:
    """Render a PASS/WARN/FAIL ingestion summary from the L6 module fragment."""

    normalized_task_kind = task_kind.strip()
    fragment_id = _TASK_KIND_TO_FRAGMENT_ID.get(normalized_task_kind)
    if fragment_id is None:
        raise ValueError(f"unsupported result summary task_kind: {task_kind}")

    status = verification_status.strip().upper()
    if status not in _SUPPORTED_STATUSES:
        raise ValueError(
            f"unsupported verification_status for result summary: {verification_status}"
        )

    template = _load_result_summary_templates()[fragment_id][status]
    normalized_payload = _normalize_payload(fragment_id=fragment_id, payload=payload)
    return _render_template(template, normalized_payload).strip()


@cache
def _load_result_summary_templates() -> dict[str, dict[str, str]]:
    manifest_payload = _load_manifest_payload()
    fragment_paths = _result_summary_fragment_paths(manifest_payload)
    templates: dict[str, dict[str, str]] = {}
    for fragment_id, fragment_path in fragment_paths.items():
        sections = _parse_result_summary_sections(fragment_path.read_text(encoding="utf-8"))
        if fragment_id not in sections:
            raise ValueError(f"result_summary fragment missing section: {fragment_id}")
        templates[fragment_id] = sections[fragment_id]
    return templates


def _load_manifest_payload() -> Mapping[str, object]:
    payload = json.loads(INGESTION_MANIFEST_PATH.read_text(encoding="utf-8"))
    if not isinstance(payload, Mapping):
        raise ValueError("invalid ingestion manifest: root must be object")
    return cast(Mapping[str, object], payload)


def _result_summary_fragment_paths(
    manifest_payload: Mapping[str, object],
) -> dict[str, Path]:
    raw_fragments = manifest_payload.get("fragments")
    if not isinstance(raw_fragments, list):
        raise ValueError("invalid ingestion manifest: fragments must be a list")

    prompt_root = INGESTION_MANIFEST_PATH.parent.resolve()
    paths: dict[str, Path] = {}
    for raw_fragment in raw_fragments:
        if not isinstance(raw_fragment, Mapping):
            raise ValueError("invalid ingestion manifest: fragment entry must be object")
        fragment_id = _required_str(raw_fragment, "fragment_id")
        if fragment_id not in {"ocr.result_summary", "bank_statement.result_summary"}:
            continue
        schema_version = _required_str(raw_fragment, "schema_version")
        if schema_version != "1":
            raise ValueError(f"unsupported result_summary schema_version: {schema_version}")
        fragment_path_text = _required_str(raw_fragment, "path")
        fragment_path = (INGESTION_MANIFEST_PATH.parent / fragment_path_text).resolve()
        # fragment path 必须留在 ingestion prompt pack 内；manifest 是受控配置，
        # 但仍做相对路径校验，避免未来误写 ../ 让 renderer 读取任意文件。
        try:
            fragment_path.relative_to(prompt_root)
        except ValueError as exc:
            raise ValueError(
                f"result_summary fragment path escapes prompt pack root: {fragment_path_text}"
            ) from exc
        if not fragment_path.exists():
            raise ValueError(f"result_summary fragment file not found: {fragment_path}")
        paths[fragment_id] = fragment_path

    missing = {"ocr.result_summary", "bank_statement.result_summary"} - set(paths)
    if missing:
        raise ValueError(f"missing result_summary fragments: {', '.join(sorted(missing))}")
    return paths


def _required_str(payload: Mapping[object, object], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"invalid result_summary manifest fragment {key}")
    return value


def _parse_result_summary_sections(body: str) -> dict[str, dict[str, str]]:
    matches = list(_SECTION_HEADING_RE.finditer(body))
    sections: dict[str, dict[str, str]] = {}
    for index, match in enumerate(matches):
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(body)
        fragment_id = match.group("fragment_id")
        status = match.group("status")
        section_body = body[start:end].strip()
        if not section_body:
            raise ValueError(f"empty result_summary section: {fragment_id} {status}")
        sections.setdefault(fragment_id, {})[status] = section_body

    for fragment_id, status_templates in sections.items():
        missing_statuses = _SUPPORTED_STATUSES - set(status_templates)
        if missing_statuses:
            raise ValueError(
                f"result_summary section {fragment_id} missing statuses: "
                f"{', '.join(sorted(missing_statuses))}"
            )
    return sections


def _normalize_payload(
    *,
    fragment_id: str,
    payload: Mapping[str, object],
) -> dict[str, object]:
    # 各业务 renderer 的字段名保持原样输出给结构化 payload；L6 只在
    # 模板渲染前做轻量别名归一，避免把 invoice/bank renderer 改成 prompt 专用形状。
    normalized = {str(key): value for key, value in payload.items()}
    if fragment_id == "ocr.result_summary":
        normalized["vendor"] = _first_present(
            payload,
            "vendor",
            "vendor_name",
            "supplier_name",
        )
    if fragment_id == "bank_statement.result_summary":
        normalized["vendor"] = _first_present(payload, "bank_brand", "vendor")
        normalized["prd09_status_text"] = _bank_prd09_status_text(payload)

    normalized["warnings"] = _format_issue_list(payload.get("warnings"))
    normalized["failure_reasons"] = _format_issue_list(payload.get("failure_reasons"))
    return normalized


def _first_present(payload: Mapping[str, object], *keys: str) -> object:
    for key in keys:
        value = payload.get(key)
        if value is not None and str(value).strip():
            return value
    return _SAFE_MISSING_VALUE


def _format_issue_list(value: object) -> str:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        return f"- {_SAFE_MISSING_VALUE}"

    lines: list[str] = []
    for item in value:
        if isinstance(item, Mapping):
            code = _clean_text(item.get("code")) or "UNKNOWN"
            message = _clean_text(item.get("msg")) or code
            lines.append(f"- {code}: {message}")
            continue
        text = _clean_text(item)
        if text:
            lines.append(f"- {text}")
    return "\n".join(lines) if lines else f"- {_SAFE_MISSING_VALUE}"


def _bank_prd09_status_text(payload: Mapping[str, object]) -> str:
    # 中文注释：银行流水 PASS 文案必须跟随 renderer 的正式状态字段。
    # 已创建下游 source-intake 时可以说明“已进入后续流程”，但不能把内部术语
    # （例如 PRD09、source-intake、结构化动作）直接暴露给终端用户，也不能把
    # 解析输出包装成最终财务结论；未看到下游任务时仍保守指向任务详情。
    prd09_status = _normalized_text(payload.get("prd09_intake_status"))
    if prd09_status in {"created", "accepted"}:
        downstream_flow = _bank_downstream_flow_label(payload.get("prd09_downstream_job_types"))
        return f"结果已保存，并已进入{downstream_flow}。"
    if _normalized_text(payload.get("formal_result_status")) == "persisted":
        return "结果已保存，后续处理状态请以任务详情为准。"
    return "当前结果已整理完成，后续处理状态请以任务详情为准。"


def _bank_downstream_flow_label(value: object) -> str:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        return "后续处理流程"
    job_types = {str(item).strip() for item in value if str(item).strip()}
    if {"classification", "reconciliation"}.issubset(job_types):
        return "后续分类和对账流程"
    if "classification" in job_types:
        return "后续分类流程"
    if "reconciliation" in job_types:
        return "后续对账流程"
    return "后续处理流程"


def _normalized_text(value: object) -> str:
    if value is None:
        return ""
    return str(value).strip().casefold()


def _render_template(template: str, payload: Mapping[str, object]) -> str:
    format_template = _MUSTACHE_TOKEN_RE.sub(_to_format_placeholder, template)
    return format_template.format_map(_SafeFormatPayload(payload))


def _to_format_placeholder(match: re.Match[str]) -> str:
    placeholder_name = match.group(1).strip()
    if not _PLACEHOLDER_NAME_RE.fullmatch(placeholder_name):
        return _SAFE_MISSING_VALUE
    return "{" + placeholder_name + "}"


class _SafeFormatPayload(dict[str, str]):
    def __init__(self, payload: Mapping[str, object]) -> None:
        super().__init__({key: _clean_text(value) for key, value in payload.items()})

    def __missing__(self, key: str) -> str:
        return _SAFE_MISSING_VALUE


def _clean_text(value: object) -> str:
    if value is None:
        return _SAFE_MISSING_VALUE
    text = str(value).strip()
    if not text:
        return _SAFE_MISSING_VALUE
    # payload 是业务 renderer 输出而非模板代码。遇到花括号或
    # Python 风格双下划线片段时直接降级，避免表达式形态进入用户回复。
    if "{" in text or "}" in text or "__" in text:
        return _SAFE_MISSING_VALUE
    return text
