from __future__ import annotations

import hashlib
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, select

from keeya_api.infra.database import reset_engine_cache
from keeya_api.infra.ocr_task_store import create_ocr_submission
from keeya_api.tool_runtime.dispatcher import dispatch_tool_call as real_dispatch_tool_call
from keeya_domain import SourceChannel
from keeya_skills.ingestion import service as ingestion_service
from keeya_skills.ingestion.image_preprocessor import (
    HEIC_CONVERSION_FAILED,
    IMAGE_QUALITY_TOO_LOW,
    SOURCE_FILE_SIZE_EXCEEDED,
    OcrPreprocessingResult,
)
from keeya_skills.result import SkillResult
from migrations.schema import (
    companies,
    job_check_results,
    jobs,
    metadata,
    source_files,
    users,
)
from tests.skills.excel_fixture_helpers import build_xlsx_workbook


def _bootstrap_runtime_db(tmp_path: Path) -> tuple[str, Path]:
    database_url = f"sqlite:///{tmp_path / 'ocr_preprocessing_worker.db'}"
    store_root = tmp_path / "source_store"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(
            users.insert(),
            [{"id": "user_finance_1", "email": "finance@example.com"}],
        )
    engine.dispose()
    return database_url, store_root


def _insert_source_file(
    *,
    database_url: str,
    store_root: Path,
    source_file_id: str,
    storage_key: str,
    content: bytes,
    mime_type: str,
    source_channel: str = "desktop",
    write_storage: bool = True,
) -> None:
    if write_storage:
        target = store_root / storage_key
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            source_files.insert().values(
                id=source_file_id,
                company_id="company_demo",
                storage_key=storage_key,
                mime_type=mime_type,
                file_size=len(content),
                checksum=hashlib.sha256(content).hexdigest(),
                source_channel=source_channel,
                uploader_id="user_finance_1",
            )
        )
    engine.dispose()


def _submit_job(*, source_file_id: str, source_channel: str = "desktop") -> str:
    submission = create_ocr_submission(
        company_id="company_demo",
        source_file_id=source_file_id,
        source_channel=SourceChannel(source_channel),
        initiator_id="user_finance_1",
    )
    return submission.job_id


def _passing_skill_result() -> SkillResult:
    return SkillResult(
        skill="ingestion",
        action="parse_invoice_document",
        status="ok",
        payload={
            "message": "OCR completed",
            "checker": {
                "verification_status": "PASS",
                "required_action_type": None,
                "checker_message": "OCR completed",
                "reason_codes": [],
            },
            "normalized_values": {
                "supplier_name": "ACME",
                "invoice_date": "2026-04-17",
                "amount_ttc": 120.0,
            },
        },
    )


def _check_rows(database_url: str) -> list[dict[str, object]]:
    engine = create_engine(database_url)
    with engine.begin() as connection:
        rows = (
            connection.execute(
                select(job_check_results).order_by(
                    job_check_results.c.checked_at,
                    job_check_results.c.id,
                )
            )
            .mappings()
            .all()
        )
    engine.dispose()
    return [dict(row) for row in rows]


def _job_row(database_url: str) -> Mapping[str, object]:
    engine = create_engine(database_url)
    with engine.begin() as connection:
        row = connection.execute(select(jobs)).mappings().one()
    engine.dispose()
    return row


