import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import BinaryIO, Protocol

from app.modules.ingestion.normalized import (
    BlockType,
    NormalizedBlock,
    NormalizedDocument,
    SourceLocation,
)
from app.modules.ingestion.routing import ParserTool


class DocumentParseError(ValueError):
    """Raised when a source document cannot be normalized safely."""


@dataclass(frozen=True)
class ParseSource:
    document_id: str
    document_version_id: str
    original_filename: str
    content_type: str
    sha256: str


@dataclass(frozen=True)
class ParsedAsset:
    asset_id: str
    content: bytes
    content_type: str
    extension: str
    sha256: str


@dataclass(frozen=True)
class ParseResult:
    document: NormalizedDocument
    assets: tuple[ParsedAsset, ...] = ()


class DocumentParser(Protocol):
    tool: ParserTool

    def parse(self, stream: BinaryIO, *, source: ParseSource) -> ParseResult: ...


class ParserRegistry:
    def __init__(self, parsers: Iterable[DocumentParser]) -> None:
        self._parsers = {parser.tool: parser for parser in parsers}

    @property
    def tools(self) -> frozenset[ParserTool]:
        return frozenset(self._parsers)

    def parser_for(self, tool: ParserTool) -> DocumentParser:
        try:
            return self._parsers[tool]
        except KeyError as exc:
            raise DocumentParseError(f"Parser {tool.value!r} is not installed") from exc


class MarkdownParser:
    tool = ParserTool.MARKDOWN

    _heading = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
    _list_item = re.compile(r"^\s*(?:[-+*]|\d+[.)])\s+(.+)$")
    _image = re.compile(r"^!\[([^]]*)]\(([^)]+)\)\s*$")

    def parse(self, stream: BinaryIO, *, source: ParseSource) -> ParseResult:
        stream.seek(0)
        try:
            text = stream.read().decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise DocumentParseError("Markdown must be valid UTF-8") from exc

        lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        blocks: list[NormalizedBlock] = []
        headings: list[str] = []
        paragraph: list[str] = []
        paragraph_start: int | None = None
        in_fence = False
        fence_marker = ""
        code_lines: list[str] = []
        code_start = 0

        def append_block(
            block_type: BlockType,
            value: str,
            *,
            line_start: int,
            line_end: int,
            reference: str | None = None,
        ) -> None:
            normalized = value.strip()
            if not normalized and block_type is not BlockType.CODE:
                return
            blocks.append(
                NormalizedBlock(
                    block_id=f"b{len(blocks) + 1:06d}",
                    block_type=block_type,
                    text=normalized,
                    heading_path=tuple(headings),
                    source=SourceLocation(
                        line_start=line_start,
                        line_end=line_end,
                    ),
                    reference=reference,
                )
            )

        def flush_paragraph(line_end: int) -> None:
            nonlocal paragraph_start
            if paragraph and paragraph_start is not None:
                append_block(
                    BlockType.PARAGRAPH,
                    " ".join(part.strip() for part in paragraph),
                    line_start=paragraph_start,
                    line_end=line_end,
                )
            paragraph.clear()
            paragraph_start = None

        for line_number, line in enumerate(lines, start=1):
            stripped = line.strip()
            if in_fence:
                if stripped.startswith(fence_marker):
                    append_block(
                        BlockType.CODE,
                        "\n".join(code_lines),
                        line_start=code_start,
                        line_end=line_number,
                    )
                    code_lines.clear()
                    in_fence = False
                    fence_marker = ""
                else:
                    code_lines.append(line)
                continue

            if stripped.startswith("```") or stripped.startswith("~~~"):
                flush_paragraph(line_number - 1)
                in_fence = True
                fence_marker = stripped[:3]
                code_start = line_number
                continue

            heading_match = self._heading.match(stripped)
            if heading_match:
                flush_paragraph(line_number - 1)
                level = len(heading_match.group(1))
                title = heading_match.group(2).strip()
                headings[level - 1 :] = [title]
                append_block(
                    BlockType.HEADING,
                    title,
                    line_start=line_number,
                    line_end=line_number,
                )
                continue

            image_match = self._image.match(stripped)
            if image_match:
                flush_paragraph(line_number - 1)
                append_block(
                    BlockType.IMAGE_REFERENCE,
                    image_match.group(1),
                    line_start=line_number,
                    line_end=line_number,
                    reference=image_match.group(2),
                )
                continue

            list_match = self._list_item.match(line)
            if list_match:
                flush_paragraph(line_number - 1)
                append_block(
                    BlockType.LIST_ITEM,
                    list_match.group(1),
                    line_start=line_number,
                    line_end=line_number,
                )
                continue

            if stripped.startswith(">"):
                flush_paragraph(line_number - 1)
                append_block(
                    BlockType.QUOTE,
                    stripped[1:].strip(),
                    line_start=line_number,
                    line_end=line_number,
                )
                continue

            if not stripped:
                flush_paragraph(line_number - 1)
                continue

            if paragraph_start is None:
                paragraph_start = line_number
            paragraph.append(line)

        if in_fence:
            raise DocumentParseError("Markdown contains an unclosed code fence")
        flush_paragraph(len(lines))

        return ParseResult(
            document=NormalizedDocument(
                document_id=source.document_id,
                document_version_id=source.document_version_id,
                original_filename=source.original_filename,
                source_content_type=source.content_type,
                source_sha256=source.sha256,
                parser_tool=self.tool.value,
                blocks=tuple(blocks),
            )
        )
