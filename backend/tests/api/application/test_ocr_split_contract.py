from __future__ import annotations

from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[3]
APPLICATION_ROOT = BACKEND_ROOT / "api/src/keeya_api/application"


def _line_count(relative_path: str) -> int:
    return len((BACKEND_ROOT / relative_path).read_text(encoding="utf-8").splitlines())


def test_ocr_application_facade_is_split_under_800_lines() -> None:
    """20260419-15 要求 `ocr.py` 降到 800 行以下，同时保留 public facade。"""

    assert _line_count("api/src/keeya_api/application/ocr.py") < 800


def test_ocr_split_modules_exist_and_stay_under_800_lines() -> None:
    """OCR submit / confirm / prompt dispatch 拆到职责明确的小模块。"""

    for module_name in [
        "ocr_submission_service.py",
        "ocr_confirmation_service.py",
        "ocr_prompt_dispatch_service.py",
        "ocr_prompt_dispatch_service_policy.py",
        "ocr_prompt_dispatch_service_evidence.py",
        "ocr_prompt_dispatch_service_prompt_builder.py",
    ]:
        assert (APPLICATION_ROOT / module_name).exists()
        assert _line_count(f"api/src/keeya_api/application/{module_name}") < 400


def test_ocr_prompt_dispatch_hash_stays_stable_after_split() -> None:
    """OCR prompt runtime 拆分前后的 layer hash 必须保持稳定。"""

    from keeya_api.application.ocr_runtime import build_ocr_runtime_context
    from keeya_api.infra.ocr_prompt_reference import resolve_ocr_prompt_runtime
    from keeya_api.infra.prompt_layers.runtime_evidence import hash_prompt_layers

    runtime_context = build_ocr_runtime_context(
        actor_id="user_finance_1",
        role="finance",
        channel="desktop",
        source_channel="desktop",
        locale="fr-FR",
        company_id="company_demo",
    )
    prompt_runtime = resolve_ocr_prompt_runtime(
        "ocr.parse_invoice_document",
        runtime_context=runtime_context,
    )

    assert (
        hash_prompt_layers(prompt_runtime.layers)
        == "sha256:38ec192d177937251efc432bcc7f7b36854de72c4e68ce22a39271210b6f9bdb"
    )


def test_ocr_prompt_dispatch_facade_keeps_confirmation_patch_seam() -> None:
    """confirmation service 依赖的 private seam 拆分后仍由 facade re-export。"""

    import keeya_api.application.ocr_prompt_dispatch_service as dispatch_app

    for exported_name in [
        "PARSE_INVOICE_TOOL",
        "CONFIRM_FIELDS_TOOL",
        "MARK_INVALID_TOOL",
        "OCR_PROMPT_ID_BY_TOOL_NAME",
        "OcrPromptDispatchObservation",
        "_dispatch_ocr_tool",
        "_log_ocr_prompt_completed",
        "_log_ocr_prompt_reference",
        "_log_ocr_task_correlation",
        "_log_ocr_telemetry",
        "_resolve_ocr_prompt_reference",
    ]:
        assert hasattr(dispatch_app, exported_name)


def test_ocr_public_facade_and_patch_seam_stay_compatible() -> None:
    """router 和历史测试仍可以从 `keeya_api.application.ocr` 访问 public API。"""

    import keeya_api.application.ocr as ocr_app

    for exported_name in [
        "OcrMarkInvalidRequest",
        "OCR_JOB_TYPE",
        "PARSE_INVOICE_TOOL",
        "CONFIRM_FIELDS_TOOL",
        "MARK_INVALID_TOOL",
        "dispatch_tool_call",
        "submit_invoice_ocr",
        "submit_confirm_parsed_fields",
        "submit_mark_invalid",
        "submit_employee_team_action",
        "get_ocr_task",
    ]:
        assert hasattr(ocr_app, exported_name)
