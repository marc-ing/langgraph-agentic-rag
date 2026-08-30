from io import BytesIO
from zipfile import ZipFile

import pytest

from app.modules.ingestion.docx_parser import DocxParser
from app.modules.ingestion.normalized import BlockType
from app.modules.ingestion.parsers import DocumentParseError, ParseSource
from tests.docx_fixture import ONE_PIXEL_PNG, build_docx_with_image


def source() -> ParseSource:
    return ParseSource(
        document_id="document-id",
        document_version_id="version-id",
        original_filename="权限设计.docx",
        content_type=(
            "application/vnd.openxmlformats-officedocument."
            "wordprocessingml.document"
        ),
        sha256="b" * 64,
    )


def test_docx_parser_preserves_text_table_and_image_anchor():
    result = DocxParser().parse(
        BytesIO(build_docx_with_image()),
        source=source(),
    )

    assert len(result.assets) == 1
    assert result.assets[0].content == ONE_PIXEL_PNG
    assert result.assets[0].content_type == "image/png"
    assert [block.block_type for block in result.document.blocks] == [
        BlockType.HEADING,
        BlockType.PARAGRAPH,
        BlockType.IMAGE,
        BlockType.PARAGRAPH,
        BlockType.TABLE,
    ]
    image = result.document.blocks[2]
    assert image.text == "权限架构图"
    assert image.heading_path == ("权限架构",)
    assert image.source.paragraph_index == 1
    assert image.source.run_index == 1
    assert image.image is not None
    assert image.image.storage_object_key is None
    assert image.image.width_pixels == 1
    assert image.image.height_pixels == 1
    assert image.image.sha256 == result.assets[0].sha256
    assert result.document.blocks[4].text == "角色\t权限\n研发\t读取"


def test_docx_parser_rejects_invalid_or_unsafe_packages():
    with pytest.raises(DocumentParseError, match="valid OOXML"):
        DocxParser().parse(BytesIO(b"not-a-zip"), source=source())

    package = BytesIO()
    with ZipFile(package, "w") as archive:
        archive.writestr("word/document.xml", "<document/>")
        archive.writestr("../outside.png", b"unsafe")

    with pytest.raises(DocumentParseError, match="unsafe ZIP path"):
        DocxParser().parse(BytesIO(package.getvalue()), source=source())
