import argparse
import asyncio
import logging
import os
import socket

from app.core.config import Settings
from app.core.database import Database
from app.core.logging import configure_logging
from app.modules.document.storage import MinioObjectStorage
from app.modules.ingestion.chunking import StructureAwareChunker
from app.modules.ingestion.doc_converter import DocParser, HttpDocConverter
from app.modules.ingestion.docx_parser import DocxParser
from app.modules.ingestion.ocr import RapidOcrProvider
from app.modules.ingestion.parsers import MarkdownParser, ParserRegistry
from app.modules.ingestion.pdf_parser import PdfParser
from app.modules.ingestion.queue import IngestionJobQueue
from app.modules.ingestion.worker import IngestionWorker


logger = logging.getLogger(__name__)


def build_parser_registry(settings: Settings) -> ParserRegistry:
    parsers = [MarkdownParser(), DocxParser(), PdfParser()]
    if settings.doc_converter == "http":
        parsers.append(
            DocParser(
                converter=HttpDocConverter(
                    endpoint=settings.doc_converter_endpoint,
                    token=settings.doc_converter_token.get_secret_value(),
                    timeout_seconds=settings.doc_converter_client_timeout_seconds,
                    max_output_bytes=settings.doc_converter_max_output_bytes,
                ),
                max_input_bytes=settings.document_max_upload_bytes,
                max_output_bytes=settings.doc_converter_max_output_bytes,
            )
        )
    return ParserRegistry(parsers)


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the document ingestion worker")
    parser.add_argument(
        "--worker-id",
        default=f"{socket.gethostname()}-{os.getpid()}",
        help="Stable identifier used to own job leases",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Process at most one eligible job, then exit",
    )
    return parser.parse_args()


async def _run(arguments: argparse.Namespace) -> None:
    settings = Settings()
    configure_logging(settings.log_level)
    database = Database(settings)
    storage = MinioObjectStorage(settings)
    queue = IngestionJobQueue(
        database=database,
        lease_seconds=settings.ingestion_worker_lease_seconds,
        retry_base_seconds=settings.ingestion_worker_retry_base_seconds,
    )
    ocr_provider = (
        RapidOcrProvider(
            min_confidence=settings.ocr_min_confidence,
            max_image_pixels=settings.ocr_max_image_pixels,
        )
        if settings.ocr_provider == "rapidocr"
        else None
    )
    worker = IngestionWorker(
        queue=queue,
        storage=storage,
        parsers=build_parser_registry(settings),
        spool_max_bytes=settings.ingestion_worker_spool_max_bytes,
        ocr_provider=ocr_provider,
        ocr_max_images_per_document=settings.ocr_max_images_per_document,
        chunker=StructureAwareChunker(
            max_chars=settings.chunk_max_chars,
            overlap_chars=settings.chunk_overlap_chars,
            max_chunks_per_document=settings.chunk_max_chunks_per_document,
        ),
    )
    try:
        await storage.initialize()
        if arguments.once:
            result = await worker.run_once(worker_id=arguments.worker_id)
            logger.info(
                "worker run completed status=%s job_id=%s detail=%s",
                result.status,
                result.job_id,
                result.detail,
            )
            return
        await worker.run_forever(
            worker_id=arguments.worker_id,
            poll_seconds=settings.ingestion_worker_poll_seconds,
        )
    finally:
        await database.dispose()


def main() -> None:
    try:
        asyncio.run(_run(_arguments()))
    except KeyboardInterrupt:
        logger.info("ingestion worker stopped")


if __name__ == "__main__":
    main()
