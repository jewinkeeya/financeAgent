from __future__ import annotations

import pytest

from keeya_skills.ingestion.bank_statement_format_sniffer import sniff


@pytest.mark.parametrize(
    "content",
    [
        b"<OFX><BANKMSGSRSV1></BANKMSGSRSV1></OFX>",
        b"  OFXHEADER:100\nDATA:OFXSGML\n",
        b"header before tag\n<OFX>\n",
    ],
)
def test_sniff_detects_ofx_from_structural_markers(content: bytes) -> None:
    # OFX 嗅探只依赖可验证文件头/标签，避免把普通文本模糊猜成流水。
    assert sniff(content) == "ofx"


@pytest.mark.parametrize(
    "content",
    [
        b"Date,Description,Amount\n2026-01-01,Cafe,-12.50\n",
        "Date;Libellé;Montant\n2026-01-01;Café;-12,50\n".encode(),
        b"Date\tDescription\tAmount\n2026-01-01\tCafe\t-12.50\n",
    ],
)
def test_sniff_detects_csv_when_header_has_three_delimited_fields(content: bytes) -> None:
    # CSV 分支要求至少两行和三列表头，防止单行备注或任意逗号文本误入解析器。
    assert sniff(content) == "csv"


@pytest.mark.parametrize(
    "content",
    [
        b"Date,Description,Amount",
        b"just one line with, comma, text",
        b"\x00\x01\x02\x03not a text statement",
        b"Date|Description|Amount\n2026-01-01|Cafe|-12.50\n",
    ],
)
def test_sniff_returns_unknown_for_unstable_or_unsupported_content(content: bytes) -> None:
    assert sniff(content) == "unknown"


def test_sniff_respects_max_probe_bytes() -> None:
    # 调用方只授权探测前缀；超出 probe 上限的标签不能影响路由结论。
    content = b"not enough\ntext\n" + (b" " * 64) + b"<OFX>"

    assert sniff(content, max_probe_bytes=16) == "unknown"
    assert sniff(content, max_probe_bytes=len(content)) == "ofx"
