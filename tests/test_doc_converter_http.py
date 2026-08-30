from email.message import Message
from io import BytesIO
from urllib.error import HTTPError, URLError

import pytest

from app.core.config import Settings
from app.modules.ingestion.doc_converter import (
    HttpDocConverter,
    DocumentConversionError,
)
from app.modules.ingestion.parsers import ParseSource
from app.modules.ingestion.routing import ParserTool
from app.workers.ingestion import build_parser_registry
from tests.docx_fixture import build_docx_with_image


DOCX_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)


def source() -> ParseSource:
    return ParseSource(
        document_id="document-id",
        document_version_id="version-id",
        original_filename="legacy.doc",
        content_type="application/msword",
        sha256="b" * 64,
    )


class FakeResponse:
    def __init__(
        self,
        content: bytes,
        *,
        content_type: str = DOCX_CONTENT_TYPE,
        declared_length: str | None = None,
    ) -> None:
        self._content = BytesIO(content)
        self.headers = Message()
        self.headers["Content-Type"] = content_type
        self.headers["Content-Length"] = declared_length or str(len(content))

    def read(self, size: int = -1) -> bytes:
        return self._content.read(size)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        return None


class FakeOpener:
    def __init__(self, response=None, error: Exception | None = None) -> None:
        self.response = response
        self.error = error
        self.request = None
        self.timeout = None

    def open(self, request, timeout: float):
        self.request = request
        self.timeout = timeout
        if self.error is not None:
            raise self.error
        return self.response


def client(opener: FakeOpener, *, max_output_bytes: int = 1024 * 1024):
    return HttpDocConverter(
        endpoint="http://127.0.0.1:9200",
        token="test-converter-token-123",
        timeout_seconds=12,
        max_output_bytes=max_output_bytes,
        opener=opener,
    )


def test_http_converter_sends_fixed_authenticated_request_and_returns_docx():
    content = build_docx_with_image()
    opener = FakeOpener(FakeResponse(content))

    result = client(opener).convert(b"legacy-doc", source=source())

    assert result.content == content
    assert result.extension == "docx"
    assert opener.timeout == 12
    assert opener.request.full_url == (
        "http://127.0.0.1:9200/v1/convert/doc-to-docx"
    )
    assert opener.request.get_method() == "POST"
    assert opener.request.get_header("Authorization") == (
        "Bearer test-converter-token-123"
    )
    assert opener.request.get_header("Content-type") == "application/msword"
    assert opener.request.get_header("X-source-sha256") == "b" * 64


@pytest.mark.parametrize(
    "endpoint",
    [
        "file:///tmp/converter",
        "http://user:password@127.0.0.1:9200",
        "http://127.0.0.1:9200/path",
        "http://127.0.0.1:9200?query=1",
    ],
)
def test_http_converter_rejects_unsafe_endpoint_shapes(endpoint):
    with pytest.raises(ValueError, match=r"HTTP\(S\) origin"):
        HttpDocConverter(
            endpoint=endpoint,
            token="test-converter-token-123",
            timeout_seconds=12,
            max_output_bytes=1024,
        )


def test_http_converter_rejects_short_token():
    with pytest.raises(ValueError, match="at least 16"):
        HttpDocConverter(
            endpoint="http://127.0.0.1:9200",
            token="short",
            timeout_seconds=12,
            max_output_bytes=1024,
        )


def test_http_converter_maps_service_and_network_failures():
    http_error = HTTPError(
        "http://127.0.0.1:9200/v1/convert/doc-to-docx",
        422,
        "Unprocessable Entity",
        Message(),
        BytesIO(b'{"error":"conversion_failed"}'),
    )
    with pytest.raises(DocumentConversionError, match="rejected.*422"):
        client(FakeOpener(error=http_error)).convert(b"doc", source=source())

    with pytest.raises(DocumentConversionError, match="unavailable"):
        client(FakeOpener(error=URLError("connection refused"))).convert(
            b"doc",
            source=source(),
        )


def test_http_converter_enforces_response_type_and_size():
    with pytest.raises(DocumentConversionError, match="unexpected content type"):
        client(
            FakeOpener(FakeResponse(b"content", content_type="text/plain"))
        ).convert(b"doc", source=source())

    with pytest.raises(DocumentConversionError, match="output size limit"):
        client(
            FakeOpener(FakeResponse(b"content", declared_length="1000")),
            max_output_bytes=10,
        ).convert(b"doc", source=source())

    with pytest.raises(DocumentConversionError, match="output size limit"):
        client(
            FakeOpener(FakeResponse(b"x" * 11, declared_length="11")),
            max_output_bytes=10,
        ).convert(b"doc", source=source())


def test_worker_registry_enables_doc_only_with_explicit_http_provider():
    disabled = build_parser_registry(Settings(doc_converter="disabled"))
    enabled = build_parser_registry(
        Settings(
            doc_converter="http",
            doc_converter_endpoint="http://127.0.0.1:9200",
            doc_converter_token="test-converter-token-123",
        )
    )

    assert ParserTool.DOC not in disabled.tools
    assert ParserTool.DOC in enabled.tools