def test_worker_passes_preprocessed_path_to_dispatch_and_cleans_temp_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_passes_preprocessed_path_to_dispatch_and_cleans_temp_file
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url, store_root = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("KEEYA_SOURCE_FILE_STORE_DIR", str(store_root))
    reset_engine_cache()
    _insert_source_file(
        database_url=database_url,
        store_root=store_root,
        source_file_id="file_preprocessed",
        storage_key="uploads/file_preprocessed.png",
        content=b"image-bytes",
        mime_type="image/png",
    )
    _submit_job(source_file_id="file_preprocessed")
    preprocessed_path = tmp_path / "preprocessed.jpg"
    dispatch_saw_path = False

    def fake_preprocess(*_args: object, **_kwargs: object) -> OcrPreprocessingResult:
        preprocessed_path.write_bytes(b"\xff\xd8jpeg\xff\xd9")
        return OcrPreprocessingResult.ready(
            source_path=store_root / "uploads/file_preprocessed.png",
            output_path=preprocessed_path,
            metadata={
                "original_format": "png",
                "output_format": "jpeg",
                "converted": False,
                "width": 320,
                "height": 240,
            },
        )

    def fake_dispatch(
        _tool_name: str,
        context: object,
        arguments: Mapping[str, object],
    ) -> SkillResult:
        nonlocal dispatch_saw_path
        path = Path(str(arguments["preprocessed_file_path"]))
        assert path.exists()
        assert path.read_bytes().startswith(b"\xff\xd8")
        metadata = context.metadata
        assert isinstance(metadata, Mapping)
        preprocessing = metadata["ocr_preprocessing"]
        assert isinstance(preprocessing, Mapping)
        assert preprocessing["original_format"] == "png"
        assert preprocessing["temporary_file_path"] == str(path)
        dispatch_saw_path = True
        return _passing_skill_result()

    with patch(
        "keeya_worker.runtime.ocr.preprocess_ocr_file",
        side_effect=fake_preprocess,
    ), patch("keeya_worker.runtime.ocr.dispatch_tool_call", side_effect=fake_dispatch):
        from keeya_worker.runtime.ocr import process_queued_ocr_job

        assert process_queued_ocr_job() is True

    assert dispatch_saw_path is True
    assert not preprocessed_path.exists()
    reset_engine_cache()


