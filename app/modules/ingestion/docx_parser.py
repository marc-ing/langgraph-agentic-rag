import hashlib
import mimetypes
import posixpath
import re
import struct
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import BinaryIO
from xml.etree import ElementTree

from app.modules.ingestion.normalized import (
    BlockType,
    NormalizedBlock,
    NormalizedDocument,
    NormalizedImage,
    OcrStatus,
    SourceLocation,
)
from app.modules.ingestion.parsers import (
    DocumentParseError,
    ParsedAsset,
    ParseResult,
    ParseSource,
)
from app.modules.ingestion.routing import ParserTool


_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
_CT = "http://schemas.openxmlformats.org/package/2006/content-types"


def _q(namespace: str, local_name: str) -> str:
    return f"{{{namespace}}}{local_name}"


@dataclass(frozen=True)
class _Relationship:
    target: str
    external: bool


class DocxParser:
    tool = ParserTool.DOCX

    max_zip_entries = 10_000
    max_uncompressed_bytes = 512 * 1024 * 1024

    def parse(self, stream: BinaryIO, *, source: ParseSource) -> ParseResult:
        stream.seek(0)
        try:
            package = zipfile.ZipFile(stream)
        except zipfile.BadZipFile as exc:
            raise DocumentParseError("DOCX is not a valid OOXML ZIP package") from exc

        with package:
            self._validate_package(package)
            document_root = self._xml(package, "word/document.xml")
            body = document_root.find(_q(_W, "body"))
            if body is None:
                raise DocumentParseError("DOCX document body is missing")
            relationships = self._relationships(package)
            content_types = self._content_types(package)
            style_levels, style_names = self._styles(package)
            builder = _DocxBuilder(
                package=package,
                relationships=relationships,
                content_types=content_types,
                style_levels=style_levels,
                style_names=style_names,
            )
            builder.parse_body(body)

        return ParseResult(
            document=NormalizedDocument(
                document_id=source.document_id,
                document_version_id=source.document_version_id,
                original_filename=source.original_filename,
                source_content_type=source.content_type,
                source_sha256=source.sha256,
                parser_tool=self.tool.value,
                blocks=tuple(builder.blocks),
                warnings=tuple(builder.warnings),
            ),
            assets=tuple(builder.assets.values()),
        )

    def _validate_package(self, package: zipfile.ZipFile) -> None:
        entries = package.infolist()
        if len(entries) > self.max_zip_entries:
            raise DocumentParseError("DOCX contains too many ZIP entries")
        total_size = 0
        for entry in entries:
            path = PurePosixPath(entry.filename)
            if path.is_absolute() or ".." in path.parts:
                raise DocumentParseError("DOCX contains an unsafe ZIP path")
            if entry.flag_bits & 0x1:
                raise DocumentParseError("Encrypted DOCX packages are not supported")
            total_size += entry.file_size
            if total_size > self.max_uncompressed_bytes:
                raise DocumentParseError("DOCX uncompressed content is too large")
        if "word/document.xml" not in package.namelist():
            raise DocumentParseError("DOCX word/document.xml is missing")

    @staticmethod
    def _xml(package: zipfile.ZipFile, name: str) -> ElementTree.Element:
        try:
            return ElementTree.fromstring(package.read(name))
        except (KeyError, ElementTree.ParseError) as exc:
            raise DocumentParseError(f"DOCX XML part {name!r} is invalid") from exc

    def _relationships(
        self,
        package: zipfile.ZipFile,
    ) -> dict[str, _Relationship]:
        name = "word/_rels/document.xml.rels"
        if name not in package.namelist():
            return {}
        root = self._xml(package, name)
        return {
            element.attrib["Id"]: _Relationship(
                target=element.attrib.get("Target", ""),
                external=element.attrib.get("TargetMode") == "External",
            )
            for element in root.findall(_q(_REL, "Relationship"))
            if element.attrib.get("Id")
        }

    def _content_types(self, package: zipfile.ZipFile) -> dict[str, str]:
        if "[Content_Types].xml" not in package.namelist():
            return {}
        root = self._xml(package, "[Content_Types].xml")
        return {
            element.attrib.get("Extension", "").lower(): element.attrib.get(
                "ContentType",
                "application/octet-stream",
            )
            for element in root.findall(_q(_CT, "Default"))
            if element.attrib.get("Extension")
        }

    def _styles(
        self,
        package: zipfile.ZipFile,
    ) -> tuple[dict[str, int], dict[str, str]]:
        if "word/styles.xml" not in package.namelist():
            return {}, {}
        root = self._xml(package, "word/styles.xml")
        levels: dict[str, int] = {}
        names: dict[str, str] = {}
        for style in root.findall(_q(_W, "style")):
            style_id = style.attrib.get(_q(_W, "styleId"))
            if not style_id:
                continue
            name = style.find(_q(_W, "name"))
            if name is not None:
                names[style_id] = name.attrib.get(_q(_W, "val"), "")
            outline = style.find(f".//{_q(_W, 'outlineLvl')}")
            if outline is not None:
                raw_level = outline.attrib.get(_q(_W, "val"))
                if raw_level is not None and raw_level.isdigit():
                    levels[style_id] = min(int(raw_level) + 1, 9)
        return levels, names


