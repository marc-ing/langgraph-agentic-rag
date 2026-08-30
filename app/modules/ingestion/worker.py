import asyncio
import hashlib
import logging
from dataclasses import dataclass
from enum import StrEnum
from io import BytesIO
from tempfile import SpooledTemporaryFile

from app.modules.document.models import IngestionJobType
from app.modules.document.storage import ObjectStorage
from app.modules.ingestion.chunking import StructureAwareChunker
from app.modules.ingestion.normalized import (
    NormalizedDocument,
    OcrStatus,
    OcrTextSpan,
)
from app.modules.ingestion.ocr import OcrProvider, OcrProviderError, OcrResult
from app.modules.ingestion.parsers import ParseResult, ParseSource, ParserRegistry
from app.modules.ingestion.queue import (
    ClaimedIngestionJob,
    IngestionJobLeaseLostError,
    IngestionJobQueue,
    NormalizedArtifact,
)


logger = logging.getLogger(__name__)


class WorkerRunStatus(StrEnum):
    IDLE = "IDLE"
    SUCCEEDED = "SUCCEEDED"
    RETRY_SCHEDULED = "RETRY_SCHEDULED"
    FAILED = "FAILED"


@dataclass(frozen=True)
class WorkerRunResult:
    status: WorkerRunStatus
    job_id: str | None = None
    detail: str | None = None


