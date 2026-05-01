from __future__ import annotations

import ast
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = BACKEND_ROOT.parent
COPILOTKIT_SOURCE = BACKEND_ROOT / "api/src/keeya_api/routers/copilotkit.py"


def test_main_chat_sse_depth_smoke_event_contract_covers_reconnect_sequence() -> None:
    """CI 级断言主聊天深度 smoke 依赖的 SSE 事件语义未退化。"""

    # 中文注释：真实浏览器 HAR/截图不在 CI 里伪造，这里只锁住浏览器
    # 手工 smoke 会核验的后端协议事件集合，确保 Desktop reconnect 的四类场景
    # 至少仍有 run/tool/error/result/keep-alive 这些可观测信号。
    source = COPILOTKIT_SOURCE.read_text()
    tree = ast.parse(source)
    assert _literal_assignment(tree, "SSE_KEEP_ALIVE_COMMENT") == ": keep_alive\n\n"
    assert _literal_assignment(tree, "AG_UI_EVENT_TO_COMPAT_EVENT") == {
        "RUN_STARTED": "run_started",
        "RUN_FINISHED": "run_result",
        "RUN_ERROR": "error",
        "TOOL_CALL_START": "tool_call_started",
        "TOOL_CALL_RESULT": "tool_call_result",
    }
    assert '"type": "RUN_STARTED"' in source
    assert '"type": "RUN_FINISHED"' in source
    assert '"type": "RUN_ERROR"' in source
    assert '"type": "TOOL_CALL_START"' in source
    assert '"type": "TOOL_CALL_RESULT"' in source
    assert '"keeya_sse_event"' in source
    assert '"provider_error_code": "copilot_run_failed"' in source


def test_main_chat_shared_run_result_schema_remains_single_frontend_source() -> None:
    """避免 Web/Desktop/Teams 为 Main Chat run_result 各自复制 schema。"""

    # 中文注释：本测试只检查源码结构，不把它包装成真实跨端浏览器证据。
    # 真实 Web/Desktop/Teams 接续证据仍必须由 verification 文档里的 HAR/截图提供。
    run_result_files = sorted(
        path.relative_to(REPO_ROOT).as_posix()
        for path in (REPO_ROOT / "frontend").rglob("src/**/main-chat-run-result*.ts")
    )

    assert run_result_files == ["frontend/web/src/lib/main-chat-run-result.ts"]

    source = (REPO_ROOT / "frontend/web/src/lib/main-chat-run-result.ts").read_text()
    assert '"token_expired"' in source
    assert "promptSelectionHash" in source
    assert "prompt_selection_evidence" in source
    assert "buildMainChatTaskActionEntry" in source


def _literal_assignment(tree: ast.Module, name: str) -> object:
    # 中文注释：源码级检查避免 import router 时加载 provider/skills 链路。
    # 这条 E2E 只关心事件常量是否退化，不应该触发真实 provider 初始化。
    for node in tree.body:
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == name
        ):
            return ast.literal_eval(node.value)
        if not isinstance(node, ast.Assign):
            continue
        if not any(isinstance(target, ast.Name) and target.id == name for target in node.targets):
            continue
        return ast.literal_eval(node.value)
    raise AssertionError(f"{name} assignment not found")
