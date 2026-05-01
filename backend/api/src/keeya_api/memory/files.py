"""memory working set 文件工具。

这里封装 session working set 与企业 memory 目录的初始化、写入和读取逻辑，
保证 runtime 生成的 Markdown/JSON 结构保持稳定，并把短期工作集与
company 级 topic 目录的初始化边界收口到同一处。
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from keeya_api.memory.scope import MemoryScope

_WORKING_SET_TITLES = {
    "recent-turns.md": "Recent Turns",
    "request-context.md": "Request Context",
    "session-memory.md": "Session Memory",
    "recalled-memory.md": "Recalled Memory",
}
_COMPANY_DERIVED_DIRECTORIES = (
    "pinned",
    "history/session-summaries",
)
_TOPIC_DIRECTORIES = (
    "rules",
    "vendors",
    "invoices",
    "banks",
    "user",
    "feedback",
    "project",
    "reference",
    "archived",
)
_JSON_BLOCK_PATTERN = re.compile(r"```json\n(.*?)\n```", re.DOTALL)
_MAX_RECENT_TURNS = 15


def ensure_memory_workspace(scope: MemoryScope) -> None:
    """确保指定 scope 所需的目录和 working set 骨架文件已存在。"""

    scope.topics_root.mkdir(parents=True, exist_ok=True)
    scope.session_root.mkdir(parents=True, exist_ok=True)
    for directory_name in _COMPANY_DERIVED_DIRECTORIES:
        # 中文注释：PRD10 的 L0 pinned 与 L2.5 history summaries 都是 company 级
        # 的衍生层，不属于 session working set，也不应该混进 topic 目录。
        # 这里在统一 workspace 初始化时提前建好目录，保证 API 与 worker
        # 两条链路写入这些衍生产物时有同一份路径真相源。
        (scope.company_root / directory_name).mkdir(parents=True, exist_ok=True)

    for directory_name in _TOPIC_DIRECTORIES:
        (scope.topics_root / directory_name).mkdir(parents=True, exist_ok=True)

    memory_index_path = scope.company_root / "MEMORY.md"
    if not memory_index_path.exists():
        memory_index_path.write_text(_build_memory_index_template(), encoding="utf-8")

    for filename in _WORKING_SET_TITLES:
        working_set_path = scope.session_root / filename
        if working_set_path.exists():
            continue
        empty_payload: object = [] if filename in {"recent-turns.md", "recalled-memory.md"} else {}
        _write_markdown_payload(
            working_set_path,
            title=_WORKING_SET_TITLES[filename],
            payload=empty_payload,
        )


def append_recent_turn(
    scope: MemoryScope,
    *,
    actor: str,
    summary: str,
    occurred_at: str,
) -> Path:
    """追加一条 recent turn 摘要，并只保留窗口内最近的记录。"""

    recent_turns_path = scope.session_root / "recent-turns.md"
    turns = read_working_set_payload(recent_turns_path)
    if not isinstance(turns, list):
        turns = []
    turns.append(
        {
            "actor": actor,
            "summary": summary,
            "occurred_at": occurred_at,
        }
    )
    trimmed_turns = turns[-_MAX_RECENT_TURNS:]
    _write_markdown_payload(
        recent_turns_path,
        title=_WORKING_SET_TITLES["recent-turns.md"],
        payload=trimmed_turns,
    )
    return recent_turns_path


def rewrite_request_context(scope: MemoryScope, payload: Mapping[str, object]) -> Path:
    """重写当前请求的 `request-context` working set 文件。"""

    request_context_path = scope.session_root / "request-context.md"
    _write_markdown_payload(
        request_context_path,
        title=_WORKING_SET_TITLES["request-context.md"],
        payload=dict(payload),
    )
    return request_context_path


def rewrite_session_memory(scope: MemoryScope, payload: Mapping[str, object]) -> Path:
    """重写当前 session 的 `session-memory` working set 文件。"""

    session_memory_path = scope.session_root / "session-memory.md"
    _write_markdown_payload(
        session_memory_path,
        title=_WORKING_SET_TITLES["session-memory.md"],
        payload=dict(payload),
    )
    return session_memory_path


def read_working_set_payload(path: Path) -> Any:
    """读取 working set Markdown 文件中嵌入的 JSON payload。"""

    contents = path.read_text(encoding="utf-8")
    match = _JSON_BLOCK_PATTERN.search(contents)
    if match is None:
        raise ValueError(f"working set payload is missing json block: {path}")
    return json.loads(match.group(1))


def write_working_set_payload(path: Path, *, title: str, payload: object) -> Path:
    """写入 working set payload，并返回目标路径以便链式调用。"""

    _write_markdown_payload(path, title=title, payload=payload)
    return path


def _write_markdown_payload(path: Path, *, title: str, payload: object) -> None:
    """把 payload 按 fenced JSON block 形式持久化为 Markdown 文件。"""

    path.write_text(
        "\n".join(
            [
                f"# {title}",
                "",
                "```json",
                json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
                "```",
                "",
            ]
        ),
        encoding="utf-8",
    )


def _build_memory_index_template() -> str:
    """生成企业级 `MEMORY.md` 的初始索引模板。"""

    lines = [
        "# Memory Index",
        "",
        "> Wave C 仅初始化企业级入口索引；topic 正文仍由各自目录独立维护。",
        "",
    ]
    for directory_name in _TOPIC_DIRECTORIES[:-1]:
        lines.extend([f"## {directory_name}", "- pending", ""])
    lines.extend(["## archived", "- pending", ""])
    return "\n".join(lines)
