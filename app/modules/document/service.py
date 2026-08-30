import hashlib
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from io import BytesIO
from pathlib import PurePath
from typing import BinaryIO

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import Database
from app.core.errors import DomainError
from app.core.models import new_uuid
from app.modules.document.models import (
    Document,
    DocumentStatus,
    DocumentVersion,
    IngestionJob,
    IngestionJobStatus,
    IngestionJobType,
    IngestionStatus,
    IndexingStatus,
)
from app.modules.document.storage import ObjectStorage
from app.modules.ingestion.chunking import ChunkArtifact
from app.modules.knowledge.models import (
    Folder,
    FolderStatus,
    KnowledgeBase,
    KnowledgeBaseStatus,
)
from app.modules.knowledge.service import (
    FolderInactiveError,
    FolderNotFoundError,
    KnowledgeBaseInactiveError,
)
from app.modules.permission.versioning import (
    KnowledgeBaseNotFoundError,
    VersionSnapshot,
    bump_knowledge_versions,
    get_knowledge_versions,
)
from app.modules.retrieval.qdrant import VectorStore


SUPPORTED_EXTENSIONS = frozenset({"pdf", "docx", "doc", "md", "markdown"})
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")


def _utc_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class DocumentNotFoundError(DomainError):
    code = "DOCUMENT_NOT_FOUND"


class DocumentInactiveError(DomainError):
    code = "DOCUMENT_INACTIVE"


class DocumentNameConflictError(DomainError):
    code = "DOCUMENT_NAME_CONFLICT"


class RootFolderUploadForbiddenError(DomainError):
    code = "ROOT_FOLDER_UPLOAD_FORBIDDEN"


class UnsupportedDocumentTypeError(DomainError):
    code = "UNSUPPORTED_DOCUMENT_TYPE"


class InvalidDocumentUploadError(DomainError):
    code = "INVALID_DOCUMENT_UPLOAD"


class DocumentTooLargeError(DomainError):
    code = "DOCUMENT_TOO_LARGE"


class ChunkArtifactNotReadyError(DomainError):
    code = "CHUNK_ARTIFACT_NOT_READY"


class ChunkArtifactInvalidError(DomainError):
    code = "CHUNK_ARTIFACT_INVALID"


class ResourceVersionConflictError(DomainError):
    code = "RESOURCE_VERSION_CONFLICT"


@dataclass(frozen=True)
class PreparedDocumentUpload:
    original_filename: str
    content_type: str
    size_bytes: int
    sha256: str
    stream: BinaryIO


@dataclass(frozen=True)
class DocumentMutation:
    document: Document
    version: DocumentVersion
    ingestion_job: IngestionJob
    versions: VersionSnapshot


@dataclass(frozen=True)
class DocumentDeletion:
    document_id: str
    changed: bool
    cleanup_succeeded: int
    cleanup_pending: int
    versions: VersionSnapshot


@dataclass(frozen=True)
class DocumentMetadataMutation:
    document: Document
    versions: VersionSnapshot
    changed: bool = True
    reprocessing_required: bool = False


def prepare_upload_from_bytes(
    *,
    filename: str,
    content_type: str,
    content: bytes,
) -> PreparedDocumentUpload:
    return PreparedDocumentUpload(
        original_filename=filename,
        content_type=content_type,
        size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
        stream=BytesIO(content),
    )


def _normalize_filename(value: str) -> tuple[str, str]:
    normalized = value.strip().replace("\\", "/").split("/")[-1]
    if not normalized or normalized in {".", ".."} or "\x00" in normalized:
        raise InvalidDocumentUploadError("Invalid document filename")
    if len(normalized) > 255:
        raise InvalidDocumentUploadError("Document filename is too long")
    extension = PurePath(normalized).suffix.lower().lstrip(".")
    if extension not in SUPPORTED_EXTENSIONS:
        raise UnsupportedDocumentTypeError()
    return normalized, extension


def _normalize_document_name(value: str) -> str:
    normalized = value.strip().replace("\\", "/").split("/")[-1]
    if not normalized or normalized in {".", ".."} or "\x00" in normalized:
        raise InvalidDocumentUploadError("Invalid document name")
    if len(normalized) > 255:
        raise InvalidDocumentUploadError("Document name is too long")
    return normalized


