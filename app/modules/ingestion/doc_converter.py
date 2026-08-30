from dataclasses import dataclass
from io import BytesIO
from pathlib import PurePath
from typing import BinaryIO, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import OpenerDirector, Request, build_opener
import zipfile

from app.modules.ingestion.docx_parser import DocxParser
from app.modules.ingestion.parsers import (
    DocumentParseError,
    DocumentParser,
    ParseResult,
    ParseSource,
)
from app.modules.ingestion.pdf_parser import PdfParser
from app.modules.ingestion.routing import ParserTool


_COMPOUND_FILE_MAGIC = bytes.fromhex("D0CF11E0A1B11AE1")
_COMPOUND_FILE_HEADER_BYTES = 512
_COMPOUND_FILE_BYTE_ORDER = b"\xfe\xff"
_COMPOUND_FILE_SECTOR_SHIFTS = {b"\x09\x00", b"\x0c\x00"}
_DOCX_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)
_CONVERT_PATH = "/v1/convert/doc-to-docx"


class DocumentConversionError(DocumentParseError):
    """Raised when a legacy document cannot be converted safely."""


@dataclass(frozen=True)
class ConvertedDocument:
    content: bytes
    extension: str

    def __post_init__(self) -> None:
        normalized_extension = self.extension.strip().lower().lstrip(".")
        if normalized_extension not in {"docx", "pdf"}:
            raise DocumentConversionError(
                "DOC converter returned a non-allowlisted output format"
            )
        if not isinstance(self.content, bytes):
            raise DocumentConversionError("DOC converter output must be bytes")
        if not self.content:
            raise DocumentConversionError("DOC converter returned an empty document")
        object.__setattr__(self, "extension", normalized_extension)


class DocumentConverter(Protocol):
    """Conversion boundary implemented by the future isolated service."""

    name: str

    def convert(
        self,
        content: bytes,
        *,
        source: ParseSource,
    ) -> ConvertedDocument: ...


class HttpDocConverter:
    """Authenticated client for the isolated LibreOffice sidecar."""

    name = "libreoffice-docx"

    def __init__(
        self,
        *,
        endpoint: str,
        token: str,
        timeout_seconds: float,
        max_output_bytes: int,
        opener: OpenerDirector | None = None,
    ) -> None:
        normalized_endpoint = endpoint.strip().rstrip("/")
        parsed = urlsplit(normalized_endpoint)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("DOC converter endpoint must be an HTTP(S) origin")
        if len(token) < 16:
            raise ValueError("DOC converter token must contain at least 16 characters")
        if timeout_seconds <= 0 or max_output_bytes <= 0:
            raise ValueError("DOC converter timeout and output limit must be positive")
        self._url = f"{normalized_endpoint}{_CONVERT_PATH}"
        self._token = token
        self._timeout_seconds = timeout_seconds
        self._max_output_bytes = max_output_bytes
        self._opener = opener or build_opener()

    def convert(
        self,
        content: bytes,
        *,
        source: ParseSource,
    ) -> ConvertedDocument:
        request = Request(
            self._url,
            data=content,
            headers={
                "Accept": _DOCX_CONTENT_TYPE,
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/msword",
                "X-Source-SHA256": source.sha256,
            },
            method="POST",
        )
        try:
            with self._opener.open(
                request,
                timeout=self._timeout_seconds,
            ) as response:
                content_type = response.headers.get_content_type()
                raw_length = response.headers.get("Content-Length")
                if raw_length is not None:
                    try:
                        declared_length = int(raw_length)
                    except ValueError as exc:
                        raise DocumentConversionError(
                            "DOC converter returned an invalid Content-Length"
                        ) from exc
                    if declared_length > self._max_output_bytes:
                        raise DocumentConversionError(
                            "Converted DOC exceeds the output size limit"
                        )
                converted = response.read(self._max_output_bytes + 1)
        except DocumentConversionError:
            raise
        except HTTPError as exc:
            detail = _http_error_detail(exc)
            raise DocumentConversionError(
                f"DOC converter rejected the document ({exc.code}): {detail}"
            ) from exc
        except (TimeoutError, URLError, OSError) as exc:
            raise DocumentConversionError("DOC converter is unavailable") from exc

        if content_type != _DOCX_CONTENT_TYPE:
            raise DocumentConversionError(
                "DOC converter returned an unexpected content type"
            )
        if len(converted) > self._max_output_bytes:
            raise DocumentConversionError("Converted DOC exceeds the output size limit")
        return ConvertedDocument(content=converted, extension="docx")