class _DocxBuilder:
    _heading_name = re.compile(r"(?:heading|标题)\s*([1-9])", re.IGNORECASE)

    def __init__(
        self,
        *,
        package: zipfile.ZipFile,
        relationships: dict[str, _Relationship],
        content_types: dict[str, str],
        style_levels: dict[str, int],
        style_names: dict[str, str],
    ) -> None:
        self.package = package
        self.relationships = relationships
        self.content_types = content_types
        self.style_levels = style_levels
        self.style_names = style_names
        self.blocks: list[NormalizedBlock] = []
        self.assets: dict[str, ParsedAsset] = {}
        self.warnings: list[str] = []
        self.headings: list[str] = []
        self.paragraph_index = 0
        self.table_index = 0

    def parse_body(self, body: ElementTree.Element) -> None:
        for element in body:
            if element.tag == _q(_W, "p"):
                self._paragraph(element, paragraph_index=self.paragraph_index)
                self.paragraph_index += 1
            elif element.tag == _q(_W, "tbl"):
                self._table(element, table_index=self.table_index)
                self.table_index += 1

    def _paragraph(
        self,
        paragraph: ElementTree.Element,
        *,
        paragraph_index: int,
        table_index: int | None = None,
        table_cell: str | None = None,
        emit_text: bool = True,
    ) -> None:
        style_id = self._paragraph_style(paragraph)
        heading_level = self._heading_level(paragraph, style_id)
        is_list = self._is_list(paragraph, style_id)
        runs = list(paragraph.iter(_q(_W, "r")))

        if heading_level is not None:
            title = "".join(self._run_text(run) for run in runs).strip()
            if title:
                self.headings[heading_level - 1 :] = [title]
                if emit_text:
                    self._append(
                        BlockType.HEADING,
                        title,
                        SourceLocation(
                            paragraph_index=paragraph_index,
                            table_index=table_index,
                            table_cell=table_cell,
                        ),
                    )

        text_parts: list[str] = []
        text_start_run: int | None = None

        def flush_text(last_run: int) -> None:
            nonlocal text_start_run
            text = "".join(text_parts).strip()
            if text and emit_text and heading_level is None:
                self._append(
                    BlockType.LIST_ITEM if is_list else BlockType.PARAGRAPH,
                    text,
                    SourceLocation(
                        paragraph_index=paragraph_index,
                        run_index=text_start_run,
                        table_index=table_index,
                        table_cell=table_cell,
                    ),
                )
            text_parts.clear()
            text_start_run = None

        for run_index, run in enumerate(runs):
            for text, drawing in self._run_segments(run):
                if text:
                    if text_start_run is None:
                        text_start_run = run_index
                    text_parts.append(text)
                if drawing is not None:
                    flush_text(run_index)
                    self._drawing(
                        drawing,
                        SourceLocation(
                            paragraph_index=paragraph_index,
                            run_index=run_index,
                            table_index=table_index,
                            table_cell=table_cell,
                        ),
                    )
        flush_text(max(len(runs) - 1, 0))

    def _table(self, table: ElementTree.Element, *, table_index: int) -> None:
        rows: list[str] = []
        cells: list[tuple[str, ElementTree.Element]] = []
        for row_index, row in enumerate(table.findall(_q(_W, "tr"))):
            values: list[str] = []
            for column_index, cell in enumerate(row.findall(_q(_W, "tc"))):
                value = "".join(
                    text.text or "" for text in cell.iter(_q(_W, "t"))
                ).strip()
                values.append(value)
                cells.append((f"{row_index},{column_index}", cell))
            rows.append("\t".join(values))
        if any(row.strip() for row in rows):
            self._append(
                BlockType.TABLE,
                "\n".join(rows),
                SourceLocation(table_index=table_index),
            )

        for cell_reference, cell in cells:
            for paragraph in cell.iter(_q(_W, "p")):
                self._paragraph(
                    paragraph,
                    paragraph_index=self.paragraph_index,
                    table_index=table_index,
                    table_cell=cell_reference,
                    emit_text=False,
                )
                self.paragraph_index += 1

    @staticmethod
    def _run_text(run: ElementTree.Element) -> str:
        parts: list[str] = []
        for element in run.iter():
            if element.tag == _q(_W, "t"):
                parts.append(element.text or "")
            elif element.tag == _q(_W, "tab"):
                parts.append("\t")
            elif element.tag in {_q(_W, "br"), _q(_W, "cr")}:
                parts.append("\n")
        return "".join(parts)

    @staticmethod
    def _run_segments(
        run: ElementTree.Element,
    ) -> Iterator[tuple[str, ElementTree.Element | None]]:
        for element in run:
            if element.tag == _q(_W, "t"):
                yield element.text or "", None
            elif element.tag == _q(_W, "tab"):
                yield "\t", None
            elif element.tag in {_q(_W, "br"), _q(_W, "cr")}:
                yield "\n", None
            elif element.tag == _q(_W, "drawing"):
                yield "", element

    def _paragraph_style(self, paragraph: ElementTree.Element) -> str | None:
        style = paragraph.find(f"./{_q(_W, 'pPr')}/{_q(_W, 'pStyle')}")
        return None if style is None else style.attrib.get(_q(_W, "val"))

    def _heading_level(
        self,
        paragraph: ElementTree.Element,
        style_id: str | None,
    ) -> int | None:
        outline = paragraph.find(
            f"./{_q(_W, 'pPr')}/{_q(_W, 'outlineLvl')}"
        )
        if outline is not None:
            raw = outline.attrib.get(_q(_W, "val"))
            if raw is not None and raw.isdigit():
                return min(int(raw) + 1, 9)
        if style_id in self.style_levels:
            return self.style_levels[style_id]
        label = f"{style_id or ''} {self.style_names.get(style_id or '', '')}"
        match = self._heading_name.search(label)
        return int(match.group(1)) if match else None

    def _is_list(self, paragraph: ElementTree.Element, style_id: str | None) -> bool:
        if paragraph.find(f"./{_q(_W, 'pPr')}/{_q(_W, 'numPr')}") is not None:
            return True
        label = f"{style_id or ''} {self.style_names.get(style_id or '', '')}".lower()
        return "list" in label or "列表" in label

    def _drawing(
        self,
        drawing: ElementTree.Element,
        source: SourceLocation,
    ) -> None:
        doc_properties = next(drawing.iter(_q(_WP, "docPr")), None)
        alt_text = None
        if doc_properties is not None:
            alt_text = (
                doc_properties.attrib.get("descr")
                or doc_properties.attrib.get("title")
                or doc_properties.attrib.get("name")
            )

        for blip in drawing.iter(_q(_A, "blip")):
            relationship_id = blip.attrib.get(_q(_R, "embed"))
            external_id = blip.attrib.get(_q(_R, "link"))
            if external_id:
                relationship = self.relationships.get(external_id)
                reference = relationship.target if relationship else external_id
                self._append(
                    BlockType.IMAGE_REFERENCE,
                    alt_text or "",
                    source,
                    reference=reference,
                )
                self.warnings.append("External DOCX image was not downloaded")
                continue
            if not relationship_id:
                self.warnings.append("DOCX image relationship is missing")
                continue
            relationship = self.relationships.get(relationship_id)
            if relationship is None or relationship.external:
                self.warnings.append("DOCX embedded image relationship is invalid")
                continue
            part_name = posixpath.normpath(
                posixpath.join("word", relationship.target)
            )
            if part_name.startswith("../") or part_name not in self.package.namelist():
                self.warnings.append("DOCX embedded image part is missing")
                continue
            content = self.package.read(part_name)
            extension = PurePosixPath(part_name).suffix.lower().lstrip(".") or "bin"
            content_type = self.content_types.get(extension) or mimetypes.guess_type(
                part_name
            )[0]
            if not content_type or not content_type.startswith("image/"):
                self.warnings.append("DOCX relationship did not resolve to an image")
                continue
            digest = hashlib.sha256(content).hexdigest()
            asset_id = f"img-{digest[:24]}"
            width, height = _image_dimensions(content, extension)
            self.assets.setdefault(
                asset_id,
                ParsedAsset(
                    asset_id=asset_id,
                    content=content,
                    content_type=content_type,
                    extension=_safe_extension(extension),
                    sha256=digest,
                ),
            )
            self._append(
                BlockType.IMAGE,
                alt_text or "",
                source,
                image=NormalizedImage(
                    asset_id=asset_id,
                    sha256=digest,
                    content_type=content_type,
                    width_pixels=width,
                    height_pixels=height,
                    alt_text=alt_text,
                    ocr_required=_ocr_candidate(width, height),
                    ocr_status=(
                        OcrStatus.PENDING
                        if _ocr_candidate(width, height)
                        else OcrStatus.NOT_REQUIRED
                    ),
                ),
            )

    def _append(
        self,
        block_type: BlockType,
        text: str,
        source: SourceLocation,
        *,
        reference: str | None = None,
        image: NormalizedImage | None = None,
    ) -> None:
        self.blocks.append(
            NormalizedBlock(
                block_id=f"b{len(self.blocks) + 1:06d}",
                block_type=block_type,
                text=text,
                heading_path=tuple(self.headings),
                source=source,
                reference=reference,
                image=image,
            )
        )


