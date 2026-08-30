from io import BytesIO

import pytest

from app.modules.ingestion.doc_converter import (
    ConvertedDocument,
    DocParser,
    DocumentConversionError,
)
from app.modules.ingestion.parsers import ParseSource, ParserRegistry
from app.modules.ingestion.routing import ParserTool
from tests.doc_fixture import build_legacy_doc_stub
from tests.docx_fixture import build_docx_with_image
from tests.pdf_fixture import build_pdf


class FakeConverter:
    name = "fake-isolated-converter"

    def __init__(self, result=None, error: Exception | None = None) -> None:
        self.result = result
        self.error = error
        self.calls = 0

    def convert(self, content: bytes, *, source: ParseSource):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.result


def source(filename: str = "legacy.doc") -> ParseSource:
    return ParseSource(
        document_id="document-id",
        document_version_id="version-id",
        original_filename=filename,
        content_type="application/msword",
        sha256="a" * 64,
    )


def parser(converter: FakeConverter, **limits) -> DocParser:
    return DocParser(
        converter=converter,
        max_input_bytes=limits.get("max_input_bytes", 1024 * 1024),
        max_output_bytes=limits.get("max_output_bytes", 10 * 1024 * 1024),
    )


def test_doc_conversion_reuses_docx_parser_and_preserves_source_identity():
    converter = FakeConverter(
        ConvertedDocument(content=build_docx_with_image(), extension="DOCX")
    )

    result = parser(converter).parse(
        BytesIO(build_legacy_doc_stub()),
        source=source("历史权限设计.DOC"),
    )

    assert converter.calls == 1
    assert result.document.original_filename == "历史权限设计.DOC"
    assert result.document.source_content_type == "application/msword"
    assert result.document.source_sha256 == "a" * 64
    assert result.document.parser_tool == "convert_doc"
    assert result.document.warnings[0] == (
        "Converted legacy DOC to DOCX with fake-isolated-converter"
    )
    assert any(block.text == "权限架构" for block in result.document.blocks)
    assert len(result.assets) == 1


def test_doc_conversion_can_reuse_pdf_parser():
    converter = FakeConverter(
        ConvertedDocument(
            content=build_pdf(with_text=True, full_page_image=False),
            extension="pdf",
        )
    )

    result = parser(converter).parse(
        BytesIO(build_legacy_doc_stub()),
        source=source(),
    )

    assert result.document.parser_tool == "convert_doc"
    assert result.document.original_filename == "legacy.doc"
    assert result.document.pages[0].page_number == 1
    assert any("Permission aware PDF" in block.text for block in result.document.blocks)


def test_doc_parser_registers_only_under_fixed_convert_doc_tool():
    doc_parser = parser(
        FakeConverter(
            ConvertedDocument(content=build_docx_with_image(), extension="docx")
        )
    )
    registry = ParserRegistry([doc_parser])

    assert registry.tools == frozenset({ParserTool.DOC})
    assert registry.parser_for(ParserTool.DOC) is doc_parser


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"not a compound document", "complete OLE compound file"),
        (b"X" * 512, "compound-file signature"),
        (
            build_legacy_doc_stub()[:28]
            + b"\x00\x00"
            + build_legacy_doc_stub()[30:],
            "byte order",
        ),
    ],
)
def test_doc_conversion_rejects_spoofed_or_invalid_ole_before_converter(
    content,
    message,
):
    converter = FakeConverter(
        ConvertedDocument(content=build_docx_with_image(), extension="docx")
    )

    with pytest.raises(DocumentConversionError, match=message):
        parser(converter).parse(BytesIO(content), source=source())

    assert converter.calls == 0


def test_doc_conversion_rejects_wrong_source_extension():
    converter = FakeConverter(
        ConvertedDocument(content=build_docx_with_image(), extension="docx")
    )

    with pytest.raises(DocumentConversionError, match="only accepts .doc"):
        parser(converter).parse(
            BytesIO(build_legacy_doc_stub()),
            source=source("renamed.docx"),
        )

    assert converter.calls == 0


def test_doc_conversion_enforces_input_and_output_byte_limits():
    valid_docx = build_docx_with_image()
    input_converter = FakeConverter(
        ConvertedDocument(content=valid_docx, extension="docx")
    )
    with pytest.raises(DocumentConversionError, match="input size limit"):
        parser(input_converter, max_input_bytes=512).parse(
            BytesIO(build_legacy_doc_stub(payload=b"x")),
            source=source(),
        )
    assert input_converter.calls == 0

    output_converter = FakeConverter(
        ConvertedDocument(content=valid_docx, extension="docx")
    )
    with pytest.raises(DocumentConversionError, match="output size limit"):
        parser(output_converter, max_output_bytes=10).parse(
            BytesIO(build_legacy_doc_stub()),
            source=source(),
        )
    assert output_converter.calls == 1


def test_doc_conversion_rejects_non_allowlisted_or_corrupt_output():
    invalid_format = FakeConverter(error=DocumentConversionError("bad format"))
    with pytest.raises(DocumentConversionError, match="bad format"):
        parser(invalid_format).parse(
            BytesIO(build_legacy_doc_stub()),
            source=source(),
        )

    invalid_docx = FakeConverter(
        ConvertedDocument(content=b"not a zip", extension="docx")
    )
    with pytest.raises(DocumentConversionError, match="invalid DOCX"):
        parser(invalid_docx).parse(
            BytesIO(build_legacy_doc_stub()),
            source=source(),
        )

    invalid_pdf = FakeConverter(
        ConvertedDocument(content=b"not a pdf", extension="pdf")
    )
    with pytest.raises(DocumentConversionError, match="invalid PDF"):
        parser(invalid_pdf).parse(
            BytesIO(build_legacy_doc_stub()),
            source=source(),
        )


def test_doc_conversion_wraps_converter_timeout_without_publishing_content():
    converter = FakeConverter(error=TimeoutError("simulated timeout"))

    with pytest.raises(DocumentConversionError, match="converter failed") as exc:
        parser(converter).parse(
            BytesIO(build_legacy_doc_stub()),
            source=source(),
        )

    assert isinstance(exc.value.__cause__, TimeoutError)
