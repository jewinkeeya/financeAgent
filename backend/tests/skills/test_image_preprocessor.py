from __future__ import annotations

from pathlib import Path

import pytest

from keeya_skills.ingestion.image_preprocessor import (
    HEIC_CONVERSION_FAILED,
    IMAGE_QUALITY_TOO_LOW,
    SOURCE_FILE_SIZE_EXCEEDED,
    OcrPreprocessingResult,
    preprocess_ocr_file,
)


def _write_file(path: Path, content: bytes) -> Path:
    path.write_bytes(content)
    return path


def test_heic_missing_optional_dependency_returns_terminal_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_heic_missing_optional_dependency_returns_terminal_error
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    source = _write_file(tmp_path / "receipt.heic", b"\x00\x00\x00\x18ftypheicdemo")

    monkeypatch.setattr(
        "keeya_skills.ingestion.image_preprocessor._load_heif_module",
        lambda: None,
    )

    result = preprocess_ocr_file(source, source_channel="desktop", mime_type="image/heic")

    assert result.status == "terminal_error"
    assert result.error_code == HEIC_CONVERSION_FAILED
    assert result.should_dispatch is False
    assert result.to_metadata()["original_format"] == "heic"


def test_non_heic_missing_pillow_skips_preprocessing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_non_heic_missing_pillow_skips_preprocessing
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    source = _write_file(tmp_path / "receipt.png", b"not-a-real-png")

    monkeypatch.setattr(
        "keeya_skills.ingestion.image_preprocessor._load_pillow_modules",
        lambda: None,
    )

    result = preprocess_ocr_file(source, source_channel="desktop", mime_type="image/png")

    assert result.status == "skipped"
    assert result.should_dispatch is True
    assert result.output_path is None
    assert result.to_metadata()["error_code"] == "IMAGE_PREPROCESSOR_UNAVAILABLE"


