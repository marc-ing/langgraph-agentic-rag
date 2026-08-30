from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class BlockType(StrEnum):
    HEADING = "heading"
    PARAGRAPH = "paragraph"
    LIST_ITEM = "list_item"
    CODE = "code"
    QUOTE = "quote"
    IMAGE_REFERENCE = "image_reference"
    IMAGE = "image"
    TABLE = "table"


class OcrStatus(StrEnum):
    NOT_REQUIRED = "NOT_REQUIRED"
    PENDING = "PENDING"
    COMPLETED = "COMPLETED"


class SourceLocation(BaseModel):
    model_config = ConfigDict(frozen=True)

    page_number: int | None = Field(default=None, ge=1)
    line_start: int | None = Field(default=None, ge=1)
    line_end: int | None = Field(default=None, ge=1)
    paragraph_index: int | None = Field(default=None, ge=0)
    run_index: int | None = Field(default=None, ge=0)
    table_index: int | None = Field(default=None, ge=0)
    table_cell: str | None = None
    bbox: tuple[float, float, float, float] | None = None


class OcrTextSpan(BaseModel):
    model_config = ConfigDict(frozen=True)

    text: str = Field(min_length=1)
    confidence: float = Field(ge=0, le=1)
    image_bbox: tuple[float, float, float, float]
    source_bbox: tuple[float, float, float, float] | None = None


class NormalizedImage(BaseModel):
    model_config = ConfigDict(frozen=True)

    asset_id: str
    storage_object_key: str | None = None
    sha256: str = Field(min_length=64, max_length=64)
    content_type: str
    width_pixels: int | None = Field(default=None, ge=1)
    height_pixels: int | None = Field(default=None, ge=1)
    alt_text: str | None = None
    ocr_required: bool = False
    ocr_status: OcrStatus = OcrStatus.NOT_REQUIRED
    ocr_provider: str | None = None
    ocr_model: str | None = None
    ocr_text: str | None = None
    ocr_mean_confidence: float | None = Field(default=None, ge=0, le=1)
    ocr_spans: tuple[OcrTextSpan, ...] = ()


class PageAnalysis(BaseModel):
    model_config = ConfigDict(frozen=True)

    page_number: int = Field(ge=1)
    width_points: float = Field(gt=0)
    height_points: float = Field(gt=0)
    text_char_count: int = Field(ge=0)
    image_count: int = Field(ge=0)
    max_image_coverage: float = Field(ge=0, le=1)
    ocr_required: bool = False
    ocr_reason: str | None = None


class NormalizedBlock(BaseModel):
    model_config = ConfigDict(frozen=True)

    block_id: str
    block_type: BlockType
    text: str
    heading_path: tuple[str, ...] = ()
    source: SourceLocation
    reference: str | None = None
    image: NormalizedImage | None = None


class NormalizedDocument(BaseModel):
    model_config = ConfigDict(frozen=True)

    schema_version: Literal[1] = 1
    document_id: str
    document_version_id: str
    original_filename: str
    source_content_type: str
    source_sha256: str = Field(min_length=64, max_length=64)
    parser_tool: str
    blocks: tuple[NormalizedBlock, ...]
    pages: tuple[PageAnalysis, ...] = ()
    warnings: tuple[str, ...] = ()

    def to_json_bytes(self) -> bytes:
        return self.model_dump_json().encode("utf-8")
