import hashlib
import math
from dataclasses import dataclass
from io import BytesIO
from typing import BinaryIO

import pdfplumber
import pypdfium2 as pdfium

from app.modules.ingestion.normalized import (
    BlockType,
    NormalizedBlock,
    NormalizedDocument,
    NormalizedImage,
    OcrStatus,
    PageAnalysis,
    SourceLocation,
)
from app.modules.ingestion.parsers import (
    DocumentParseError,
    ParsedAsset,
    ParseResult,
    ParseSource,
)
from app.modules.ingestion.routing import ParserTool


@dataclass(frozen=True)
class _TextLine:
    text: str
    bbox: tuple[float, float, float, float]


@dataclass(frozen=True)
class _ImagePlacement:
    bbox: tuple[float, float, float, float]
    name: str | None


@dataclass(frozen=True)
class _PageLayout:
    page_number: int
    width: float
    height: float
    lines: tuple[_TextLine, ...]
    images: tuple[_ImagePlacement, ...]
    text_char_count: int
    max_image_coverage: float
    ocr_required: bool


class PdfParser:
    tool = ParserTool.PDF

    max_pages = 2_000
    render_scale = 2.0
    max_render_pixels = 40_000_000
    min_digital_text_chars = 20
    scan_image_coverage = 0.5

    def parse(self, stream: BinaryIO, *, source: ParseSource) -> ParseResult:
        try:
            layouts = self._extract_layout(stream)
            rendered_images, assets, render_warnings = self._render_images(
                stream,
                layouts,
            )
        except DocumentParseError:
            raise
        except Exception as exc:
            raise DocumentParseError("PDF could not be parsed safely") from exc

        blocks: list[NormalizedBlock] = []
        pages: list[PageAnalysis] = []
        warnings = list(render_warnings)
        for layout in layouts:
            pages.append(
                PageAnalysis(
                    page_number=layout.page_number,
                    width_points=layout.width,
                    height_points=layout.height,
                    text_char_count=layout.text_char_count,
                    image_count=len(layout.images),
                    max_image_coverage=layout.max_image_coverage,
                    ocr_required=layout.ocr_required,
                    ocr_reason=(
                        "IMAGE_DOMINANT_WITHOUT_TEXT"
                        if layout.ocr_required
                        else None
                    ),
                )
            )
            if layout.ocr_required:
                warnings.append(f"PDF page {layout.page_number} requires OCR")

            ordered_items: list[tuple[float, float, str, object]] = []
            ordered_items.extend(
                (line.bbox[1], line.bbox[0], "text", line) for line in layout.lines
            )
            ordered_items.extend(
                (image.bbox[1], image.bbox[0], "image", image)
                for image in layout.images
                if (layout.page_number, image.bbox) in rendered_images
            )
            ordered_items.sort(key=lambda item: (item[0], item[1], item[2]))

            for _, _, item_type, item in ordered_items:
                if item_type == "text":
                    line = item
                    assert isinstance(line, _TextLine)
                    blocks.append(
                        NormalizedBlock(
                            block_id=f"b{len(blocks) + 1:06d}",
                            block_type=BlockType.PARAGRAPH,
                            text=line.text,
                            source=SourceLocation(
                                page_number=layout.page_number,
                                bbox=line.bbox,
                            ),
                        )
                    )
                    continue

                placement = item
                assert isinstance(placement, _ImagePlacement)
                asset = rendered_images[(layout.page_number, placement.bbox)]
                needs_ocr = layout.ocr_required or (
                    asset.width_pixels >= 80 and asset.height_pixels >= 80
                )
                blocks.append(
                    NormalizedBlock(
                        block_id=f"b{len(blocks) + 1:06d}",
                        block_type=BlockType.IMAGE,
                        text=placement.name or "",
                        source=SourceLocation(
                            page_number=layout.page_number,
                            bbox=placement.bbox,
                        ),
                        image=NormalizedImage(
                            asset_id=asset.asset_id,
                            sha256=asset.sha256,
                            content_type=asset.content_type,
                            width_pixels=asset.width_pixels,
                            height_pixels=asset.height_pixels,
                            alt_text=placement.name,
                            ocr_required=needs_ocr,
                            ocr_status=(
                                OcrStatus.PENDING
                                if needs_ocr
                                else OcrStatus.NOT_REQUIRED
                            ),
                        ),
                    )
                )

        return ParseResult(
            document=NormalizedDocument(
                document_id=source.document_id,
                document_version_id=source.document_version_id,
                original_filename=source.original_filename,
                source_content_type=source.content_type,
                source_sha256=source.sha256,
                parser_tool=self.tool.value,
                blocks=tuple(blocks),
                pages=tuple(pages),
                warnings=tuple(warnings),
            ),
            assets=tuple(assets.values()),
        )

    def _extract_layout(self, stream: BinaryIO) -> tuple[_PageLayout, ...]:
        stream.seek(0)
        try:
            document = pdfplumber.open(stream)
        except Exception as exc:
            raise DocumentParseError("PDF is invalid or encrypted") from exc

        layouts: list[_PageLayout] = []
        with document:
            if len(document.pages) > self.max_pages:
                raise DocumentParseError("PDF contains too many pages")
            for page in document.pages:
                lines = tuple(
                    _TextLine(
                        text=line["text"],
                        bbox=_bbox(
                            line["x0"],
                            line["top"],
                            line["x1"],
                            line["bottom"],
                        ),
                    )
                    for line in page.extract_text_lines(
                        strip=True,
                        return_chars=False,
                    )
                    if line.get("text", "").strip()
                )
                images = tuple(
                    _ImagePlacement(
                        bbox=_bbox(
                            image["x0"],
                            image["top"],
                            image["x1"],
                            image["bottom"],
                        ),
                        name=image.get("name"),
                    )
                    for image in page.images
                    if image.get("x1", 0) > image.get("x0", 0)
                    and image.get("bottom", 0) > image.get("top", 0)
                )
                text_char_count = sum(
                    1 for line in lines for character in line.text if not character.isspace()
                )
                page_area = max(float(page.width) * float(page.height), 1.0)
                max_coverage = min(
                    max(
                        (
                            (image.bbox[2] - image.bbox[0])
                            * (image.bbox[3] - image.bbox[1])
                            / page_area
                            for image in images
                        ),
                        default=0.0,
                    ),
                    1.0,
                )
                requires_ocr = (
                    text_char_count < self.min_digital_text_chars
                    and max_coverage >= self.scan_image_coverage
                )
                layouts.append(
                    _PageLayout(
                        page_number=page.page_number,
                        width=float(page.width),
                        height=float(page.height),
                        lines=lines,
                        images=images,
                        text_char_count=text_char_count,
                        max_image_coverage=max_coverage,
                        ocr_required=requires_ocr,
                    )
                )
        return tuple(layouts)

    def _render_images(
        self,
        stream: BinaryIO,
        layouts: tuple[_PageLayout, ...],
    ) -> tuple[
        dict[tuple[int, tuple[float, float, float, float]], "_RenderedAsset"],
        dict[str, ParsedAsset],
        tuple[str, ...],
    ]:
        if not any(layout.images for layout in layouts):
            return {}, {}, ()
        stream.seek(0)
        try:
            document = pdfium.PdfDocument(stream, autoclose=False)
        except Exception as exc:
            raise DocumentParseError("PDF could not be opened for rendering") from exc

        placements: dict[
            tuple[int, tuple[float, float, float, float]], _RenderedAsset
        ] = {}
        assets: dict[str, ParsedAsset] = {}
        warnings: list[str] = []
        try:
            for layout in layouts:
                if not layout.images:
                    continue
                scale = min(
                    self.render_scale,
                    math.sqrt(
                        self.max_render_pixels / max(layout.width * layout.height, 1.0)
                    ),
                )
                scale = max(scale, 0.25)
                page = document[layout.page_number - 1]
                bitmap = page.render(scale=scale)
                try:
                    rendered_page = bitmap.to_pil().convert("RGB")
                finally:
                    bitmap.close()
                    page.close()
                for image in layout.images:
                    crop_box = (
                        max(round(image.bbox[0] * scale), 0),
                        max(round(image.bbox[1] * scale), 0),
                        min(round(image.bbox[2] * scale), rendered_page.width),
                        min(round(image.bbox[3] * scale), rendered_page.height),
                    )
                    if crop_box[2] <= crop_box[0] or crop_box[3] <= crop_box[1]:
                        warnings.append(
                            f"PDF page {layout.page_number} contained an empty image bbox"
                        )
                        continue
                    cropped = rendered_page.crop(crop_box)
                    buffer = BytesIO()
                    cropped.save(buffer, format="PNG", optimize=True)
                    content = buffer.getvalue()
                    digest = hashlib.sha256(content).hexdigest()
                    asset_id = f"img-{digest[:24]}"
                    assets.setdefault(
                        asset_id,
                        ParsedAsset(
                            asset_id=asset_id,
                            content=content,
                            content_type="image/png",
                            extension="png",
                            sha256=digest,
                        ),
                    )
                    placements[(layout.page_number, image.bbox)] = _RenderedAsset(
                        asset_id=asset_id,
                        sha256=digest,
                        content_type="image/png",
                        width_pixels=cropped.width,
                        height_pixels=cropped.height,
                    )
        finally:
            document.close()
        return placements, assets, tuple(warnings)


@dataclass(frozen=True)
class _RenderedAsset:
    asset_id: str
    sha256: str
    content_type: str
    width_pixels: int
    height_pixels: int


def _bbox(x0: float, top: float, x1: float, bottom: float) -> tuple[float, float, float, float]:
    return tuple(round(float(value), 3) for value in (x0, top, x1, bottom))
