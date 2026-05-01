from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
APPLICATION_DIR = REPO_ROOT / "backend" / "api" / "src" / "keeya_api" / "application"


def _line_count(path: Path) -> int:
    return len(path.read_text(encoding="utf-8").splitlines())


def test_reporting_facade_stays_below_emergency_split_budget() -> None:
    """20260419-10 要求 reporting.py 拆分后保持在 900 行以下。"""

    assert _line_count(APPLICATION_DIR / "reporting.py") < 900


def test_reporting_engine_stays_below_20260419_13_split_budget() -> None:
    """20260419-13 要求 reporting_engine.py 二次拆分后低于 800 行。"""

    assert _line_count(APPLICATION_DIR / "reporting_engine.py") < 800


def test_reporting_split_modules_stay_below_business_source_hard_limit() -> None:
    """新增 reporting_*.py 也必须低于 1500 行业务源码硬阈值。"""

    for path in APPLICATION_DIR.glob("reporting_*.py"):
        assert _line_count(path) < 1500, path.name


def test_reporting_facade_import_contracts_in_fresh_process() -> None:
    """facade/router/worker 旧导入路径必须在干净解释器中仍可用。"""

    code = """
import keeya_api.application.reporting as reporting
assert reporting.ReportingError
assert reporting.generate_report_artifact
assert reporting._generate_report_artifact_core
import keeya_api.routers.reporting
import keeya_worker.runtime.report_generation
"""
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(sys.path),
    }
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        check=False,
        cwd=REPO_ROOT,
        env=env,
        text=True,
    )

    assert result.returncode == 0, result.stderr
