import asyncio
import os
from io import BytesIO
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.core.database import Database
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
from app.modules.document.service import (
    DocumentNameConflictError,
    DocumentService,
    ResourceVersionConflictError,
    RootFolderUploadForbiddenError,
    prepare_upload_from_bytes,
)
from app.modules.document.storage import ObjectStorageUnavailableError, StoredObject
from app.modules.knowledge.models import KnowledgeBase
from app.modules.knowledge.service import (
    FolderNotEmptyError,
    create_folder,
    create_knowledge_base,
    delete_folder,
    delete_knowledge_base,
    rename_folder,
)


pytestmark = pytest.mark.integration


class FakeObjectStorage:
    bucket = "test-documents"

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.remove_calls: list[str] = []
        self.fail_remove = False

    async def initialize(self) -> None:
        return None

    async def ping(self) -> None:
        return None

    async def put_object(
        self,
        *,
        object_key: str,
        data: BytesIO,
        length: int,
        content_type: str,
        metadata: dict[str, str] | None = None,
    ) -> StoredObject:
        self.objects[object_key] = data.read(length)
        return StoredObject(self.bucket, object_key, "etag", None)

    async def remove_object(self, *, object_key: str) -> None:
        self.remove_calls.append(object_key)
        if self.fail_remove:
            raise ObjectStorageUnavailableError("simulated cleanup failure")
        self.objects.pop(object_key, None)


def require_database() -> None:
    if os.getenv("RAG_RUN_DB_TESTS") != "1":
        pytest.skip("set RAG_RUN_DB_TESTS=1 to run MySQL integration tests")


async def create_tree(database: Database) -> tuple[str, str, str]:
    marker = str(uuid4())
    async with database.session() as session:
        creation = await create_knowledge_base(
            session,
            name=f"Document service {marker}",
        )
        child = await create_folder(
            session,
            knowledge_base_id=creation.knowledge_base.id,
            parent_id=creation.root_folder.id,
            name="研发",
        )
        return (
            creation.knowledge_base.id,
            creation.root_folder.id,
            child.folder.id,
        )


async def cleanup_tree(database: Database, knowledge_base_id: str) -> None:
    async with database.session() as session:
        existing = await session.get(KnowledgeBase, knowledge_base_id)
        if existing is not None:
            await delete_knowledge_base(
                session,
                knowledge_base_id=knowledge_base_id,
            )


def test_document_create_version_delete_lifecycle_is_atomic_and_versioned():
    require_database()

    async def scenario() -> None:
        settings = Settings()
        database = Database(settings)
        storage = FakeObjectStorage()
        knowledge_base_id, _, folder_id = await create_tree(database)
        service = DocumentService(
            database=database,
            storage=storage,
            max_upload_bytes=settings.document_max_upload_bytes,
        )
        try:
            created = await service.create_document(
                knowledge_base_id=knowledge_base_id,
                folder_id=folder_id,
                upload=prepare_upload_from_bytes(
                    filename="研发手册.pdf",
                    content_type="application/pdf",
                    content=b"version one",
                ),
                created_by="integration-test",
            )
            assert created.version.version_number == 1
            assert created.versions.content_version == 3
            assert len(storage.objects) == 1

            updated = await service.create_version(
                knowledge_base_id=knowledge_base_id,
                document_id=created.document.id,
                upload=prepare_upload_from_bytes(
                    filename="研发手册-v2.pdf",
                    content_type="application/pdf",
                    content=b"version two",
                ),
                created_by="integration-test",
            )
            assert updated.version.version_number == 2
            assert updated.document.current_version_number == 2
            assert updated.versions.content_version == 4
            assert len(storage.objects) == 2

            deleted = await service.delete_document(
                knowledge_base_id=knowledge_base_id,
                document_id=created.document.id,
            )
            assert deleted.changed is True
            assert deleted.cleanup_succeeded == 2
            assert deleted.cleanup_pending == 0
            assert deleted.versions.content_version == 5
            assert storage.objects == {}

            async with database.session() as session:
                document = await session.get(Document, created.document.id)
                assert document is not None
                assert document.status == DocumentStatus.DELETED.value
                versions = list(
                    (
                        await session.scalars(
                            select(DocumentVersion).where(
                                DocumentVersion.document_id == created.document.id,
                            )
                        )
                    ).all()
                )
                assert len(versions) == 2
                assert {
                    version.ingestion_status for version in versions
                } == {IngestionStatus.DELETED.value}
                assert {
                    version.indexing_status for version in versions
                } == {IndexingStatus.DELETED.value}
                jobs = list(
                    (
                        await session.scalars(
                            select(IngestionJob).where(
                                IngestionJob.document_id == created.document.id,
                            )
                        )
                    ).all()
                )
                assert len(jobs) == 6
                assert {
                    job.status
                    for job in jobs
                    if job.job_type == IngestionJobType.INGEST.value
                } == {IngestionJobStatus.CANCELLED.value}
                assert {
                    job.status
                    for job in jobs
                    if job.job_type == IngestionJobType.DELETE.value
                } == {IngestionJobStatus.SUCCEEDED.value}
                assert {
                    job.status
                    for job in jobs
                    if job.job_type == IngestionJobType.DELETE_INDEX.value
                } == {IngestionJobStatus.PENDING.value}

            repeated = await service.delete_document(
                knowledge_base_id=knowledge_base_id,
                document_id=created.document.id,
            )
            assert repeated.changed is False
            assert repeated.versions.content_version == 5
        finally:
            await cleanup_tree(database, knowledge_base_id)
            await database.dispose()

    asyncio.run(scenario())