@pytest.mark.parametrize(
    ("error_code", "required_action"),
    [
        (IMAGE_QUALITY_TOO_LOW, "upload_missing_file"),
        (SOURCE_FILE_SIZE_EXCEEDED, "upload_missing_file"),
    ],
)
def test_worker_terminal_precheck_skips_dispatch_and_verifier(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error_code: str,
    required_action: str,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_terminal_precheck_skips_dispatch_and_verifier
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url, store_root = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("KEEYA_SOURCE_FILE_STORE_DIR", str(store_root))
    reset_engine_cache()
    _insert_source_file(
        database_url=database_url,
        store_root=store_root,
        source_file_id=f"file_{error_code.lower()}",
        storage_key=f"uploads/{error_code.lower()}.png",
        content=b"image-bytes",
        mime_type="image/png",
    )
    _submit_job(source_file_id=f"file_{error_code.lower()}")

    class FailingVerifierProvider:
        def run_agent(self, **_kwargs: object) -> dict[str, object]:
            raise AssertionError("terminal precheck must not call verifier")

    result = OcrPreprocessingResult.terminal_error(
        source_path=store_root / f"uploads/{error_code.lower()}.png",
        error_code=error_code,
        message=error_code,
        metadata={"original_format": "png", "width": 100, "height": 100},
    )

    with patch(
        "keeya_worker.runtime.ocr.preprocess_ocr_file",
        return_value=result,
    ), patch("keeya_worker.runtime.ocr.dispatch_tool_call") as dispatch_mock:
        from keeya_worker.runtime.ocr import process_queued_ocr_job

        assert process_queued_ocr_job(verifier_provider=FailingVerifierProvider()) is True

    dispatch_mock.assert_not_called()
    check_rows = _check_rows(database_url)
    assert len(check_rows) == 1
    assert check_rows[0]["status"] == "FAIL"
    assert check_rows[0]["reason_code"] == error_code
    details = check_rows[0]["details_json"]
    assert isinstance(details, Mapping)
    assert details["failure_type"] == "file_quality"
    assert details["reason_codes"] == [error_code]
    assert details["required_action_type"] == required_action
    assert details["source_file_id"] == f"file_{error_code.lower()}"
    job_row = _job_row(database_url)
    assert job_row["task_state"] == "failed"
    assert job_row["verification_status"] == "FAIL"
    reset_engine_cache()


def test_worker_routes_scanned_pdf_to_provider_dispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    扫描件 PDF 不能在预处理阶段直接 terminal fail；它应保留原 PDF，
    交给视觉 OCR provider 识别，再由 checker 决定业务可信度。
    """
    database_url, store_root = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("KEEYA_SOURCE_FILE_STORE_DIR", str(store_root))
    reset_engine_cache()
    _insert_source_file(
        database_url=database_url,
        store_root=store_root,
        source_file_id="file_scanned_pdf",
        storage_key="uploads/file_scanned_pdf.pdf",
        content=b"%PDF-1.7\nscanned",
        mime_type="application/pdf",
    )
    _submit_job(source_file_id="file_scanned_pdf")
    source_path = store_root / "uploads/file_scanned_pdf.pdf"
    dispatch_saw_pdf = False

    def fake_preprocess(*_args: object, **_kwargs: object) -> OcrPreprocessingResult:
        return OcrPreprocessingResult.ready(
            source_path=source_path,
            output_path=source_path,
            metadata={
                "original_format": "pdf",
                "output_format": "pdf",
                "pdf_text_usable": False,
            },
        )

    def fake_dispatch(
        _tool_name: str,
        context: object,
        arguments: Mapping[str, object],
    ) -> SkillResult:
        nonlocal dispatch_saw_pdf
        assert arguments["preprocessed_file_path"] == str(source_path)
        metadata = context.metadata
        assert isinstance(metadata, Mapping)
        preprocessing = metadata["ocr_preprocessing"]
        assert isinstance(preprocessing, Mapping)
        assert preprocessing["pdf_text_usable"] is False
        dispatch_saw_pdf = True
        return _passing_skill_result()

    with patch(
        "keeya_worker.runtime.ocr.preprocess_ocr_file",
        side_effect=fake_preprocess,
    ), patch("keeya_worker.runtime.ocr.dispatch_tool_call", side_effect=fake_dispatch):
        from keeya_worker.runtime.ocr import process_queued_ocr_job

        assert process_queued_ocr_job() is True

    assert dispatch_saw_pdf is True
    reset_engine_cache()


def test_worker_passes_pdf_text_layer_to_deterministic_dispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    电子 PDF 文本层通过 500 字符 gate 后，worker 只把文本作为同步
    dispatch 参数传给 parse skill，metadata 不保存原文，避免日志泄漏凭证内容。
    """
    database_url, store_root = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("KEEYA_SOURCE_FILE_STORE_DIR", str(store_root))
    reset_engine_cache()
    _insert_source_file(
        database_url=database_url,
        store_root=store_root,
        source_file_id="file_text_pdf",
        storage_key="uploads/file_text_pdf.pdf",
        content=b"%PDF-1.7\ntext",
        mime_type="application/pdf",
    )
    _submit_job(source_file_id="file_text_pdf")
    source_path = store_root / "uploads/file_text_pdf.pdf"
    extracted_text = "Invoice FAC-1\n" + ("line 123 EUR\n" * 60)
    dispatch_saw_text = False

    def fake_preprocess(*_args: object, **_kwargs: object) -> OcrPreprocessingResult:
        return OcrPreprocessingResult.ready(
            source_path=source_path,
            output_path=source_path,
            metadata={
                "original_format": "pdf",
                "output_format": "pdf",
                "pdf_text_usable": True,
            },
            text_content=extracted_text,
        )

    def fake_dispatch(
        _tool_name: str,
        context: object,
        arguments: Mapping[str, object],
    ) -> SkillResult:
        nonlocal dispatch_saw_text
        assert arguments["ocr_text"] == extracted_text
        metadata = context.metadata
        assert isinstance(metadata, Mapping)
        preprocessing = metadata["ocr_preprocessing"]
        assert isinstance(preprocessing, Mapping)
        assert "text_content" not in preprocessing
        dispatch_saw_text = True
        return _passing_skill_result()

    with patch(
        "keeya_worker.runtime.ocr.preprocess_ocr_file",
        side_effect=fake_preprocess,
    ), patch("keeya_worker.runtime.ocr.dispatch_tool_call", side_effect=fake_dispatch):
        from keeya_worker.runtime.ocr import process_queued_ocr_job

        assert process_queued_ocr_job() is True

    assert dispatch_saw_text is True
    reset_engine_cache()


def test_worker_passes_pdf_table_content_to_deterministic_dispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """电子 PDF 的表格只作为同步 skill 参数传递，不能写进持久 metadata。"""

    database_url, store_root = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("KEEYA_SOURCE_FILE_STORE_DIR", str(store_root))
    reset_engine_cache()
    _insert_source_file(
        database_url=database_url,
        store_root=store_root,
        source_file_id="file_table_pdf",
        storage_key="uploads/file_table_pdf.pdf",
        content=b"%PDF-1.7\ntable",
        mime_type="application/pdf",
    )
    _submit_job(source_file_id="file_table_pdf")
    source_path = store_root / "uploads/file_table_pdf.pdf"
    extracted_tables = [
        [
            ["Description product", "N.OF pieces/MT", "price list", "Total product\nEUR"],
            ["Samples", "2", "10,00", "20,00"],
        ]
    ]
    dispatch_saw_tables = False

    def fake_preprocess(*_args: object, **_kwargs: object) -> OcrPreprocessingResult:
        return OcrPreprocessingResult.ready(
            source_path=source_path,
            output_path=source_path,
            metadata={
                "original_format": "pdf",
                "output_format": "pdf",
                "pdf_text_usable": True,
            },
            text_content="Invoice FAC-1\n" + ("line 123 EUR\n" * 60),
            table_content=extracted_tables,
        )

    def fake_dispatch(
        _tool_name: str,
        context: object,
        arguments: Mapping[str, object],
    ) -> SkillResult:
        nonlocal dispatch_saw_tables
        assert arguments["ocr_tables"] == extracted_tables
        metadata = context.metadata
        assert isinstance(metadata, Mapping)
        preprocessing = metadata["ocr_preprocessing"]
        assert isinstance(preprocessing, Mapping)
        assert "table_content" not in preprocessing
        assert "ocr_tables" not in preprocessing
        dispatch_saw_tables = True
        return _passing_skill_result()

    with patch(
        "keeya_worker.runtime.ocr.preprocess_ocr_file",
        side_effect=fake_preprocess,
    ), patch("keeya_worker.runtime.ocr.dispatch_tool_call", side_effect=fake_dispatch):
        from keeya_worker.runtime.ocr import process_queued_ocr_job

        assert process_queued_ocr_job() is True

    assert dispatch_saw_tables is True
    reset_engine_cache()


def test_worker_passes_excel_source_path_to_deterministic_invoice_parser(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Excel 凭证在真实 worker 路径下必须绕过视觉 OCR，直接进入结构化 parser。"""

    database_url, store_root = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("KEEYA_SOURCE_FILE_STORE_DIR", str(store_root))
    reset_engine_cache()
    workbook_bytes = build_xlsx_workbook(
        [
            (
                "Invoice",
                [
                    ["Document", "Invoice"],
                    ["Vendor", "Acme SAS"],
                    ["Invoice number", "INV-WORKER-XLSX"],
                    ["Invoice date", "2026-04-25"],
                    ["Amount HT", "100.00"],
                    ["VAT amount", "20.00"],
                    ["Total TTC", "120.00"],
                    ["Currency", "EUR"],
                ],
            )
        ]
    )
    _insert_source_file(
        database_url=database_url,
        store_root=store_root,
        source_file_id="file_invoice_xlsx",
        storage_key="uploads/file_invoice_xlsx.xlsx",
        content=workbook_bytes,
        mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    _submit_job(source_file_id="file_invoice_xlsx")
    source_path = store_root / "uploads/file_invoice_xlsx.xlsx"
    dispatch_saw_excel = False

    def fail_if_provider_called(**_kwargs: object) -> object:
        raise AssertionError("worker Excel path must not call visual OCR provider")

    def observing_dispatch(
        tool_name: str,
        context: object,
        arguments: Mapping[str, object],
    ) -> SkillResult:
        nonlocal dispatch_saw_excel
        assert arguments["preprocessed_file_path"] == str(source_path)
        metadata = context.metadata
        assert isinstance(metadata, Mapping)
        preprocessing = metadata["ocr_preprocessing"]
        assert isinstance(preprocessing, Mapping)
        assert preprocessing["original_format"] == "xlsx"
        assert preprocessing["output_format"] == "xlsx"
        assert (
            preprocessing["source_mime_type"]
            == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        result = real_dispatch_tool_call(tool_name, context, arguments)
        trace = result.payload["ocr_provider_trace"]
        assert isinstance(trace, Mapping)
        assert trace["trace_type"] == "deterministic_xlsx_parse"
        assert trace["provider_call_status"] == "skipped"
        assert result.payload["confirmed_values"] == {}
        dispatch_saw_excel = True
        return result

    monkeypatch.setattr(
        ingestion_service,
        "invoice_ocr_provider",
        SimpleNamespace(extract_invoice_fields=fail_if_provider_called),
        raising=False,
    )
    with patch("keeya_worker.runtime.ocr.dispatch_tool_call", side_effect=observing_dispatch):
        from keeya_worker.runtime.ocr import process_queued_ocr_job

        assert process_queued_ocr_job() is True

    assert dispatch_saw_excel is True
    job_row = _job_row(database_url)
    assert job_row["task_state"] == "succeeded"
    # 中文注释：worker 的最终状态可能被 Verifier unavailable 保守降级为 WARN；
    # 本测试只证明 queued OCR 的真实文件路径已经进入 Excel deterministic parser，
    # checker 可信度与 Verifier 冲突解析由既有 worker 测试覆盖。
    assert job_row["verification_status"] in {"PASS", "WARN"}
    reset_engine_cache()


def test_worker_persists_invoice_xlsx_parser_failure_as_primary_reason(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Excel parser 的专属失败码必须进入 worker 持久化主 reason_code。"""

    database_url, store_root = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("KEEYA_SOURCE_FILE_STORE_DIR", str(store_root))
    reset_engine_cache()
    workbook_bytes = build_xlsx_workbook(
        [
            (
                "Inventory",
                [
                    ["SKU", "Quantity"],
                    ["A-1", 2],
                ],
            )
        ]
    )
    _insert_source_file(
        database_url=database_url,
        store_root=store_root,
        source_file_id="file_invoice_xlsx_no_fields",
        storage_key="uploads/file_invoice_xlsx_no_fields.xlsx",
        content=workbook_bytes,
        mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    _submit_job(source_file_id="file_invoice_xlsx_no_fields")

    def fail_if_provider_called(**_kwargs: object) -> object:
        raise AssertionError("failed Excel parser path must not call visual OCR provider")

    monkeypatch.setattr(
        ingestion_service,
        "invoice_ocr_provider",
        SimpleNamespace(extract_invoice_fields=fail_if_provider_called),
        raising=False,
    )

    from keeya_worker.runtime.ocr import process_queued_ocr_job

    assert process_queued_ocr_job() is True

    check_rows = _check_rows(database_url)
    assert check_rows[0]["status"] == "FAIL"
    assert check_rows[0]["reason_code"] == "INVOICE_XLSX_NO_INVOICE_FIELDS"
    details = check_rows[0]["details_json"]
    assert isinstance(details, Mapping)
    assert details["reason_codes"][0] == "INVOICE_XLSX_NO_INVOICE_FIELDS"
    assert details["failure_type"] == "file_quality"
    assert details["required_action_type"] == "upload_missing_file"
    job_row = _job_row(database_url)
    assert job_row["task_state"] == "failed"
    assert job_row["verification_status"] == "FAIL"
    reset_engine_cache()


def test_worker_heic_missing_dependency_is_terminal_and_does_not_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_heic_missing_dependency_is_terminal_and_does_not_fallback
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url, store_root = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("KEEYA_SOURCE_FILE_STORE_DIR", str(store_root))
    reset_engine_cache()
    _insert_source_file(
        database_url=database_url,
        store_root=store_root,
        source_file_id="file_heic_missing_dependency",
        storage_key="uploads/file_heic_missing_dependency.heic",
        content=b"\x00\x00\x00\x18ftypheicdemo",
        mime_type="image/heic",
    )
    _submit_job(source_file_id="file_heic_missing_dependency")

    with patch(
        "keeya_worker.runtime.ocr.dispatch_tool_call",
    ) as dispatch_mock:
        from keeya_worker.runtime.ocr import process_queued_ocr_job

        assert process_queued_ocr_job() is True

    dispatch_mock.assert_not_called()
    assert _check_rows(database_url)[0]["reason_code"] == HEIC_CONVERSION_FAILED
    reset_engine_cache()


def test_worker_falls_back_to_original_dispatch_when_source_file_is_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_falls_back_to_original_dispatch_when_source_file_is_missing
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url, store_root = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("KEEYA_SOURCE_FILE_STORE_DIR", str(store_root))
    reset_engine_cache()
    _insert_source_file(
        database_url=database_url,
        store_root=store_root,
        source_file_id="file_missing_storage",
        storage_key="uploads/file_missing_storage.png",
        content=b"image-bytes",
        mime_type="image/png",
        write_storage=False,
    )
    _submit_job(source_file_id="file_missing_storage")

    def fake_dispatch(
        _tool_name: str,
        _context: object,
        arguments: Mapping[str, object],
    ) -> SkillResult:
        assert arguments == {"source_file_id": "file_missing_storage"}
        return _passing_skill_result()

    with patch("keeya_worker.runtime.ocr.dispatch_tool_call", side_effect=fake_dispatch):
        from keeya_worker.runtime.ocr import process_queued_ocr_job

        assert process_queued_ocr_job() is True

    reset_engine_cache()
