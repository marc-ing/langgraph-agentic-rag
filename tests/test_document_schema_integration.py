import asyncio
import os
from uuid import uuid4

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings
from app.core.database import Database
from app.modules.document.models import Document, DocumentVersion, IngestionJob
from app.modules.knowledge.models import Folder, FolderClosure, KnowledgeBase


pytestmark = pytest.mark.integration


def require_database() -> None:
    if os.getenv("RAG_RUN_DB_TESTS") != "1":
        pytest.skip("set RAG_RUN_DB_TESTS=1 to run MySQL integration tests")


def new_id() -> str:
    return str(uuid4())


def version_for(
    *,
    knowledge_base_id: str,
    document_id: str,
    version_id: str,
) -> DocumentVersion:
    return DocumentVersion(
        id=version_id,
        knowledge_base_id=knowledge_base_id,
        document_id=document_id,
        version_number=1,
        original_filename="handbook.pdf",
        file_extension="pdf",
        content_type="application/pdf",
        size_bytes=1024,
        sha256="a" * 64,
        storage_bucket="rag-documents",
        storage_object_key=f"{knowledge_base_id}/{document_id}/{version_id}",
        created_by="integration-test",
    )


def test_document_cannot_reference_folder_in_another_knowledge_base():
    require_database()

    async def scenario() -> None:
        database = Database(Settings())
        async with database.session_factory() as session:
            first_kb_id = new_id()
            second_kb_id = new_id()
            first_root_id = new_id()
            session.add_all(
                [
                    KnowledgeBase(id=first_kb_id, name=f"KB-{first_kb_id}"),
                    KnowledgeBase(id=second_kb_id, name=f"KB-{second_kb_id}"),
                ]
            )
            await session.flush()
            session.add(
                Folder(
                    id=first_root_id,
                    knowledge_base_id=first_kb_id,
                    parent_id=None,
                    name="Root",
                    is_root=True,
                )
            )
            await session.flush()
            session.add(
                Document(
                    knowledge_base_id=second_kb_id,
                    folder_id=first_root_id,
                    name="cross-tenant.pdf",
                )
            )

            with pytest.raises(IntegrityError):
                await session.flush()
            await session.rollback()

        await database.dispose()

    asyncio.run(scenario())


def test_ingestion_job_cannot_reference_version_of_another_document():
    require_database()

    async def scenario() -> None:
        database = Database(Settings())
        async with database.session_factory() as session:
            kb_id = new_id()
            root_id = new_id()
            first_document_id = new_id()
            second_document_id = new_id()
            version_id = new_id()
            session.add(KnowledgeBase(id=kb_id, name=f"KB-{kb_id}"))
            await session.flush()
            session.add(
                Folder(
                    id=root_id,
                    knowledge_base_id=kb_id,
                    parent_id=None,
                    name="Root",
                    is_root=True,
                )
            )
            await session.flush()
            session.add_all(
                [
                    Document(
                        id=first_document_id,
                        knowledge_base_id=kb_id,
                        folder_id=root_id,
                        name="first.pdf",
                    ),
                    Document(
                        id=second_document_id,
                        knowledge_base_id=kb_id,
                        folder_id=root_id,
                        name="second.pdf",
                    ),
                ]
            )
            await session.flush()
            session.add(
                version_for(
                    knowledge_base_id=kb_id,
                    document_id=first_document_id,
                    version_id=version_id,
                )
            )
            await session.flush()
            session.add(
                IngestionJob(
                    knowledge_base_id=kb_id,
                    document_id=second_document_id,
                    document_version_id=version_id,
                    job_type="INGEST",
                )
            )

            with pytest.raises(IntegrityError):
                await session.flush()
            await session.rollback()

        await database.dispose()

    asyncio.run(scenario())


def test_folder_deletion_cascades_document_versions_and_jobs():
    require_database()

    async def scenario() -> None:
        database = Database(Settings())
        async with database.session_factory() as session:
            kb_id = new_id()
            root_id = new_id()
            document_id = new_id()
            version_id = new_id()
            session.add(KnowledgeBase(id=kb_id, name=f"KB-{kb_id}"))
            await session.flush()
            session.add(
                Folder(
                    id=root_id,
                    knowledge_base_id=kb_id,
                    parent_id=None,
                    name="Root",
                    is_root=True,
                )
            )
            await session.flush()
            knowledge_base = await session.get(KnowledgeBase, kb_id)
            assert knowledge_base is not None
            knowledge_base.root_folder_id = root_id
            session.add(
                FolderClosure(
                    knowledge_base_id=kb_id,
                    ancestor_id=root_id,
                    descendant_id=root_id,
                    depth=0,
                )
            )
            session.add(
                Document(
                    id=document_id,
                    knowledge_base_id=kb_id,
                    folder_id=root_id,
                    name="handbook.pdf",
                    current_version_number=1,
                )
            )
            await session.flush()
            session.add(
                version_for(
                    knowledge_base_id=kb_id,
                    document_id=document_id,
                    version_id=version_id,
                )
            )
            await session.flush()
            session.add(
                IngestionJob(
                    knowledge_base_id=kb_id,
                    document_id=document_id,
                    document_version_id=version_id,
                    job_type="INGEST",
                )
            )
            await session.flush()

            knowledge_base.root_folder_id = None
            await session.flush()
            await session.execute(
                delete(FolderClosure).where(
                    FolderClosure.knowledge_base_id == kb_id,
                )
            )
            await session.execute(delete(Folder).where(Folder.id == root_id))
            await session.flush()

            for model in (Document, DocumentVersion, IngestionJob):
                count = await session.scalar(
                    select(func.count())
                    .select_from(model)
                    .where(model.knowledge_base_id == kb_id)
                )
                assert count == 0
            await session.rollback()

        await database.dispose()

    asyncio.run(scenario())