def test_folder_and_document_metadata_lifecycle_reprocesses_moved_document_fail_closed():
    require_database()

    async def scenario() -> None:
        settings = Settings()
        database = Database(settings)
        storage = FakeObjectStorage()
        knowledge_base_id = None
        try:
            async with database.session() as session:
                creation = await create_knowledge_base(
                    session,
                    name=f"Metadata lifecycle {uuid4()}",
                )
                knowledge_base_id = creation.knowledge_base.id
                source = await create_folder(
                    session,
                    knowledge_base_id=knowledge_base_id,
                    parent_id=creation.root_folder.id,
                    name="来源目录",
                )
                target = await create_folder(
                    session,
                    knowledge_base_id=knowledge_base_id,
                    parent_id=creation.root_folder.id,
                    name="目标目录",
                )
                child = await create_folder(
                    session,
                    knowledge_base_id=knowledge_base_id,
                    parent_id=source.folder.id,
                    name="子目录",
                )
                renamed = await rename_folder(
                    session,
                    knowledge_base_id=knowledge_base_id,
                    folder_id=target.folder.id,
                    name="目标目录（新）",
                )
                assert renamed.folder.name == "目标目录（新）"
                source_id = source.folder.id
                target_id = target.folder.id
                child_id = child.folder.id

            service = DocumentService(
                database=database,
                storage=storage,
                max_upload_bytes=settings.document_max_upload_bytes,
            )
            created = await service.create_document(
                knowledge_base_id=knowledge_base_id,
                folder_id=source_id,
                upload=prepare_upload_from_bytes(
                    filename="移动前.md",
                    content_type="text/markdown",
                    content=b"permission scope",
                ),
                created_by="integration-test",
            )
            renamed_document = await service.rename_document(
                knowledge_base_id=knowledge_base_id,
                document_id=created.document.id,
                name="移动后.md",
                expected_row_version=created.document.row_version,
            )
            assert renamed_document.document.name == "移动后.md"
            with pytest.raises(ResourceVersionConflictError):
                await service.rename_document(
                    knowledge_base_id=knowledge_base_id,
                    document_id=created.document.id,
                    name="过期写入.md",
                    expected_row_version=created.document.row_version,
                )

            async with database.session() as session:
                document = await session.get(Document, created.document.id)
                version = await session.get(DocumentVersion, created.version.id)
                assert document is not None and version is not None
                version.ingestion_status = IngestionStatus.READY.value
                version.indexing_status = IndexingStatus.READY.value
                document.active_version_id = version.id
                current_row_version = document.row_version

            moved = await service.move_document(
                knowledge_base_id=knowledge_base_id,
                document_id=created.document.id,
                target_folder_id=target_id,
                expected_row_version=current_row_version,
            )
            assert moved.document.folder_id == target_id
            assert moved.document.active_version_id is None
            assert moved.reprocessing_required is True
            async with database.session() as session:
                version = await session.get(DocumentVersion, created.version.id)
                assert version is not None
                assert version.ingestion_status == IngestionStatus.PENDING.value
                assert version.indexing_status == IndexingStatus.PENDING.value
                ingest = await session.scalar(
                    select(IngestionJob).where(
                        IngestionJob.document_version_id == version.id,
                        IngestionJob.job_type == IngestionJobType.INGEST.value,
                    )
                )
                assert ingest is not None
                assert ingest.status == IngestionJobStatus.PENDING.value

            async with database.session() as session:
                with pytest.raises(FolderNotEmptyError):
                    await delete_folder(
                        session,
                        knowledge_base_id=knowledge_base_id,
                        folder_id=source_id,
                        recursive=False,
                    )
            async with database.session() as session:
                deleted = await delete_folder(
                    session,
                    knowledge_base_id=knowledge_base_id,
                    folder_id=source_id,
                    recursive=True,
                )
                assert deleted.folder_ids == (child_id, source_id)
                assert deleted.deleted_folder_count == 2
        finally:
            if knowledge_base_id is not None:
                await cleanup_tree(database, knowledge_base_id)
            await database.dispose()

    asyncio.run(scenario())