def test_team_bot_file_size_limit_returns_terminal_error(tmp_path: Path) -> None:
    """
    测试说明：
    测试场景标识：
    test_team_bot_file_size_limit_returns_terminal_error
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    source = _write_file(tmp_path / "receipt.jpg", b"\xff\xd8\xff\xd9")

    result = preprocess_ocr_file(
        source,
        source_channel="team_bot",
        mime_type="image/jpeg",
        file_size_bytes=(10 * 1024 * 1024) + 1,
    )

    assert result.status == "terminal_error"
    assert result.error_code == SOURCE_FILE_SIZE_EXCEEDED
    assert result.should_dispatch is False


def test_pdf_any_page_under_threshold_is_scanned(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_pdf_any_page_under_threshold_is_scanned
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    source = _write_file(tmp_path / "invoice.pdf", b"%PDF-1.7\n")

    monkeypatch.setattr(
        "keeya_skills.ingestion.image_preprocessor._extract_pdf_content",
        lambda _path: (
            [
                "Facture " + ("A" * 80) + " 120 EUR",
                "short",
            ],
            [],
        ),
    )

    result = preprocess_ocr_file(source, source_channel="desktop", mime_type="application/pdf")

    assert result.status == "ready"
    assert result.error_code is None
    assert result.output_path == source
    assert result.should_dispatch is True
    assert result.to_metadata()["pdf_text_usable"] is False


def test_pdf_text_layer_must_have_minimum_combined_text_and_digits(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_pdf_text_layer_must_have_minimum_combined_text_and_digits
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    source = _write_file(tmp_path / "invoice.pdf", b"%PDF-1.7\n")

    monkeypatch.setattr(
        "keeya_skills.ingestion.image_preprocessor._extract_pdf_content",
        lambda _path: (["A" * 60, "B" * 60], []),
    )

    result = preprocess_ocr_file(source, source_channel="desktop", mime_type="application/pdf")

    assert result.status == "ready"
    assert result.error_code is None
    assert result.output_path == source
    assert result.should_dispatch is True
    assert result.to_metadata()["pdf_text_usable"] is False


def test_pdf_text_layer_with_all_pages_and_digits_can_dispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_pdf_text_layer_with_all_pages_and_digits_can_dispatch
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    source = _write_file(tmp_path / "invoice.pdf", b"%PDF-1.7\n")

    monkeypatch.setattr(
        "keeya_skills.ingestion.image_preprocessor._extract_pdf_content",
        lambda _path: (
            [
                "Facture fournisseur " + ("A" * 260) + " 120 EUR",
                "Ligne TVA " + ("B" * 260) + " 20 EUR",
            ],
            [],
        ),
    )

    result = preprocess_ocr_file(source, source_channel="desktop", mime_type="application/pdf")

    assert result.status == "ready"
    assert result.output_path == source
    assert result.should_dispatch is True
    assert result.to_metadata()["pdf_text_usable"] is True
    assert result.text_content is not None
    assert len(result.text_content) > 500
    assert "text_content" not in result.to_metadata()


def test_pdf_text_layer_preserves_line_boundaries_for_invoice_parser(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """电子 PDF 文本层要保留换行，避免把整页压成一行后丢失供应商/税号上下文。"""

    source = _write_file(tmp_path / "latvian-invoice.pdf", b"%PDF-1.7\n")

    monkeypatch.setattr(
        "keeya_skills.ingestion.image_preprocessor._extract_pdf_content",
        lambda _path: (
            [
                "\n".join(
                    [
                        "Rēķina Nr. 0036455395",
                        "Rēķina izrakstīšanas datums 30.04.2021.",
                        "Saņēmējs: Seller",
                        "PVN maksātāja reģ. nr. LV40003742426",
                        "KOPĀ APMAKSAI: 113.91 EUR",
                        "A" * 520,
                    ]
                )
            ],
            [],
        ),
    )

    result = preprocess_ocr_file(source, source_channel="desktop", mime_type="application/pdf")

    assert result.status == "ready"
    assert result.to_metadata()["pdf_text_usable"] is True
    assert result.text_content is not None
    assert "Rēķina Nr. 0036455395\nRēķina izrakstīšanas datums" in result.text_content


def test_heic_conversion_uses_jpeg_output_when_optional_dependencies_work(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_heic_conversion_uses_jpeg_output_when_optional_dependencies_work
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    source = _write_file(tmp_path / "receipt.heic", b"\x00\x00\x00\x18ftypheicdemo")

    class FakeHeif:
        def register_heif_opener(self) -> None:
            return None

    class FakeImage:
        mode = "RGBA"
        size = (640, 480)
        format = "HEIF"

        def convert(self, mode: str) -> FakeImage:
            assert mode == "RGB"
            self.mode = "RGB"
            return self

        def save(self, path: str | Path, *, format: str, quality: int) -> None:
            assert format == "JPEG"
            assert quality == 95
            Path(path).write_bytes(b"\xff\xd8fake-jpeg\xff\xd9")

        def close(self) -> None:
            return None

    class FakeImageModule:
        @staticmethod
        def open(_path: Path) -> FakeImage:
            return FakeImage()

    class FakeImageOpsModule:
        @staticmethod
        def exif_transpose(image: FakeImage) -> FakeImage:
            return image

    monkeypatch.setattr(
        "keeya_skills.ingestion.image_preprocessor._load_heif_module",
        lambda: FakeHeif(),
    )
    monkeypatch.setattr(
        "keeya_skills.ingestion.image_preprocessor._load_pillow_modules",
        lambda: (FakeImageModule, FakeImageOpsModule),
    )

    result = preprocess_ocr_file(source, source_channel="desktop", mime_type="image/heic")

    assert result.status == "ready"
    assert result.output_path is not None
    assert result.output_path.suffix == ".jpg"
    assert result.output_path.read_bytes().startswith(b"\xff\xd8")
    assert result.to_metadata()["converted"] is True
    assert result.to_metadata()["output_format"] == "jpeg"


@pytest.mark.parametrize("size", [(199, 300), (300, 199)])
def test_image_under_200_pixels_returns_quality_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    size: tuple[int, int],
) -> None:
    """
    测试说明：
    测试场景标识：
    test_image_under_200_pixels_returns_quality_error
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    source = _write_file(tmp_path / "receipt.jpg", b"\xff\xd8\xff\xd9")

    class FakeImage:
        mode = "RGB"
        format = "JPEG"

        def __init__(self) -> None:
            self.size = size

        def close(self) -> None:
            return None

    class FakeImageModule:
        @staticmethod
        def open(_path: Path) -> FakeImage:
            return FakeImage()

    class FakeImageOpsModule:
        @staticmethod
        def exif_transpose(image: FakeImage) -> FakeImage:
            return image

    monkeypatch.setattr(
        "keeya_skills.ingestion.image_preprocessor._load_pillow_modules",
        lambda: (FakeImageModule, FakeImageOpsModule),
    )

    result = preprocess_ocr_file(source, source_channel="desktop", mime_type="image/jpeg")

    assert result.status == "terminal_error"
    assert result.error_code == IMAGE_QUALITY_TOO_LOW
    assert result.should_dispatch is False


def test_real_pillow_normalizes_rgba_to_rgb_when_available(tmp_path: Path) -> None:
    """
    测试说明：
    测试场景标识：
    test_real_pillow_normalizes_rgba_to_rgb_when_available
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    image_module = pytest.importorskip("PIL.Image")

    source = tmp_path / "receipt.png"
    image_module.new("RGBA", (300, 240), (255, 0, 0, 128)).save(source)

    result = preprocess_ocr_file(source, source_channel="desktop", mime_type="image/png")

    assert result.status == "ready"
    assert result.output_path is not None
    with image_module.open(result.output_path) as output:
        assert output.mode == "RGB"


def test_result_metadata_is_stable_for_worker_dispatch(tmp_path: Path) -> None:
    """
    测试说明：
    测试场景标识：
    test_result_metadata_is_stable_for_worker_dispatch
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    output = tmp_path / "preprocessed.jpg"
    result = OcrPreprocessingResult.ready(
        source_path=tmp_path / "source.png",
        output_path=output,
        metadata={
            "original_format": "png",
            "output_format": "jpeg",
            "converted": False,
            "width": 320,
            "height": 240,
        },
    )

    assert result.to_metadata() == {
        "status": "ready",
        "source_path": str(tmp_path / "source.png"),
        "temporary_file_path": str(output),
        "error_code": None,
        "message": None,
        "original_format": "png",
        "output_format": "jpeg",
        "converted": False,
        "width": 320,
        "height": 240,
    }
