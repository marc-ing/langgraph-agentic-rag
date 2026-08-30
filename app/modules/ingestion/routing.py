from enum import StrEnum


class ParserTool(StrEnum):
    PDF = "parse_pdf"
    DOCX = "parse_docx"
    DOC = "convert_doc"
    MARKDOWN = "parse_markdown"


class UnsupportedParserError(ValueError):
    """Raised when no allowlisted parser exists for a document extension."""


_PARSER_BY_EXTENSION = {
    "pdf": ParserTool.PDF,
    "docx": ParserTool.DOCX,
    "doc": ParserTool.DOC,
    "md": ParserTool.MARKDOWN,
    "markdown": ParserTool.MARKDOWN,
}

_EXTENSIONS_BY_PARSER = {
    parser: frozenset(
        extension
        for extension, registered_parser in _PARSER_BY_EXTENSION.items()
        if registered_parser is parser
    )
    for parser in ParserTool
}


def route_parser_tool(file_extension: str | None) -> ParserTool:
    normalized = (file_extension or "").strip().lower().lstrip(".")
    try:
        return _PARSER_BY_EXTENSION[normalized]
    except KeyError as exc:
        raise UnsupportedParserError(
            f"No parser is registered for extension {normalized or '<empty>'!r}"
        ) from exc


def extensions_for_parser_tools(tools: frozenset[ParserTool]) -> frozenset[str]:
    return frozenset(
        extension
        for tool in tools
        for extension in _EXTENSIONS_BY_PARSER.get(tool, ())
    )