def test_duplicate_active_filename_removes_compensating_minio_object():
    require_database()

    async def scenario() -> None:
        settings = Settings()
        database = Database(settings)
        storage = FakeObjectStorage()
        knowledge_base_id, _, folder_id = await create_tree(database)
        service = DocumentService(
            database=database,
            storage=storage,
            max_upload_bytes=settings.document_max_upload_bytes,
        )
        upload = lambda content: prepare_upload_from_bytes(
            filename="同名文档.docx",
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            content=content,
        )
        try:
            created = await service.create_document(
                knowledge_base_id=knowledge_base_id,
                folder_id=folder_id,
                upload=upload(b"first"),
                created_by="integration-test",
            )

            with pytest.raises(DocumentNameConflictError):
                await service.create_document(
                    knowledge_base_id=knowledge_base_id,
                    folder_id=folder_id,
                    upload=upload(b"second"),
                    created_by="integration-test",
                )

            assert len(storage.objects) == 1
            assert len(storage.remove_calls) == 1
            await service.delete_document(
                knowledge_base_id=knowledge_base_id,
                document_id=created.document.id,
            )
        finally:
            await cleanup_tree(database, knowledge_base_id)
            await database.dispose()

    asyncio.run(scenario())


def test_delete_remains_effective_when_minio_cleanup_fails():
    require_database()

    async def scenario() -> None:
        settings = Settings()
        database = Database(settings)
        storage = FakeObjectStorage()
        knowledge_base_id, _, folder_id = await create_tree(database)
        service = DocumentService(
            database=database,
            storage=storage,
            max_upload_bytes=settings.document_max_upload_bytes,
        )
        try:
            created = await service.create_document(
                knowledge_base_id=knowledge_base_id,
                folder_id=folder_id,
                upload=prepare_upload_from_bytes(
                    filename="清理失败.md",
                    content_type="text/markdown",
                    content=b"cleanup failure",
                ),
                created_by="integration-test",
            )
            storage.fail_remove = True

            deleted = await service.delete_document(
                knowledge_base_id=knowledge_base_id,
                document_id=created.document.id,
            )

            assert deleted.changed is True
            assert deleted.cleanup_succeeded == 0
            assert deleted.cleanup_pending == 1
            assert storage.objects
            async with database.session() as session:
                document = await session.get(Document, created.document.id)
                assert document is not None
                assert document.status == DocumentStatus.DELETED.value
                cleanup_job = await session.scalar(
                    select(IngestionJob).where(
                        IngestionJob.document_id == created.document.id,
                        IngestionJob.job_type == IngestionJobType.DELETE.value,
                    )
                )
                assert cleanup_job is not None
                assert cleanup_job.status == IngestionJobStatus.FAILED.value
                assert cleanup_job.attempt_count == 1
        finally:
            await cleanup_tree(database, knowledge_base_id)
            await database.dispose()

    asyncio.run(scenario())


def test_root_folder_upload_is_rejected_before_object_storage_write():
    require_database()

    async def scenario() -> None:
        settings = Settings()
        database = Database(settings)
        storage = FakeObjectStorage()
        knowledge_base_id, root_id, _ = await create_tree(database)
        service = DocumentService(
            database=database,
            storage=storage,
            max_upload_bytes=settings.document_max_upload_bytes,
        )
        try:
            with pytest.raises(RootFolderUploadForbiddenError):
                await service.create_document(
                    knowledge_base_id=knowledge_base_id,
                    folder_id=root_id,
                    upload=prepare_upload_from_bytes(
                        filename="root.pdf",
                        content_type="application/pdf",
                        content=b"root",
                    ),
                    created_by="integration-test",
                )
            assert storage.objects == {}
        finally:
            await cleanup_tree(database, knowledge_base_id)
            await database.dispose()

    asyncio.run(scenario())
