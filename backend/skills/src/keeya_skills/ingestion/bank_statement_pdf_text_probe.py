from collections.abc import Sequence
from typing import Literal

PdfTextKind = Literal["electronic", "scanned"]


def probe_pdf_text(*, pdf_text_per_page: Sequence[str]) -> PdfTextKind:
    normalized_pages = [_normalize_text(page) for page in pdf_text_per_page]
    if not normalized_pages:
        return "scanned"

    if all(len(page) < 50 for page in normalized_pages):
        return "scanned"

    combined_text = "".join(normalized_pages)
    has_digits = any(character.isdigit() for character in combined_text)
    if len(combined_text) < 100 and not has_digits:
        return "scanned"

    return "electronic"


def _normalize_text(value: str) -> str:
    return " ".join(value.split())