class DocParser:
    """Validate legacy DOC, convert it, then reuse an allowlisted parser."""

    tool = ParserTool.DOC

    def __init__(
        self,
        *,
        converter: DocumentConverter,
        max_input_bytes: int,
        max_output_bytes: int,
        docx_parser: DocumentParser | None = None,
        pdf_parser: DocumentParser | None = None,
    ) -> None:
        if max_input_bytes <= 0 or max_output_bytes <= 0:
            raise ValueError("DOC conversion byte limits must be positive")
        if not converter.name.strip():
            raise ValueError("DOC converter name cannot be blank")
        self._converter = converter
        self._max_input_bytes = max_input_bytes
        self._max_output_bytes = max_output_bytes
        self._parsers = {
            "docx": docx_parser or DocxParser(),
            "pdf": pdf_parser or PdfParser(),
        }

    def parse(self, stream: BinaryIO, *, source: ParseSource) -> ParseResult:
        if PurePath(source.original_filename).suffix.lower() != ".doc":
            raise DocumentConversionError("DOC converter only accepts .doc sources")
        content = _read_bounded(stream, limit=self._max_input_bytes)
        _validate_compound_file(content)

        try:
            converted = self._converter.convert(content, source=source)
        except DocumentConversionError:
            raise
        except Exception as exc:
            raise DocumentConversionError("DOC converter failed") from exc
        if not isinstance(converted, ConvertedDocument):
            raise DocumentConversionError(
                "DOC converter returned an invalid result contract"
            )
        if len(converted.content) > self._max_output_bytes:
            raise DocumentConversionError("Converted DOC exceeds the output size limit")

        parser = self._parsers[converted.extension]
        _validate_converted_content(converted)
        converted_filename = (
            f"{PurePath(source.original_filename).stem}.{converted.extension}"
        )
        converted_source = ParseSource(
            document_id=source.document_id,
            document_version_id=source.document_version_id,
            original_filename=converted_filename,
            content_type=(
                _DOCX_CONTENT_TYPE
                if converted.extension == "docx"
                else "application/pdf"
            ),
            sha256=source.sha256,
        )
        parsed = parser.parse(BytesIO(converted.content), source=converted_source)
        conversion_warning = (
            f"Converted legacy DOC to {converted.extension.upper()} "
            f"with {self._converter.name}"
        )
        return ParseResult(
            document=parsed.document.model_copy(
                update={
                    "original_filename": source.original_filename,
                    "source_content_type": source.content_type,
                    "source_sha256": source.sha256,
                    "parser_tool": self.tool.value,
                    "warnings": (
                        conversion_warning,
                        *parsed.document.warnings,
                    ),
                }
            ),
            assets=parsed.assets,
        )


def _read_bounded(stream: BinaryIO, *, limit: int) -> bytes:
    stream.seek(0)
    content = stream.read(limit + 1)
    if not isinstance(content, bytes):
        raise DocumentConversionError("DOC source stream must be binary")
    if len(content) > limit:
        raise DocumentConversionError("DOC exceeds the conversion input size limit")
    if not content:
        raise DocumentConversionError("DOC source is empty")
    return content


def _validate_compound_file(content: bytes) -> None:
    if len(content) < _COMPOUND_FILE_HEADER_BYTES:
        raise DocumentConversionError("DOC is not a complete OLE compound file")
    if content[: len(_COMPOUND_FILE_MAGIC)] != _COMPOUND_FILE_MAGIC:
        raise DocumentConversionError("DOC does not have an OLE compound-file signature")
    if content[28:30] != _COMPOUND_FILE_BYTE_ORDER:
        raise DocumentConversionError("DOC compound-file byte order is invalid")
    if content[30:32] not in _COMPOUND_FILE_SECTOR_SHIFTS:
        raise DocumentConversionError("DOC compound-file sector size is invalid")


def _validate_converted_content(converted: ConvertedDocument) -> None:
    if converted.extension == "pdf":
        if not converted.content.startswith(b"%PDF-"):
            raise DocumentConversionError(
                "DOC converter returned invalid PDF content"
            )
        return
    if not zipfile.is_zipfile(BytesIO(converted.content)):
        raise DocumentConversionError("DOC converter returned invalid DOCX content")


def _http_error_detail(error: HTTPError) -> str:
    try:
        payload = error.read(2048).decode("utf-8", errors="replace")
    except OSError:
        return "conversion request failed"
    normalized = " ".join(payload.split())
    return normalized[:500] or "conversion request failed"
