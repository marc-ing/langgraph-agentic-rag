import hashlib
from dataclasses import dataclass
from typing import Literal
from uuid import NAMESPACE_URL, uuid5

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.modules.ingestion.normalized import (
    BlockType,
    NormalizedDocument,
    OcrStatus,
    SourceLocation,
)


CHUNK_SCHEMA_VERSION = 1
CHUNKING_REVISION = "structure-char-v1"


class ChunkSourceRef(BaseModel):
    """Trace one chunk fragment back to a normalized source block."""

    model_config = ConfigDict(frozen=True)

    block_id: str
    block_type: BlockType
    text_start: int = Field(ge=0)
    text_end: int = Field(gt=0)
    source: SourceLocation

    @model_validator(mode="after")
    def validate_text_range(self) -> "ChunkSourceRef":
        if self.text_end <= self.text_start:
            raise ValueError("Chunk source text range must be increasing")
        return self


class DocumentChunk(BaseModel):
    model_config = ConfigDict(frozen=True)

    chunk_id: str
    ordinal: int = Field(ge=0)
    text: str = Field(min_length=1)
    text_sha256: str = Field(min_length=64, max_length=64)
    char_count: int = Field(gt=0)
    heading_path: tuple[str, ...] = ()
    source_refs: tuple[ChunkSourceRef, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_text_metadata(self) -> "DocumentChunk":
        if self.char_count != len(self.text):
            raise ValueError("Chunk character count does not match its text")
        digest = hashlib.sha256(self.text.encode("utf-8")).hexdigest()
        if self.text_sha256 != digest:
            raise ValueError("Chunk text digest does not match its text")
        return self


class ChunkArtifact(BaseModel):
    """Deterministic, storage-ready Chunk output for one document version.

    Only the folder scope is persisted for authorization. User and group ACLs stay
    in MySQL and are evaluated at query time, so revocation never requires
    rewriting every chunk.
    """

    model_config = ConfigDict(frozen=True)

    schema_version: Literal[1] = CHUNK_SCHEMA_VERSION
    chunking_revision: Literal["structure-char-v1"] = CHUNKING_REVISION
    knowledge_base_id: str
    document_id: str
    document_version_id: str
    folder_scope_id: str
    source_sha256: str = Field(min_length=64, max_length=64)
    max_chars: int = Field(gt=0)
    overlap_chars: int = Field(ge=0)
    chunks: tuple[DocumentChunk, ...]

    @model_validator(mode="after")
    def validate_chunk_contract(self) -> "ChunkArtifact":
        if self.overlap_chars >= self.max_chars:
            raise ValueError("Chunk overlap must be smaller than chunk size")
        if tuple(chunk.ordinal for chunk in self.chunks) != tuple(range(len(self.chunks))):
            raise ValueError("Chunk ordinals must be contiguous and zero-based")
        return self

    @property
    def chunk_count(self) -> int:
        return len(self.chunks)

    def to_json_bytes(self) -> bytes:
        return self.model_dump_json().encode("utf-8")


class ChunkingError(ValueError):
    """Raised when normalized content cannot be chunked within safe limits."""


@dataclass(frozen=True)
class _Fragment:
    text: str
    heading_path: tuple[str, ...]
    source_ref: ChunkSourceRef


class StructureAwareChunker:
    """Pack normalized blocks by heading and split oversized blocks safely."""

    def __init__(
        self,
        *,
        max_chars: int,
        overlap_chars: int,
        max_chunks_per_document: int,
    ) -> None:
        if max_chars <= 0:
            raise ValueError("Chunk max characters must be positive")
        if overlap_chars < 0 or overlap_chars >= max_chars:
            raise ValueError("Chunk overlap must be non-negative and below max characters")
        if max_chunks_per_document <= 0:
            raise ValueError("Maximum chunks per document must be positive")
        self._max_chars = max_chars
        self._overlap_chars = overlap_chars
        self._max_chunks_per_document = max_chunks_per_document

    def chunk(
        self,
        document: NormalizedDocument,
        *,
        knowledge_base_id: str,
        folder_scope_id: str,
    ) -> ChunkArtifact:
        fragments: list[_Fragment] = []
        for block in document.blocks:
            if block.image is not None and block.image.ocr_status == OcrStatus.PENDING:
                continue
            for start, end, text in self._split_text(block.text):
                fragments.append(
                    _Fragment(
                        text=text,
                        heading_path=block.heading_path,
                        source_ref=ChunkSourceRef(
                            block_id=block.block_id,
                            block_type=block.block_type,
                            text_start=start,
                            text_end=end,
                            source=block.source,
                        ),
                    )
                )

        chunks: list[DocumentChunk] = []
        packed: list[_Fragment] = []
        packed_length = 0

        def flush() -> None:
            nonlocal packed, packed_length
            if not packed:
                return
            text = "\n\n".join(fragment.text for fragment in packed)
            digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
            ordinal = len(chunks)
            stable_id = uuid5(
                NAMESPACE_URL,
                f"permission-aware-rag:{document.document_version_id}:{ordinal}:{digest}",
            )
            chunks.append(
                DocumentChunk(
                    chunk_id=str(stable_id),
                    ordinal=ordinal,
                    text=text,
                    text_sha256=digest,
                    char_count=len(text),
                    heading_path=packed[0].heading_path,
                    source_refs=tuple(fragment.source_ref for fragment in packed),
                )
            )
            if len(chunks) > self._max_chunks_per_document:
                raise ChunkingError(
                    "Document exceeds the configured maximum chunk count"
                )
            packed = []
            packed_length = 0

        for fragment in fragments:
            separator_length = 2 if packed else 0
            heading_changed = bool(
                packed and packed[0].heading_path != fragment.heading_path
            )
            exceeds_limit = (
                packed_length + separator_length + len(fragment.text) > self._max_chars
            )
            if heading_changed or exceeds_limit:
                flush()
                separator_length = 0
            packed.append(fragment)
            packed_length += separator_length + len(fragment.text)
        flush()

        return ChunkArtifact(
            knowledge_base_id=knowledge_base_id,
            document_id=document.document_id,
            document_version_id=document.document_version_id,
            folder_scope_id=folder_scope_id,
            source_sha256=document.source_sha256,
            max_chars=self._max_chars,
            overlap_chars=self._overlap_chars,
            chunks=tuple(chunks),
        )

    def _split_text(self, value: str) -> tuple[tuple[int, int, str], ...]:
        raw_start = len(value) - len(value.lstrip())
        raw_end = len(value.rstrip())
        if raw_start >= raw_end:
            return ()

        parts: list[tuple[int, int, str]] = []
        cursor = raw_start
        while cursor < raw_end:
            proposed_end = min(cursor + self._max_chars, raw_end)
            segment_end = proposed_end
            if proposed_end < raw_end:
                minimum_break = cursor + max(self._max_chars // 2, 1)
                candidates = [
                    value.rfind(marker, minimum_break, proposed_end)
                    for marker in ("\n", "。", "！", "？", ".", "!", "?", ";", "；")
                ]
                boundary = max(candidates)
                if boundary >= minimum_break:
                    segment_end = boundary + 1

            fragment = value[cursor:segment_end]
            leading = len(fragment) - len(fragment.lstrip())
            trailing_end = len(fragment.rstrip())
            text_start = cursor + leading
            text_end = cursor + trailing_end
            if text_start < text_end:
                parts.append((text_start, text_end, value[text_start:text_end]))
            if segment_end >= raw_end:
                break

            next_cursor = max(segment_end - self._overlap_chars, cursor + 1)
            while next_cursor < raw_end and value[next_cursor].isspace():
                next_cursor += 1
            cursor = next_cursor
        return tuple(parts)