class IngestionWorker:
    def __init__(
        self,
        *,
        queue: IngestionJobQueue,
        storage: ObjectStorage,
        parsers: ParserRegistry,
        spool_max_bytes: int,
        ocr_provider: OcrProvider | None = None,
        ocr_max_images_per_document: int = 200,
        chunker: StructureAwareChunker | None = None,
    ) -> None:
        if spool_max_bytes <= 0 or ocr_max_images_per_document <= 0:
            raise ValueError("Worker spool and OCR image limits must be positive")
        self._queue = queue
        self._storage = storage
        self._parsers = parsers
        self._spool_max_bytes = spool_max_bytes
        self._ocr_provider = ocr_provider
        self._ocr_max_images_per_document = ocr_max_images_per_document
        self._chunker = chunker or StructureAwareChunker(
            max_chars=1_200,
            overlap_chars=120,
            max_chunks_per_document=10_000,
        )

    async def run_once(self, *, worker_id: str) -> WorkerRunResult:
        claimed = await self._queue.claim_next(
            worker_id=worker_id,
            allowed_parser_tools=self._parsers.tools,
            allowed_job_types=frozenset(
                {IngestionJobType.INGEST, IngestionJobType.DELETE}
            ),
        )
        if claimed is None:
            return WorkerRunResult(WorkerRunStatus.IDLE)

        artifact: NormalizedArtifact | None = None
        try:
            if claimed.job_type == IngestionJobType.DELETE.value:
                await self._delete_objects(claimed)
                artifact = None
            else:
                artifact = await self._normalize_document(claimed)
            await self._queue.succeed(
                job_id=claimed.id,
                worker_id=worker_id,
                artifact=artifact,
            )
        except Exception as exc:
            if artifact is not None and claimed.job_type == IngestionJobType.INGEST.value:
                await self._cleanup_objects(artifact.object_keys)
            try:
                failed = await self._queue.fail(
                    job_id=claimed.id,
                    worker_id=worker_id,
                    error=str(exc),
                )
            except IngestionJobLeaseLostError:
                detail = f"{exc}; worker lease was lost before failure recording"
                logger.warning(
                    "ingestion job lease lost job_id=%s error=%s",
                    claimed.id,
                    exc,
                )
                return WorkerRunResult(
                    WorkerRunStatus.FAILED,
                    claimed.id,
                    detail,
                )
            status = (
                WorkerRunStatus.RETRY_SCHEDULED
                if failed.will_retry
                else WorkerRunStatus.FAILED
            )
            logger.warning(
                "ingestion job failed job_id=%s attempt=%s retry=%s error=%s",
                claimed.id,
                failed.attempt_count,
                failed.will_retry,
                exc,
            )
            return WorkerRunResult(status, claimed.id, str(exc))

        logger.info(
            "ingestion job succeeded job_id=%s type=%s",
            claimed.id,
            claimed.job_type,
        )
        return WorkerRunResult(WorkerRunStatus.SUCCEEDED, claimed.id)

    async def run_forever(
        self,
        *,
        worker_id: str,
        poll_seconds: float,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        if poll_seconds <= 0:
            raise ValueError("Worker poll interval must be positive")
        stop = stop_event or asyncio.Event()
        while not stop.is_set():
            result = await self.run_once(worker_id=worker_id)
            if result.status is not WorkerRunStatus.IDLE:
                continue
            try:
                await asyncio.wait_for(stop.wait(), timeout=poll_seconds)
            except TimeoutError:
                pass

    async def _normalize_document(
        self,
        claimed: ClaimedIngestionJob,
    ) -> NormalizedArtifact:
        if claimed.parser_tool is None:
            raise RuntimeError("INGEST job does not have a parser route")
        parser = self._parsers.parser_for(claimed.parser_tool)
        with SpooledTemporaryFile(max_size=self._spool_max_bytes, mode="w+b") as source_file:
            downloaded = await self._storage.download_object(
                object_key=claimed.storage_object_key,
                destination=source_file,
            )
            if downloaded.size != claimed.size_bytes:
                raise RuntimeError(
                    "Downloaded object size does not match document metadata"
                )
            parsed: ParseResult = await asyncio.to_thread(
                parser.parse,
                source_file,
                source=ParseSource(
                    document_id=claimed.document_id,
                    document_version_id=claimed.document_version_id,
                    original_filename=claimed.original_filename,
                    content_type=claimed.content_type,
                    sha256=claimed.source_sha256,
                ),
            )

        parsed = await self._apply_ocr(parsed)

        written_keys: list[str] = []
        try:
            normalized, asset_object_keys = await self._store_assets(
                claimed=claimed,
                parsed=parsed,
                written_keys=written_keys,
            )
            chunk_artifact = self._chunker.chunk(
                normalized,
                knowledge_base_id=claimed.knowledge_base_id,
                folder_scope_id=claimed.folder_scope_id,
            )
            attempt_prefix = (
                f"{claimed.knowledge_base_id}/{claimed.document_id}/"
                f"{claimed.document_version_id}/attempt-{claimed.attempt_count}"
            )

            content = normalized.to_json_bytes()
            digest = hashlib.sha256(content).hexdigest()
            object_key = f"{attempt_prefix}/normalized-v1.json"
            stored = await self._storage.put_object(
                object_key=object_key,
                data=BytesIO(content),
                length=len(content),
                content_type="application/json",
                metadata={
                    "sha256": digest,
                    "source-sha256": claimed.source_sha256,
                    "schema-version": str(normalized.schema_version),
                },
            )
            written_keys.append(stored.object_key)

            chunk_content = chunk_artifact.to_json_bytes()
            chunk_digest = hashlib.sha256(chunk_content).hexdigest()
            chunk_object_key = f"{attempt_prefix}/chunks-v1.json"
            stored_chunks = await self._storage.put_object(
                object_key=chunk_object_key,
                data=BytesIO(chunk_content),
                length=len(chunk_content),
                content_type="application/json",
                metadata={
                    "sha256": chunk_digest,
                    "source-sha256": claimed.source_sha256,
                    "schema-version": str(chunk_artifact.schema_version),
                    "chunking-revision": chunk_artifact.chunking_revision,
                    "folder-scope-id": claimed.folder_scope_id,
                },
            )
            written_keys.append(stored_chunks.object_key)

            completed_images = tuple(
                block.image
                for block in normalized.blocks
                if block.image is not None
                and block.image.ocr_status == OcrStatus.COMPLETED
            )
            providers = {
                image.ocr_provider
                for image in completed_images
                if image.ocr_provider is not None
            }
            if len(providers) > 1:
                raise OcrProviderError("A document used multiple OCR providers")
            return NormalizedArtifact(
                parser_tool=claimed.parser_tool,
                schema_version=normalized.schema_version,
                storage_bucket=stored.bucket,
                storage_object_key=stored.object_key,
                sha256=digest,
                chunk_schema_version=chunk_artifact.schema_version,
                chunk_storage_bucket=stored_chunks.bucket,
                chunk_storage_object_key=stored_chunks.object_key,
                chunk_sha256=chunk_digest,
                chunk_count=chunk_artifact.chunk_count,
                asset_object_keys=asset_object_keys,
                pending_ocr_count=sum(
                    1
                    for block in normalized.blocks
                    if block.image is not None
                    and block.image.ocr_status == OcrStatus.PENDING
                ),
                completed_ocr_count=len(completed_images),
                ocr_provider=next(iter(providers), None),
            )
        except Exception:
            await self._cleanup_objects(tuple(reversed(written_keys)))
            raise

    async def _apply_ocr(self, parsed: ParseResult) -> ParseResult:
        candidates = tuple(
            block
            for block in parsed.document.blocks
            if block.image is not None
            and block.image.ocr_status == OcrStatus.PENDING
        )
        if not candidates or self._ocr_provider is None:
            return parsed
        if len(candidates) > self._ocr_max_images_per_document:
            raise OcrProviderError("Document exceeds the OCR image count limit")

        assets = {asset.asset_id: asset for asset in parsed.assets}
        results: dict[str, OcrResult] = {}
        updated_blocks = []
        warnings = list(parsed.document.warnings)
        for block in parsed.document.blocks:
            image = block.image
            if image is None or image.ocr_status != OcrStatus.PENDING:
                updated_blocks.append(block)
                continue
            asset = assets.get(image.asset_id)
            if asset is None:
                raise OcrProviderError("OCR image asset is missing")
            result = results.get(image.asset_id)
            if result is None:
                result = await asyncio.to_thread(
                    self._ocr_provider.recognize,
                    content=asset.content,
                    content_type=asset.content_type,
                )
                results[image.asset_id] = result
            spans = tuple(
                OcrTextSpan(
                    text=line.text,
                    confidence=line.confidence,
                    image_bbox=line.bbox,
                    source_bbox=_map_to_source_bbox(
                        image_bbox=line.bbox,
                        image_width=image.width_pixels,
                        image_height=image.height_pixels,
                        source_bbox=block.source.bbox,
                    ),
                )
                for line in result.lines
            )
            if not spans:
                warnings.append(f"OCR found no text in block {block.block_id}")
            updated_blocks.append(
                block.model_copy(
                    update={
                        "text": result.text,
                        "image": image.model_copy(
                            update={
                                "ocr_status": OcrStatus.COMPLETED,
                                "ocr_provider": result.provider,
                                "ocr_model": result.model,
                                "ocr_text": result.text,
                                "ocr_mean_confidence": result.mean_confidence,
                                "ocr_spans": spans,
                            }
                        ),
                    }
                )
            )
        return ParseResult(
            document=parsed.document.model_copy(
                update={
                    "blocks": tuple(updated_blocks),
                    "warnings": tuple(warnings),
                }
            ),
            assets=parsed.assets,
        )

    async def _store_assets(
        self,
        *,
        claimed: ClaimedIngestionJob,
        parsed: ParseResult,
        written_keys: list[str],
    ) -> tuple[NormalizedDocument, tuple[str, ...]]:
        object_keys: dict[str, str] = {}
        for asset in parsed.assets:
            object_key = (
                f"{claimed.knowledge_base_id}/{claimed.document_id}/"
                f"{claimed.document_version_id}/attempt-{claimed.attempt_count}/images/"
                f"{asset.asset_id}.{asset.extension}"
            )
            stored = await self._storage.put_object(
                object_key=object_key,
                data=BytesIO(asset.content),
                length=len(asset.content),
                content_type=asset.content_type,
                metadata={
                    "sha256": asset.sha256,
                    "source-sha256": claimed.source_sha256,
                },
            )
            object_keys[asset.asset_id] = stored.object_key
            written_keys.append(stored.object_key)

        blocks = tuple(
            block.model_copy(
                update={
                    "image": block.image.model_copy(
                        update={
                            "storage_object_key": object_keys[block.image.asset_id]
                        }
                    )
                }
            )
            if block.image is not None
            else block
            for block in parsed.document.blocks
        )
        return (
            parsed.document.model_copy(update={"blocks": blocks}),
            tuple(object_keys.values()),
        )

    async def _delete_objects(self, claimed: ClaimedIngestionJob) -> None:
        await self._storage.remove_object(object_key=claimed.storage_object_key)
        if claimed.parsed_storage_object_key:
            await self._storage.remove_object(
                object_key=claimed.parsed_storage_object_key
            )
        for object_key in claimed.parsed_asset_object_keys:
            await self._storage.remove_object(object_key=object_key)
        if claimed.chunk_storage_object_key:
            await self._storage.remove_object(
                object_key=claimed.chunk_storage_object_key
            )

    async def _cleanup_objects(self, object_keys: tuple[str, ...]) -> None:
        for object_key in object_keys:
            try:
                await self._storage.remove_object(object_key=object_key)
            except Exception as exc:
                logger.error(
                    "ingestion artifact compensation failed object_key=%s error=%s",
                    object_key,
                    exc,
                )


def _map_to_source_bbox(
    *,
    image_bbox: tuple[float, float, float, float],
    image_width: int | None,
    image_height: int | None,
    source_bbox: tuple[float, float, float, float] | None,
) -> tuple[float, float, float, float] | None:
    if image_width is None or image_height is None or source_bbox is None:
        return None
    source_x0, source_y0, source_x1, source_y1 = source_bbox
    image_x0, image_y0, image_x1, image_y1 = image_bbox
    image_x0 = min(max(image_x0, 0), image_width)
    image_y0 = min(max(image_y0, 0), image_height)
    image_x1 = min(max(image_x1, 0), image_width)
    image_y1 = min(max(image_y1, 0), image_height)
    width_ratio = (source_x1 - source_x0) / image_width
    height_ratio = (source_y1 - source_y0) / image_height
    mapped = (
        source_x0 + image_x0 * width_ratio,
        source_y0 + image_y0 * height_ratio,
        source_x0 + image_x1 * width_ratio,
        source_y0 + image_y1 * height_ratio,
    )
    return tuple(round(value, 3) for value in mapped)
