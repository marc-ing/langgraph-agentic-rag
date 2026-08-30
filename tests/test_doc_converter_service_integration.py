import hashlib
import os
from io import BytesIO

import pytest

from app.modules.ingestion.doc_converter import (
    DocumentConversionError,
    DocParser,
    HttpDocConverter,
)
from app.modules.ingestion.parsers import ParseSource
from tests.doc_fixture import build_real_legacy_doc


pytestmark = pytest.mark.doc_converter_integration


def require_converter() -> None:
    if os.getenv("RAG_RUN_DOC_CONVERTER_TESTS") != "1":
        pytest.skip(
            "set RAG_RUN_DOC_CONVERTER_TESTS=1 to run LibreOffice integration tests"
        )


def converter(*, token: str = "permission-rag-converter-dev-token") -> HttpDocConverter:
    return HttpDocConverter(
        endpoint=os.getenv("RAG_DOC_CONVERTER_ENDPOINT", "http://127.0.0.1:9200"),
        token=token,
        timeout_seconds=35,
        max_output_bytes=200 * 1024 * 1024,
    )


def source_for(content: bytes) -> ParseSource:
    return ParseSource(
        document_id="real-doc",
        document_version_id="v1",
        original_filename="真实权限方案.doc",
        content_type="application/msword",
        sha256=hashlib.sha256(content).hexdigest(),
    )


def test_real_word_97_doc_is_converted_and_parsed_with_image() -> None:
    require_converter()
    content = build_real_legacy_doc()
    result = DocParser(
        converter=converter(),
        max_input_bytes=100 * 1024 * 1024,
        max_output_bytes=200 * 1024 * 1024,
    ).parse(BytesIO(content), source=source_for(content))

    texts = [block.text for block in result.document.blocks]
    assert texts[:4] == ["权限架构", "图片前说明。", "Image1", "图片后说明。"]
    assert "角色权限研发读取" in texts
    assert len(result.assets) == 1
    assert result.assets[0].content.startswith(b"\x89PNG")
    assert result.document.parser_tool == "convert_doc"
    assert result.document.warnings == (
        "Converted legacy DOC to DOCX with libreoffice-docx",
    )


def test_real_service_rejects_wrong_bearer_token() -> None:
    require_converter()
    content = build_real_legacy_doc()
    with pytest.raises(DocumentConversionError, match=r"\(401\)"):
        converter(token="wrong-token-but-long-enough").convert(
            content,
            source=source_for(content),
        )