def _validate_upload(
    upload: PreparedDocumentUpload,
    *,
    max_upload_bytes: int,
) -> tuple[str, str, str]:
    filename, extension = _normalize_filename(upload.original_filename)
    if upload.size_bytes <= 0:
        raise InvalidDocumentUploadError("Document is empty")
    if upload.size_bytes > max_upload_bytes:
        raise DocumentTooLargeError()
    normalized_hash = upload.sha256.strip().lower()
    if not SHA256_PATTERN.fullmatch(normalized_hash):
        raise InvalidDocumentUploadError("Invalid SHA-256 digest")
    if not upload.stream.seekable():
        raise InvalidDocumentUploadError("Document stream must be seekable")
    content_type = upload.content_type.strip() or "application/octet-stream"
    if len(content_type) > 127:
        raise InvalidDocumentUploadError("Content type is too long")
    return filename, extension, content_type


def _object_key(
    knowledge_base_id: str,
    document_id: str,
    version_id: str,
    extension: str,
) -> str:
    return f"{knowledge_base_id}/{document_id}/{version_id}.{extension}"


async def _active_knowledge_base(
    session: AsyncSession,
    knowledge_base_id: str,
    *,
    lock: bool = False,
) -> KnowledgeBase:
    statement = select(KnowledgeBase).where(KnowledgeBase.id == knowledge_base_id)
    if lock:
        statement = statement.with_for_update()
    knowledge_base = await session.scalar(statement)
    if knowledge_base is None:
        raise KnowledgeBaseNotFoundError()
    if knowledge_base.status != KnowledgeBaseStatus.ACTIVE.value:
        raise KnowledgeBaseInactiveError()
    return knowledge_base


async def _uploadable_folder(
    session: AsyncSession,
    knowledge_base_id: str,
    folder_id: str,
    *,
    lock: bool = False,
) -> Folder:
    statement = select(Folder).where(
        Folder.knowledge_base_id == knowledge_base_id,
        Folder.id == folder_id,
    )
    if lock:
        statement = statement.with_for_update()
    folder = await session.scalar(statement)
    if folder is None:
        raise FolderNotFoundError()
    if folder.status != FolderStatus.ACTIVE.value:
        raise FolderInactiveError()
    if folder.is_root:
        raise RootFolderUploadForbiddenError()
    return folder


async def _active_document(
    session: AsyncSession,
    knowledge_base_id: str,
    document_id: str,
    *,
    lock: bool = False,
) -> Document:
    statement = select(Document).where(
        Document.knowledge_base_id == knowledge_base_id,
        Document.id == document_id,
    )
    if lock:
        statement = statement.with_for_update()
    document = await session.scalar(statement)
    if document is None:
        raise DocumentNotFoundError()
    if document.status != DocumentStatus.ACTIVE.value:
        raise DocumentInactiveError()
    return document


