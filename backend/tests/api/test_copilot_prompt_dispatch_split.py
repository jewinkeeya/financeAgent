from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
APPLICATION_DIR = REPO_ROOT / "backend" / "api" / "src" / "keeya_api" / "application"


def _line_count(path: Path) -> int:
    return len(path.read_text(encoding="utf-8").splitlines())


def test_prompt_dispatch_facade_stays_below_20260419_13_split_budget() -> None:
    """20260419-13 触碰 prompt_dispatch 后，facade 必须低于 550 行。"""

    assert _line_count(APPLICATION_DIR / "prompt_dispatch.py") < 550


def test_prompt_dispatch_public_import_contracts_in_fresh_process() -> None:
    """主聊天和 verifier 仍应从 prompt_dispatch facade 读取原有 public 函数。"""

    code = """
from keeya_api.application import prompt_dispatch
assert prompt_dispatch.resolve_prompt_runtime
assert prompt_dispatch.dispatch_tools
assert prompt_dispatch.dispatch_provider_tools
assert prompt_dispatch.build_main_chat_prompt_selection_evidence
assert prompt_dispatch.consume_verifier_evidence
assert prompt_dispatch.extract_attachment_intake_context
from keeya_api.application import prompt_dispatch_intake
assert prompt_dispatch_intake.extract_attachment_intake_context
assert prompt_dispatch_intake.extract_latest_user_message
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        check=False,
        cwd=REPO_ROOT,
        text=True,
    )

    assert result.returncode == 0, result.stderr
