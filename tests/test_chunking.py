from app.modules.ingestion.chunking import ChunkingError, StructureAwareChunker
from app.modules.ingestion.normalized import (
    BlockType,
    NormalizedBlock,
    NormalizedDocument,
    NormalizedImage,
    OcrStatus,
    SourceLocation,
)


def document(*blocks: NormalizedBlock) -> NormalizedDocument:
    return NormalizedDocument(
        document_id="document-1",
        document_version_id="version-1",
        original_filename="权限设计.md",
        source_content_type="text/markdown",
        source_sha256="a" * 64,
        parser_tool="parse_markdown",
        blocks=blocks,
    )


def block(
    block_id: str,
    text: str,
    *,
    heading_path: tuple[str, ...] = ("权限",),
    image: NormalizedImage | None = None,
) -> NormalizedBlock:
    return NormalizedBlock(
        block_id=block_id,
        block_type=BlockType.IMAGE if image else BlockType.PARAGRAPH,
        text=text,
        heading_path=heading_path,
        source=SourceLocation(line_start=1, line_end=1),
        image=image,
    )


def chunker(*, max_chars: int = 200, overlap_chars: int = 20, limit: int = 100):
    return StructureAwareChunker(
        max_chars=max_chars,
        overlap_chars=overlap_chars,
        max_chunks_per_document=limit,
    )


def test_packs_adjacent_blocks_but_preserves_heading_boundaries():
    artifact = chunker().chunk(
        document(
            block("b1", "第一段", heading_path=("A",)),
            block("b2", "第二段", heading_path=("A",)),
            block("b3", "第三段", heading_path=("B",)),
        ),
        knowledge_base_id="kb-1",
        folder_scope_id="folder-a",
    )

    assert artifact.folder_scope_id == "folder-a"
    assert artifact.chunk_count == 2
    assert artifact.chunks[0].text == "第一段\n\n第二段"
    assert artifact.chunks[0].heading_path == ("A",)
    assert [ref.block_id for ref in artifact.chunks[0].source_refs] == ["b1", "b2"]
    assert artifact.chunks[1].heading_path == ("B",)


def test_splits_long_blocks_with_overlap_and_stable_ids():
    value = "甲" * 140 + "。" + "乙" * 140
    source = document(block("b1", value))
    first = chunker(max_chars=200, overlap_chars=20).chunk(
        source,
        knowledge_base_id="kb-1",
        folder_scope_id="folder-a",
    )
    second = chunker(max_chars=200, overlap_chars=20).chunk(
        source,
        knowledge_base_id="kb-1",
        folder_scope_id="folder-a",
    )

    assert first.chunk_count == 2
    assert all(item.char_count <= 200 for item in first.chunks)
    assert first.chunks[0].text[-20:] == first.chunks[1].text[:20]
    assert [item.chunk_id for item in first.chunks] == [
        item.chunk_id for item in second.chunks
    ]
    assert first.chunks[0].source_refs[0].text_start == 0
    assert first.chunks[1].source_refs[0].text_start > 0


def test_pending_ocr_is_not_published_as_searchable_text():
    pending = NormalizedImage(
        asset_id="image-1",
        sha256="b" * 64,
        content_type="image/png",
        ocr_required=True,
        ocr_status=OcrStatus.PENDING,
    )
    artifact = chunker().chunk(
        document(block("b1", "等待识别", image=pending)),
        knowledge_base_id="kb-1",
        folder_scope_id="folder-a",
    )

    assert artifact.chunk_count == 0


def test_folder_scope_is_not_a_user_or_group_acl_snapshot():
    source = document(block("b1", "只记录目录范围"))
    artifact = chunker().chunk(
        source,
        knowledge_base_id="kb-1",
        folder_scope_id="folder-a",
    )
    payload = artifact.model_dump(mode="json")

    assert payload["folder_scope_id"] == "folder-a"
    assert "user_ids" not in payload
    assert "group_ids" not in payload
    assert "acl" not in payload


def test_rejects_documents_over_the_configured_chunk_limit():
    source = document(
        block("b1", "A" * 200, heading_path=("A",)),
        block("b2", "B" * 200, heading_path=("B",)),
    )

    try:
        chunker(limit=1).chunk(
            source,
            knowledge_base_id="kb-1",
            folder_scope_id="folder-a",
        )
    except ChunkingError as exc:
        assert "maximum chunk count" in str(exc)
    else:
        raise AssertionError("chunk limit was not enforced")


def test_artifact_schema_rejects_tampered_chunk_text_metadata():
    artifact = chunker().chunk(
        document(block("b1", "可信文本")),
        knowledge_base_id="kb-1",
        folder_scope_id="folder-a",
    )
    payload = artifact.model_dump(mode="json")
    payload["chunks"][0]["char_count"] = 999

    try:
        type(artifact).model_validate(payload)
    except ValueError as exc:
        assert "character count" in str(exc)
    else:
        raise AssertionError("tampered chunk metadata was accepted")
