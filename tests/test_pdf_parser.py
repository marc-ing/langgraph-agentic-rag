from io import BytesIO

import pytest

from app.modules.ingestion.normalized import BlockType, OcrStatus
from app.modules.ingestion.parsers import DocumentParseError, ParseSource
from app.modules.ingestion.pdf_parser import PdfParser
from tests.pdf_fixture import build_pdf


def source() -> ParseSource:
    return ParseSource(
        document_id="pdf-document-id",
        document_version_id="pdf-version-id",
        original_filename="权限说明.pdf",
        content_type="application/pdf",
        sha256="c" * 64,
    )


def test_digital_pdf_preserves_text_image_page_and_bbox():
    result = PdfParser().parse(
        BytesIO(build_pdf(with_text=True)),
        source=source(),
    )

    assert len(result.document.pages) == 1
    page = result.document.pages[0]
    assert page.page_number == 1
    assert page.text_char_count == 18
    assert page.image_count == 1
    assert page.ocr_required is False
    assert [block.block_type for block in result.document.blocks] == [
        BlockType.PARAGRAPH,
        BlockType.IMAGE,
    ]
    text, image = result.document.blocks
    assert text.text == "Permission aware PDF"
    assert text.source.page_number == 1
    assert text.source.bbox == (72.0, 57.726, 256.032, 75.726)
    assert image.source.bbox == (72.0, 152.0, 192.0, 232.0)
    assert image.image is not None
    assert image.image.storage_object_key is None
    assert image.image.width_pixels == 240
    assert image.image.height_pixels == 160
    assert image.image.ocr_required is True
    assert image.image.ocr_status is OcrStatus.PENDING
    assert len(result.assets) == 1
    assert result.assets[0].content_type == "image/png"


def test_image_only_pdf_page_is_marked_for_ocr():
    result = PdfParser().parse(
        BytesIO(build_pdf(with_text=False, full_page_image=True)),
        source=source(),
    )

    page = result.document.pages[0]
    assert page.text_char_count == 0
    assert page.max_image_coverage == 1.0
    assert page.ocr_required is True
    assert page.ocr_reason == "IMAGE_DOMINANT_WITHOUT_TEXT"
    assert result.document.blocks[0].block_type is BlockType.IMAGE
    assert result.document.blocks[0].image is not None
    assert result.document.blocks[0].image.ocr_required is True
    assert "requires OCR" in result.document.warnings[0]


def test_pdf_parser_rejects_invalid_input():
    with pytest.raises(DocumentParseError, match="invalid or encrypted"):
        PdfParser().parse(BytesIO(b"not-a-pdf"), source=source())