def _safe_extension(extension: str) -> str:
    normalized = extension.lower()
    if normalized == "jpeg":
        return "jpg"
    if normalized in {
        "png",
        "jpg",
        "gif",
        "bmp",
        "tif",
        "tiff",
        "webp",
        "svg",
        "emf",
        "wmf",
    }:
        return normalized
    return "bin"


def _image_dimensions(content: bytes, extension: str) -> tuple[int | None, int | None]:
    if extension == "png" and len(content) >= 24 and content[:8] == b"\x89PNG\r\n\x1a\n":
        return struct.unpack(">II", content[16:24])
    if extension == "gif" and len(content) >= 10 and content[:3] == b"GIF":
        return struct.unpack("<HH", content[6:10])
    if extension in {"jpg", "jpeg"} and content[:2] == b"\xff\xd8":
        index = 2
        start_of_frame = {
            0xC0,
            0xC1,
            0xC2,
            0xC3,
            0xC5,
            0xC6,
            0xC7,
            0xC9,
            0xCA,
            0xCB,
            0xCD,
            0xCE,
            0xCF,
        }
        while index + 9 < len(content):
            if content[index] != 0xFF:
                index += 1
                continue
            marker = content[index + 1]
            index += 2
            if marker in {0xD8, 0xD9}:
                continue
            if index + 2 > len(content):
                break
            segment_length = int.from_bytes(content[index : index + 2], "big")
            if segment_length < 2 or index + segment_length > len(content):
                break
            if marker in start_of_frame and segment_length >= 7:
                height = int.from_bytes(content[index + 3 : index + 5], "big")
                width = int.from_bytes(content[index + 5 : index + 7], "big")
                return width, height
            index += segment_length
    return None, None


def _ocr_candidate(width: int | None, height: int | None) -> bool:
    if width is None or height is None:
        return True
    return width >= 80 and height >= 80
