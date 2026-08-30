from dataclasses import dataclass

from sqlalchemy import and_, select

from app.core.database import Database
from app.modules.document.models import (
    Document,
    DocumentStatus,
    DocumentVersion,
    IndexingStatus,
)
from app.modules.retrieval.qdrant import VectorStore


@dataclass(frozen=True)
class IndexMismatch:
    knowledge_base_id: str
    document_id: str
    document_version_id: str
    expected_point_count: int
    actual_point_count: int


@dataclass(frozen=True)
class IndexReconciliationResult:
    scanned_count: int
    mismatch_count: int
    mismatches: tuple[IndexMismatch, ...]


class IndexReconciler:
    def __init__(self, *, database: Database, vector_store: VectorStore) -> None:
        self._database = database
        self._vector_store = vector_store

    async def run_once(self, *, limit: int = 200) -> IndexReconciliationResult:
        if limit <= 0 or limit > 2_000:
            raise ValueError("Reconciliation limit must be between 1 and 2000")
        async with self._database.session() as session:
            rows = (
                await session.execute(
                    select(Document, DocumentVersion)
                    .join(
                        DocumentVersion,
                        and_(
                            DocumentVersion.knowledge_base_id
                            == Document.knowledge_base_id,
                            DocumentVersion.document_id == Document.id,
                            DocumentVersion.id == Document.active_version_id,
                        ),
                    )
                    .where(
                        Document.status == DocumentStatus.ACTIVE.value,
                        DocumentVersion.indexing_status
                        == IndexingStatus.READY.value,
                    )
                    .order_by(Document.updated_at, Document.id)
                    .limit(limit)
                )
            ).all()
        mismatches: list[IndexMismatch] = []
        for document, version in rows:
            actual = await self._vector_store.count_document_version(
                knowledge_base_id=document.knowledge_base_id,
                document_id=document.id,
                document_version_id=version.id,
            )
            if actual != version.indexed_point_count:
                mismatches.append(
                    IndexMismatch(
                        knowledge_base_id=document.knowledge_base_id,
                        document_id=document.id,
                        document_version_id=version.id,
                        expected_point_count=version.indexed_point_count,
                        actual_point_count=actual,
                    )
                )
        return IndexReconciliationResult(
            scanned_count=len(rows),
            mismatch_count=len(mismatches),
            mismatches=tuple(mismatches),
        )
