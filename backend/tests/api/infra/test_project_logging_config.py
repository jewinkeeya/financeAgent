from __future__ import annotations

import logging

import pytest


def test_project_logging_config_respects_debug_level(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from keeya_api.infra.logging_config import configure_project_logging

    root_logger = logging.getLogger()
    project_logger = logging.getLogger("keeya_api.diagnostic")
    original_root_handlers = list(root_logger.handlers)
    original_root_level = root_logger.level
    original_project_level = project_logger.level
    original_project_propagate = project_logger.propagate

    try:
        root_logger.handlers[:] = []
        project_logger.handlers[:] = []
        project_logger.propagate = True
        monkeypatch.setenv("KEEYA_LOG_LEVEL", "debug")

        configure_project_logging()
        project_logger.debug("debug-visible-marker")

        captured = capsys.readouterr()
        assert "DEBUG keeya_api.diagnostic debug-visible-marker" in captured.err
    finally:
        root_logger.handlers[:] = original_root_handlers
        root_logger.setLevel(original_root_level)
        project_logger.setLevel(original_project_level)
        project_logger.propagate = original_project_propagate


def test_project_logging_config_emits_debug_startup_marker(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from keeya_api.infra.logging_config import configure_project_logging

    root_logger = logging.getLogger()
    config_logger = logging.getLogger("keeya_api.infra.logging_config")
    original_root_handlers = list(root_logger.handlers)
    original_root_level = root_logger.level
    original_config_level = config_logger.level
    original_config_propagate = config_logger.propagate

    try:
        root_logger.handlers[:] = []
        config_logger.handlers[:] = []
        config_logger.propagate = True
        monkeypatch.setenv("KEEYA_LOG_LEVEL", "debug")

        configure_project_logging()

        captured = capsys.readouterr()
        assert (
            "DEBUG keeya_api.infra.logging_config "
            "project.logging.debug_enabled level=debug"
        ) in captured.err
    finally:
        root_logger.handlers[:] = original_root_handlers
        root_logger.setLevel(original_root_level)
        config_logger.setLevel(original_config_level)
        config_logger.propagate = original_config_propagate


def test_project_logging_config_defaults_to_info(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from keeya_api.infra.logging_config import configure_project_logging

    root_logger = logging.getLogger()
    project_logger = logging.getLogger("keeya_api.diagnostic")
    original_root_handlers = list(root_logger.handlers)
    original_root_level = root_logger.level
    original_project_level = project_logger.level
    original_project_propagate = project_logger.propagate

    try:
        root_logger.handlers[:] = []
        project_logger.handlers[:] = []
        project_logger.propagate = True
        monkeypatch.delenv("KEEYA_LOG_LEVEL", raising=False)

        configure_project_logging()
        project_logger.debug("debug-hidden-marker")
        project_logger.info("info-visible-marker")

        captured = capsys.readouterr()
        assert "debug-hidden-marker" not in captured.err
        assert "INFO keeya_api.diagnostic info-visible-marker" in captured.err
    finally:
        root_logger.handlers[:] = original_root_handlers
        root_logger.setLevel(original_root_level)
        project_logger.setLevel(original_project_level)
        project_logger.propagate = original_project_propagate


def test_project_logging_config_only_reads_project_log_level_env(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from keeya_api.infra.logging_config import configure_project_logging

    root_logger = logging.getLogger()
    project_logger = logging.getLogger("keeya_api.legacy_log_level_probe")
    original_root_handlers = list(root_logger.handlers)
    original_root_level = root_logger.level
    original_project_level = project_logger.level
    original_project_propagate = project_logger.propagate

    try:
        root_logger.handlers[:] = []
        project_logger.handlers[:] = []
        project_logger.propagate = True
        monkeypatch.delenv("KEEYA_LOG_LEVEL", raising=False)
        monkeypatch.setenv("UNUSED_SECONDARY_LOG_LEVEL", "debug")

        resolved_level = configure_project_logging()
        project_logger.debug("secondary-debug-hidden-marker")
        project_logger.info("secondary-info-visible-marker")

        captured = capsys.readouterr()
        assert resolved_level == "info"
        assert "secondary-debug-hidden-marker" not in captured.err
        assert "INFO keeya_api.legacy_log_level_probe secondary-info-visible-marker" in captured.err
    finally:
        root_logger.handlers[:] = original_root_handlers
        root_logger.setLevel(original_root_level)
        project_logger.setLevel(original_project_level)
        project_logger.propagate = original_project_propagate
