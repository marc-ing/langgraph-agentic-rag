import pytest

from app.modules.ingestion.routing import (
    ParserTool,
    UnsupportedParserError,
    route_parser_tool,
)


@pytest.mark.parametrize(
    ("extension", "expected"),
    [
        ("pdf", ParserTool.PDF),
        (".DOCX", ParserTool.DOCX),
        ("doc", ParserTool.DOC),
        ("md", ParserTool.MARKDOWN),
        ("markdown", ParserTool.MARKDOWN),
    ],
)
def test_parser_route_is_allowlisted_and_normalized(extension, expected):
    assert route_parser_tool(extension) is expected


@pytest.mark.parametrize("extension", [None, "", "txt", "pdf.exe"])
def test_parser_route_rejects_unknown_extensions(extension):
    with pytest.raises(UnsupportedParserError):
        route_parser_tool(extension)
