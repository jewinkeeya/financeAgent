from __future__ import annotations

import logging

import pytest

from keeya_skills.llm_debug_logging import (
    LLM_DEBUG_LOGGER_NAME,
    log_llm_request,
)


def test_llm_debug_request_is_visible_without_root_logging(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """本地开发启用 LLM debug 时，即使 uvicorn 未暴露 root handler 也要能看到日志。"""

    monkeypatch.setenv("KEEYA_LLM_DEBUG_LOGGING", "true")
    root_logger = logging.getLogger()
    llm_logger = logging.getLogger(LLM_DEBUG_LOGGER_NAME)
    original_root_handlers = list(root_logger.handlers)
    original_llm_handlers = list(llm_logger.handlers)
    original_llm_level = llm_logger.level
    original_llm_propagate = llm_logger.propagate

    try:
        root_logger.handlers[:] = []
        llm_logger.handlers[:] = []

        call_id = log_llm_request(
            call_site="diagnostic.visible",
            provider="test-provider",
            model="test-model",
            request={"prompt": "visible-marker"},
        )

        captured = capsys.readouterr()
        assert call_id is not None
        assert "llm.request" in captured.err
        assert "diagnostic.visible" in captured.err
        assert "visible-marker" in captured.err
    finally:
        root_logger.handlers[:] = original_root_handlers
        llm_logger.handlers[:] = original_llm_handlers
        llm_logger.setLevel(original_llm_level)
        llm_logger.propagate = original_llm_propagate


def test_llm_debug_logger_respects_project_log_level(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """LLM 调试日志使用项目级日志阈值，而不是维护一套独立 INFO/DEBUG 级别。"""

    monkeypatch.setenv("KEEYA_LLM_DEBUG_LOGGING", "true")
    monkeypatch.setenv("KEEYA_LOG_LEVEL", "warning")
    root_logger = logging.getLogger()
    llm_logger = logging.getLogger(LLM_DEBUG_LOGGER_NAME)
    original_root_handlers = list(root_logger.handlers)
    original_llm_handlers = list(llm_logger.handlers)
    original_llm_level = llm_logger.level
    original_llm_propagate = llm_logger.propagate

    try:
        root_logger.handlers[:] = []
        llm_logger.handlers[:] = []

        call_id = log_llm_request(
            call_site="diagnostic.hidden",
            provider="test-provider",
            model="test-model",
            request={"prompt": "hidden-marker"},
        )

        captured = capsys.readouterr()
        assert call_id is not None
        assert "hidden-marker" not in captured.err
        assert llm_logger.level == logging.WARNING
    finally:
        root_logger.handlers[:] = original_root_handlers
        llm_logger.handlers[:] = original_llm_handlers
        llm_logger.setLevel(original_llm_level)
        llm_logger.propagate = original_llm_propagate