class DocumentService:
    def __init__(
        self,
        *,
        database: Database,
        storage: ObjectStorage,
        max_upload_bytes: int,
        chunk_preview_max_bytes: int = 10 * 1024 * 1024,
        vector_store: VectorStore | None = None,
    ) -> None:
        if chunk_preview_max_bytes <= 0:
            raise ValueError("Chunk preview size limit must be positive")
        self._database = database
        self._storage = storage
        self._max_upload_bytes = max_upload_bytes
        self._chunk_preview_max_bytes = chunk_preview_max_bytes
        self._vector_store = vector_store

    async def remove_knowledge_base_objects(
        self,
        *,
        knowledge_base_id: str,
    ) -> int:
        async with self._database.session() as session:
            await _active_knowledge_base(session, knowledge_base_id)
            stored_versions = (
                await session.execute(
                    select(
                        DocumentVersion.storage_object_key,
                        DocumentVersion.parsed_storage_object_key,
                        DocumentVersion.parsed_asset_manifest,
                        DocumentVersion.chunk_storage_object_key,
                    ).where(DocumentVersion.knowledge_base_id == knowledge_base_id)
                )
            ).all()
            object_keys = tuple(
                object_key
                for raw_key, parsed_key, asset_manifest, chunk_key in stored_versions
                for object_key in (
                    raw_key,
                    parsed_key,
                    *(asset_manifest or ()),
                    chunk_key,
                )
                if object_key is not None
            )
        for object_key in object_keys:
            await self._storage.remove_object(object_key=object_key)
        if self._vector_store is not None:
            await self._vector_store.delete_knowledge_base(
                knowledge_base_id=knowledge_base_id
            )
        return len(object_keys)

    async def remove_folder_objects(
        self,
        *,
        knowledge_base_id: str,
        folder_ids: tuple[str, ...],
    ) -> int:
        if not folder_ids:
            return 0
        async with self._database.session() as session:
            await _active_knowledge_base(session, knowledge_base_id)
            rows = (
                await session.execute(
                    select(
                        DocumentVersion.document_id,
                        DocumentVersion.id,
                        DocumentVersion.storage_object_key,
                        DocumentVersion.parsed_storage_object_key,
                        DocumentVersion.parsed_asset_manifest,
                        DocumentVersion.chunk_storage_object_key,
                    )
                    .join(
                        Document,
                        and_(
                            Document.knowledge_base_id
                            == DocumentVersion.knowledge_base_id,
                            Document.id == DocumentVersion.document_id,
                        ),
                    )
                    .where(
                        Document.knowledge_base_id == knowledge_base_id,
                        Document.folder_id.in_(folder_ids),
                    )
                )
            ).all()
        object_keys = tuple(
            dict.fromkeys(
                object_key
                for _, _, raw_key, parsed_key, asset_manifest, chunk_key in rows
                for object_key in (
                    raw_key,
                    parsed_key,
                    *(asset_manifest or ()),
                    chunk_key,
                )
                if object_key is not None
            )
        )
        for object_key in object_keys:
            await self._storage.remove_object(object_key=object_key)
        if self._vector_store is not None:
            for document_id, version_id, *_ in rows:
                await self._vector_store.delete_document_version(
                    knowledge_base_id=knowledge_base_id,
                    document_id=document_id,
                    document_version_id=version_id,
                )
        return len(object_keys)

    async def get_chunk_artifact(
        self,
        *,
        knowledge_base_id: str,
        document_id: str,
    ) -> ChunkArtifact:
        async with self._database.session() as session:
            await _active_knowledge_base(session, knowledge_base_id)
            document = await _active_document(
                session,
                knowledge_base_id,
                document_id,
            )
            version = await session.scalar(
                select(DocumentVersion).where(
                    DocumentVersion.knowledge_base_id == knowledge_base_id,
                    DocumentVersion.document_id == document_id,
                    DocumentVersion.version_number
                    == document.current_version_number,
                )
            )
            if (
                version is None
                or version.ingestion_status != IngestionStatus.READY.value
                or version.chunk_storage_object_key is None
                or version.chunk_sha256 is None
                or version.chunk_schema_version is None
            ):
                raise ChunkArtifactNotReadyError()
            object_key = version.chunk_storage_object_key
            expected_digest = version.chunk_sha256
            expected_version_id = version.id
            expected_folder_id = document.folder_id

        stat = await self._storage.stat_object(object_key=object_key)
        if stat.size > self._chunk_preview_max_bytes:
            raise ChunkArtifactInvalidError("Chunk artifact exceeds preview size limit")
        destination = BytesIO()
        downloaded = await self._storage.download_object(
            object_key=object_key,
            destination=destination,
        )
        content = destination.getvalue()
        if downloaded.size != stat.size or len(content) != stat.size:
            raise ChunkArtifactInvalidError("Chunk artifact size mismatch")
        if hashlib.sha256(content).hexdigest() != expected_digest:
            raise ChunkArtifactInvalidError("Chunk artifact digest mismatch")
        try:
            artifact = ChunkArtifact.model_validate_json(content)
        except ValueError as exc:
            raise ChunkArtifactInvalidError("Chunk artifact JSON is invalid") from exc
        if (
            artifact.knowledge_base_id != knowledge_base_id
            or artifact.document_id != document_id
            or artifact.document_version_id != expected_version_id
            or artifact.folder_scope_id != expected_folder_id
        ):
            raise ChunkArtifactInvalidError("Chunk artifact scope is invalid")
        return artifact

    async def create_document(
        self,
        *,
        knowledge_base_id: str,
        folder_id: str,
        upload: PreparedDocumentUpload,
        created_by: str,
    ) -> DocumentMutation:
        filename, extension, content_type = _validate_upload(
            upload,
            max_upload_bytes=self._max_upload_bytes,
        )
        actor = created_by.strip()
        if not actor:
            raise InvalidDocumentUploadError("Created by cannot be empty")

        async with self._database.session() as session:
            await _active_knowledge_base(session, knowledge_base_id)
            await _uploadable_folder(session, knowledge_base_id, folder_id)

        document_id = new_uuid()
        version_id = new_uuid()
        object_key = _object_key(
            knowledge_base_id,
            document_id,
            version_id,
            extension,
        )
        upload.stream.seek(0)
        stored = await self._storage.put_object(
            object_key=object_key,
            data=upload.stream,
            length=upload.size_bytes,
            content_type=content_type,
            metadata={"sha256": upload.sha256.lower()},
        )

        try:
            async with self._database.session() as session:
                await _active_knowledge_base(session, knowledge_base_id, lock=True)
                await _uploadable_folder(
                    session,
                    knowledge_base_id,
                    folder_id,
                    lock=True,
                )
                existing_id = await session.scalar(
                    select(Document.id).where(
                        Document.knowledge_base_id == knowledge_base_id,
                        Document.folder_id == folder_id,
                        Document.name == filename,
                        Document.status == DocumentStatus.ACTIVE.value,
                    )
                )
                if existing_id is not None:
                    raise DocumentNameConflictError()

                document = Document(
                    id=document_id,
                    knowledge_base_id=knowledge_base_id,
                    folder_id=folder_id,
                    name=filename,
                    current_version_number=1,
                )
                version = DocumentVersion(
                    id=version_id,
                    knowledge_base_id=knowledge_base_id,
                    document_id=document_id,
                    version_number=1,
                    original_filename=filename,
                    file_extension=extension,
                    content_type=content_type,
                    size_bytes=upload.size_bytes,
                    sha256=upload.sha256.lower(),
                    storage_bucket=stored.bucket,
                    storage_object_key=stored.object_key,
                    created_by=actor,
                )
                job = IngestionJob(
                    knowledge_base_id=knowledge_base_id,
                    document_id=document_id,
                    document_version_id=version_id,
                    job_type=IngestionJobType.INGEST.value,
                )
                session.add_all([document, version, job])
                await session.flush()
                versions = await bump_knowledge_versions(
                    session,
                    knowledge_base_id,
                    content=True,
                )
            return DocumentMutation(document, version, job, versions)
        except Exception as exc:
            try:
                await self._storage.remove_object(object_key=stored.object_key)
            except Exception as cleanup_exc:
                exc.add_note(f"MinIO compensation also failed: {cleanup_exc}")
            raise

    async def create_version(
        self,
        *,
        knowledge_base_id: str,
        document_id: str,
        upload: PreparedDocumentUpload,
        created_by: str,
    ) -> DocumentMutation:
        filename, extension, content_type = _validate_upload(
            upload,
            max_upload_bytes=self._max_upload_bytes,
        )
        actor = created_by.strip()
        if not actor:
            raise InvalidDocumentUploadError("Created by cannot be empty")

        async with self._database.session() as session:
            await _active_knowledge_base(session, knowledge_base_id)
            document = await _active_document(
                session,
                knowledge_base_id,
                document_id,
            )
            await _uploadable_folder(
                session,
                knowledge_base_id,
                document.folder_id,
            )

        version_id = new_uuid()
        object_key = _object_key(
            knowledge_base_id,
            document_id,
            version_id,
            extension,
        )
        upload.stream.seek(0)
        stored = await self._storage.put_object(
            object_key=object_key,
            data=upload.stream,
            length=upload.size_bytes,
            content_type=content_type,
            metadata={"sha256": upload.sha256.lower()},
        )

        try:
            async with self._database.session() as session:
                await _active_knowledge_base(session, knowledge_base_id, lock=True)
                document = await _active_document(
                    session,
                    knowledge_base_id,
                    document_id,
                    lock=True,
                )
                await _uploadable_folder(
                    session,
                    knowledge_base_id,
                    document.folder_id,
                    lock=True,
                )
                next_version = document.current_version_number + 1
                version = DocumentVersion(
                    id=version_id,
                    knowledge_base_id=knowledge_base_id,
                    document_id=document_id,
                    version_number=next_version,
                    original_filename=filename,
                    file_extension=extension,
                    content_type=content_type,
                    size_bytes=upload.size_bytes,
                    sha256=upload.sha256.lower(),
                    storage_bucket=stored.bucket,
                    storage_object_key=stored.object_key,
                    created_by=actor,
                )
                job = IngestionJob(
                    knowledge_base_id=knowledge_base_id,
                    document_id=document_id,
                    document_version_id=version_id,
                    job_type=IngestionJobType.INGEST.value,
                )
                document.current_version_number = next_version
                document.row_version += 1
                session.add_all([version, job])
                await session.flush()
                versions = await bump_knowledge_versions(
                    session,
                    knowledge_base_id,
                    content=True,
                )
            return DocumentMutation(document, version, job, versions)
        except Exception as exc:
            try:
                await self._storage.remove_object(object_key=stored.object_key)
            except Exception as cleanup_exc:
                exc.add_note(f"MinIO compensation also failed: {cleanup_exc}")
            raise

    async def rename_document(
        self,
        *,
        knowledge_base_id: str,
        document_id: str,
        name: str,
        expected_row_version: int | None = None,
    ) -> DocumentMetadataMutation:
        normalized_name = _normalize_document_name(name)
        async with self._database.session() as session:
            await _active_knowledge_base(session, knowledge_base_id, lock=True)
            document = await _active_document(
                session,
                knowledge_base_id,
                document_id,
                lock=True,
            )
            if (
                expected_row_version is not None
                and document.row_version != expected_row_version
            ):
                raise ResourceVersionConflictError()
            if document.name == normalized_name:
                return DocumentMetadataMutation(
                    document=document,
                    versions=await get_knowledge_versions(
                        session,
                        knowledge_base_id,
                    ),
                    changed=False,
                )
            duplicate_id = await session.scalar(
                select(Document.id).where(
                    Document.knowledge_base_id == knowledge_base_id,
                    Document.folder_id == document.folder_id,
                    Document.name == normalized_name,
                    Document.status == DocumentStatus.ACTIVE.value,
                    Document.id != document.id,
                )
            )
            if duplicate_id is not None:
                raise DocumentNameConflictError()
            document.name = normalized_name
            document.row_version += 1
            versions = await bump_knowledge_versions(
                session,
                knowledge_base_id,
                content=True,
            )
            return DocumentMetadataMutation(document=document, versions=versions)

    async def move_document(
        self,
        *,
        knowledge_base_id: str,
        document_id: str,
        target_folder_id: str,
        expected_row_version: int | None = None,
    ) -> DocumentMetadataMutation:
        now = _utc_now()
        async with self._database.session() as session:
            await _active_knowledge_base(session, knowledge_base_id, lock=True)
            document = await _active_document(
                session,
                knowledge_base_id,
                document_id,
                lock=True,
            )
            if (
                expected_row_version is not None
                and document.row_version != expected_row_version
            ):
                raise ResourceVersionConflictError()
            await _uploadable_folder(
                session,
                knowledge_base_id,
                target_folder_id,
                lock=True,
            )
            if document.folder_id == target_folder_id:
                return DocumentMetadataMutation(
                    document=document,
                    versions=await get_knowledge_versions(
                        session,
                        knowledge_base_id,
                    ),
                    changed=False,
                )
            duplicate_id = await session.scalar(
                select(Document.id).where(
                    Document.knowledge_base_id == knowledge_base_id,
                    Document.folder_id == target_folder_id,
                    Document.name == document.name,
                    Document.status == DocumentStatus.ACTIVE.value,
                    Document.id != document.id,
                )
            )
            if duplicate_id is not None:
                raise DocumentNameConflictError()
            version = await session.scalar(
                select(DocumentVersion)
                .where(
                    DocumentVersion.knowledge_base_id == knowledge_base_id,
                    DocumentVersion.document_id == document_id,
                    DocumentVersion.version_number
                    == document.current_version_number,
                )
                .with_for_update()
            )
            if version is None:
                raise DocumentNotFoundError("Latest document version does not exist")

            # Scope is part of both the Chunk artifact and Qdrant payload. Clear
            # the publication pointer first, then rebuild under the new folder;
            # stale points remain fail-closed during this short transition.
            document.folder_id = target_folder_id
            document.active_version_id = None
            document.row_version += 1
            version.ingestion_status = IngestionStatus.PENDING.value
            version.indexing_status = IndexingStatus.PENDING.value
            version.error_message = None
            version.index_error_message = None
            version.row_version += 1

            ingest_job = await session.scalar(
                select(IngestionJob)
                .where(
                    IngestionJob.document_version_id == version.id,
                    IngestionJob.job_type == IngestionJobType.INGEST.value,
                )
                .with_for_update()
            )
            if ingest_job is None:
                ingest_job = IngestionJob(
                    knowledge_base_id=knowledge_base_id,
                    document_id=document_id,
                    document_version_id=version.id,
                    job_type=IngestionJobType.INGEST.value,
                )
                session.add(ingest_job)
            else:
                self._reset_job(ingest_job, now=now, status=IngestionJobStatus.PENDING)
            index_job = await session.scalar(
                select(IngestionJob)
                .where(
                    IngestionJob.document_version_id == version.id,
                    IngestionJob.job_type == IngestionJobType.INDEX.value,
                )
                .with_for_update()
            )
            if index_job is not None:
                self._reset_job(
                    index_job,
                    now=now,
                    status=IngestionJobStatus.CANCELLED,
                )
                index_job.finished_at = now

            versions = await bump_knowledge_versions(
                session,
                knowledge_base_id,
                permission=True,
                content=True,
            )
            return DocumentMetadataMutation(
                document=document,
                versions=versions,
                reprocessing_required=True,
            )

    @staticmethod
    def _reset_job(
        job: IngestionJob,
        *,
        now: datetime,
        status: IngestionJobStatus,
    ) -> None:
        job.status = status.value
        job.attempt_count = 0
        job.available_at = now
        job.claimed_by = None
        job.lease_expires_at = None
        job.started_at = None
        job.finished_at = None
        job.last_error = None
        job.row_version += 1

    async def delete_document(
        self,
        *,
        knowledge_base_id: str,
        document_id: str,
    ) -> DocumentDeletion:
        cleanup_items: list[tuple[str, tuple[str, ...]]] = []
        async with self._database.session() as session:
            await _active_knowledge_base(session, knowledge_base_id, lock=True)
            document = await session.scalar(
                select(Document)
                .where(
                    Document.knowledge_base_id == knowledge_base_id,
                    Document.id == document_id,
                )
                .with_for_update()
            )
            if document is None:
                raise DocumentNotFoundError()
            if document.status == DocumentStatus.DELETED.value:
                versions = await get_knowledge_versions(session, knowledge_base_id)
                return DocumentDeletion(document_id, False, 0, 0, versions)

            now = _utc_now()
            document.status = DocumentStatus.DELETED.value
            document.deleted_at = now
            document.active_version_id = None
            document.row_version += 1
            document_versions = list(
                (
                    await session.scalars(
                        select(DocumentVersion).where(
                            DocumentVersion.knowledge_base_id == knowledge_base_id,
                            DocumentVersion.document_id == document_id,
                        )
                    )
                ).all()
            )
            active_jobs = list(
                (
                    await session.scalars(
                        select(IngestionJob).where(
                            IngestionJob.knowledge_base_id == knowledge_base_id,
                            IngestionJob.document_id == document_id,
                            IngestionJob.job_type.in_(
                                [
                                    IngestionJobType.INGEST.value,
                                    IngestionJobType.INDEX.value,
                                ]
                            ),
                            IngestionJob.status.in_(
                                [
                                    IngestionJobStatus.PENDING.value,
                                    IngestionJobStatus.RUNNING.value,
                                ]
                            ),
                        )
                    )
                ).all()
            )
            for job in active_jobs:
                job.status = IngestionJobStatus.CANCELLED.value
                job.finished_at = now
                job.claimed_by = None
                job.lease_expires_at = None
                job.row_version += 1

            for version in document_versions:
                version.ingestion_status = IngestionStatus.DELETED.value
                version.indexing_status = IndexingStatus.DELETED.value
                version.error_message = None
                version.index_error_message = None
                version.row_version += 1
                cleanup_job = await session.scalar(
                    select(IngestionJob)
                    .where(
                        IngestionJob.document_version_id == version.id,
                        IngestionJob.job_type == IngestionJobType.DELETE.value,
                    )
                    .with_for_update()
                )
                if cleanup_job is None:
                    cleanup_job = IngestionJob(
                        knowledge_base_id=knowledge_base_id,
                        document_id=document_id,
                        document_version_id=version.id,
                        job_type=IngestionJobType.DELETE.value,
                    )
                    session.add(cleanup_job)
                elif cleanup_job.status != IngestionJobStatus.SUCCEEDED.value:
                    self._reset_job(
                        cleanup_job,
                        now=now,
                        status=IngestionJobStatus.PENDING,
                    )
                index_cleanup = await session.scalar(
                    select(IngestionJob)
                    .where(
                        IngestionJob.document_version_id == version.id,
                        IngestionJob.job_type
                        == IngestionJobType.DELETE_INDEX.value,
                    )
                    .with_for_update()
                )
                if index_cleanup is None:
                    session.add(
                        IngestionJob(
                            knowledge_base_id=knowledge_base_id,
                            document_id=document_id,
                            document_version_id=version.id,
                            job_type=IngestionJobType.DELETE_INDEX.value,
                        )
                    )
                elif index_cleanup.status in {
                    IngestionJobStatus.FAILED.value,
                    IngestionJobStatus.CANCELLED.value,
                }:
                    self._reset_job(
                        index_cleanup,
                        now=now,
                        status=IngestionJobStatus.PENDING,
                    )
                await session.flush()
                if cleanup_job.status != IngestionJobStatus.SUCCEEDED.value:
                    cleanup_items.append(
                        (
                            cleanup_job.id,
                            tuple(
                                object_key
                                for object_key in (
                                    version.storage_object_key,
                                    version.parsed_storage_object_key,
                                    *(version.parsed_asset_manifest or ()),
                                    version.chunk_storage_object_key,
                                )
                                if object_key is not None
                            ),
                        )
                    )

            versions = await bump_knowledge_versions(
                session,
                knowledge_base_id,
                content=True,
            )

        cleanup_succeeded = 0
        cleanup_pending = 0
        for job_id, object_keys in cleanup_items:
            started_at = _utc_now()
            try:
                for object_key in object_keys:
                    await self._storage.remove_object(object_key=object_key)
            except Exception as exc:
                cleanup_pending += 1
                async with self._database.session() as session:
                    job = await session.get(IngestionJob, job_id)
                    if job is not None:
                        job.status = IngestionJobStatus.FAILED.value
                        job.attempt_count += 1
                        job.started_at = started_at
                        job.finished_at = _utc_now()
                        job.last_error = str(exc)[:2000]
                        job.row_version += 1
            else:
                cleanup_succeeded += 1
                async with self._database.session() as session:
                    job = await session.get(IngestionJob, job_id)
                    if job is not None:
                        job.status = IngestionJobStatus.SUCCEEDED.value
                        job.attempt_count += 1
                        job.started_at = started_at
                        job.finished_at = _utc_now()
                        job.last_error = None
                        job.row_version += 1

        return DocumentDeletion(
            document_id=document_id,
            changed=True,
            cleanup_succeeded=cleanup_succeeded,
            cleanup_pending=cleanup_pending,
            versions=versions,
        )
