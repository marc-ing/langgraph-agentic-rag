from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKeyConstraint,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.models import (
    Base,
    RowVersionMixin,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
)


class DocumentStatus(StrEnum):
    ACTIVE = "ACTIVE"
    DELETED = "DELETED"


class IngestionStatus(StrEnum):
    PENDING = "PENDING"
    PROCESSING = "PROCESSING"
    READY = "READY"
    FAILED = "FAILED"
    DELETED = "DELETED"


class IndexingStatus(StrEnum):
    PENDING = "PENDING"
    PROCESSING = "PROCESSING"
    READY = "READY"
    FAILED = "FAILED"
    DELETED = "DELETED"


class IngestionJobType(StrEnum):
    INGEST = "INGEST"
    DELETE = "DELETE"
    INDEX = "INDEX"
    DELETE_INDEX = "DELETE_INDEX"


class IngestionJobStatus(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class Document(UUIDPrimaryKeyMixin, RowVersionMixin, TimestampMixin, Base):
    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint(
            "knowledge_base_id",
            "id",
            name="uq_documents_knowledge_base_id_id",
        ),
        ForeignKeyConstraint(
            ["knowledge_base_id", "folder_id"],
            ["folders.knowledge_base_id", "folders.id"],
            name="fk_documents_folder",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["knowledge_base_id", "id", "active_version_id"],
            [
                "document_versions.knowledge_base_id",
                "document_versions.document_id",
                "document_versions.id",
            ],
            name="fk_documents_active_version",
            ondelete="RESTRICT",
            use_alter=True,
        ),
        CheckConstraint(
            "current_version_number >= 0",
            name="current_version_number_non_negative",
        ),
        CheckConstraint("row_version > 0", name="row_version_positive"),
        CheckConstraint(
            "status IN ('ACTIVE', 'DELETED')",
            name="document_status",
        ),
        Index(
            "ix_documents_knowledge_base_folder_status",
            "knowledge_base_id",
            "folder_id",
            "status",
        ),
        Index("ix_documents_active_version_id", "active_version_id"),
    )

    knowledge_base_id: Mapped[str] = mapped_column(String(36), nullable=False)
    folder_id: Mapped[str] = mapped_column(String(36), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(
        String(7),
        nullable=False,
        default=DocumentStatus.ACTIVE.value,
        server_default=DocumentStatus.ACTIVE.value,
    )
    current_version_number: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    active_version_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(nullable=True)


class DocumentVersion(UUIDPrimaryKeyMixin, RowVersionMixin, TimestampMixin, Base):
    __tablename__ = "document_versions"
    __table_args__ = (
        UniqueConstraint(
            "knowledge_base_id",
            "document_id",
            "id",
            name="uq_document_versions_scope_id",
        ),
        UniqueConstraint(
            "knowledge_base_id",
            "document_id",
            "version_number",
            name="uq_document_versions_number",
        ),
        UniqueConstraint(
            "storage_bucket",
            "storage_object_key",
            name="uq_document_versions_storage_object",
        ),
        ForeignKeyConstraint(
            ["knowledge_base_id", "document_id"],
            ["documents.knowledge_base_id", "documents.id"],
            name="fk_document_versions_document",
            ondelete="CASCADE",
        ),
        CheckConstraint("version_number > 0", name="version_number_positive"),
        CheckConstraint("size_bytes >= 0", name="size_bytes_non_negative"),
        CheckConstraint(
            "CHAR_LENGTH(sha256) = 64",
            name="sha256_length",
        ),
        CheckConstraint(
            "parsed_sha256 IS NULL OR CHAR_LENGTH(parsed_sha256) = 64",
            name="parsed_sha256_length",
        ),
        CheckConstraint(
            "normalized_schema_version IS NULL OR normalized_schema_version > 0",
            name="normalized_schema_version_positive",
        ),
        CheckConstraint(
            "chunk_schema_version IS NULL OR chunk_schema_version > 0",
            name="chunk_schema_version_positive",
        ),
        CheckConstraint(
            "chunk_sha256 IS NULL OR CHAR_LENGTH(chunk_sha256) = 64",
            name="chunk_sha256_length",
        ),
        CheckConstraint(
            "chunk_count >= 0",
            name="chunk_count_non_negative",
        ),
        CheckConstraint(
            "pending_ocr_count >= 0",
            name="pending_ocr_count_non_negative",
        ),
        CheckConstraint(
            "completed_ocr_count >= 0",
            name="completed_ocr_count_non_negative",
        ),
        CheckConstraint(
            "completed_ocr_count = 0 OR ocr_provider IS NOT NULL",
            name="completed_ocr_requires_provider",
        ),
        CheckConstraint("row_version > 0", name="row_version_positive"),
        CheckConstraint(
            "ingestion_status IN "
            "('PENDING', 'PROCESSING', 'READY', 'FAILED', 'DELETED')",
            name="ingestion_status",
        ),
        CheckConstraint(
            "indexing_status IN "
            "('PENDING', 'PROCESSING', 'READY', 'FAILED', 'DELETED')",
            name="indexing_status",
        ),
        CheckConstraint(
            "embedding_dimension IS NULL OR embedding_dimension > 0",
            name="embedding_dimension_positive",
        ),
        CheckConstraint(
            "indexed_point_count >= 0",
            name="indexed_point_count_non_negative",
        ),
        Index(
            "ix_document_versions_knowledge_base_status",
            "knowledge_base_id",
            "ingestion_status",
        ),
        Index(
            "ix_document_versions_knowledge_base_indexing_status",
            "knowledge_base_id",
            "indexing_status",
        ),
    )

    knowledge_base_id: Mapped[str] = mapped_column(String(36), nullable=False)
    document_id: Mapped[str] = mapped_column(String(36), nullable=False)
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    file_extension: Mapped[str | None] = mapped_column(String(32), nullable=True)
    content_type: Mapped[str] = mapped_column(String(127), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_bucket: Mapped[str] = mapped_column(String(63), nullable=False)
    storage_object_key: Mapped[str] = mapped_column(String(512), nullable=False)
    ingestion_status: Mapped[str] = mapped_column(
        String(10),
        nullable=False,
        default=IngestionStatus.PENDING.value,
        server_default=IngestionStatus.PENDING.value,
    )
    indexing_status: Mapped[str] = mapped_column(
        String(10),
        nullable=False,
        default=IndexingStatus.PENDING.value,
        server_default=IndexingStatus.PENDING.value,
    )
    parser_tool: Mapped[str | None] = mapped_column(String(32), nullable=True)
    normalized_schema_version: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )
    parsed_storage_bucket: Mapped[str | None] = mapped_column(
        String(63),
        nullable=True,
    )
    parsed_storage_object_key: Mapped[str | None] = mapped_column(
        String(512),
        nullable=True,
    )
    parsed_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    parsed_asset_manifest: Mapped[list[str] | None] = mapped_column(
        JSON,
        nullable=True,
    )
    chunk_schema_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    chunk_storage_bucket: Mapped[str | None] = mapped_column(
        String(63),
        nullable=True,
    )
    chunk_storage_object_key: Mapped[str | None] = mapped_column(
        String(512),
        nullable=True,
    )
    chunk_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    chunk_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    chunked_at: Mapped[datetime | None] = mapped_column(nullable=True)
    embedding_provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    embedding_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    embedding_dimension: Mapped[int | None] = mapped_column(Integer, nullable=True)
    index_revision: Mapped[str | None] = mapped_column(String(128), nullable=True)
    indexed_point_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    indexed_at: Mapped[datetime | None] = mapped_column(nullable=True)
    index_error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    pending_ocr_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    completed_ocr_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    ocr_provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ocr_completed_at: Mapped[datetime | None] = mapped_column(nullable=True)
    parsed_at: Mapped[datetime | None] = mapped_column(nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[str] = mapped_column(String(100), nullable=False)


class IngestionJob(UUIDPrimaryKeyMixin, RowVersionMixin, TimestampMixin, Base):
    __tablename__ = "ingestion_jobs"
    __table_args__ = (
        UniqueConstraint(
            "knowledge_base_id",
            "document_id",
            "document_version_id",
            "job_type",
            name="uq_ingestion_jobs_version_type",
        ),
        ForeignKeyConstraint(
            ["knowledge_base_id", "document_id", "document_version_id"],
            [
                "document_versions.knowledge_base_id",
                "document_versions.document_id",
                "document_versions.id",
            ],
            name="fk_ingestion_jobs_document_version",
            ondelete="CASCADE",
        ),
        CheckConstraint("attempt_count >= 0", name="attempt_count_non_negative"),
        CheckConstraint("max_attempts > 0", name="max_attempts_positive"),
        CheckConstraint(
            "attempt_count <= max_attempts",
            name="attempt_count_within_limit",
        ),
        CheckConstraint("row_version > 0", name="row_version_positive"),
        CheckConstraint(
            "job_type IN ('INGEST', 'DELETE', 'INDEX', 'DELETE_INDEX')",
            name="ingestion_job_type",
        ),
        CheckConstraint(
            "status IN ('PENDING', 'RUNNING', 'SUCCEEDED', 'FAILED', 'CANCELLED')",
            name="ingestion_job_status",
        ),
        Index("ix_ingestion_jobs_status_available", "status", "available_at"),
        Index(
            "ix_ingestion_jobs_status_lease",
            "status",
            "lease_expires_at",
        ),
    )

    knowledge_base_id: Mapped[str] = mapped_column(String(36), nullable=False)
    document_id: Mapped[str] = mapped_column(String(36), nullable=False)
    document_version_id: Mapped[str] = mapped_column(String(36), nullable=False)
    job_type: Mapped[str] = mapped_column(String(12), nullable=False)
    status: Mapped[str] = mapped_column(
        String(9),
        nullable=False,
        default=IngestionJobStatus.PENDING.value,
        server_default=IngestionJobStatus.PENDING.value,
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    max_attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=3,
        server_default=text("3"),
    )
    available_at: Mapped[datetime] = mapped_column(
        nullable=False,
        server_default=func.current_timestamp(),
    )
    claimed_by: Mapped[str | None] = mapped_column(String(100), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
