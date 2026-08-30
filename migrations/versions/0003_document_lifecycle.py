"""Create document metadata, versions, and ingestion jobs.

Revision ID: 0003_document_lifecycle
Revises: 0002_permission_schema
Create Date: 2026-08-27
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "0003_document_lifecycle"
down_revision: str | Sequence[str] | None = "0002_permission_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "documents",
        sa.Column("knowledge_base_id", sa.String(length=36), nullable=False),
        sa.Column("folder_id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("status", sa.String(length=7), server_default="ACTIVE", nullable=False),
        sa.Column(
            "current_version_number",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("row_version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.CheckConstraint(
            "current_version_number >= 0",
            name=op.f("ck_documents_current_version_number_non_negative"),
        ),
        sa.CheckConstraint(
            "row_version > 0",
            name=op.f("ck_documents_row_version_positive"),
        ),
        sa.CheckConstraint(
            "status IN ('ACTIVE', 'DELETED')",
            name=op.f("ck_documents_document_status"),
        ),
        sa.ForeignKeyConstraint(
            ["knowledge_base_id", "folder_id"],
            ["folders.knowledge_base_id", "folders.id"],
            name="fk_documents_folder",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_documents")),
        sa.UniqueConstraint(
            "knowledge_base_id",
            "id",
            name="uq_documents_knowledge_base_id_id",
        ),
    )
    op.create_index(
        "ix_documents_knowledge_base_folder_status",
        "documents",
        ["knowledge_base_id", "folder_id", "status"],
    )

    op.create_table(
        "document_versions",
        sa.Column("knowledge_base_id", sa.String(length=36), nullable=False),
        sa.Column("document_id", sa.String(length=36), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column("original_filename", sa.String(length=255), nullable=False),
        sa.Column("file_extension", sa.String(length=32), nullable=True),
        sa.Column("content_type", sa.String(length=127), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("storage_bucket", sa.String(length=63), nullable=False),
        sa.Column("storage_object_key", sa.String(length=512), nullable=False),
        sa.Column(
            "ingestion_status",
            sa.String(length=10),
            server_default="PENDING",
            nullable=False,
        ),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_by", sa.String(length=100), nullable=False),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("row_version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.CheckConstraint(
            "ingestion_status IN "
            "('PENDING', 'PROCESSING', 'READY', 'FAILED', 'DELETED')",
            name=op.f("ck_document_versions_ingestion_status"),
        ),
        sa.CheckConstraint(
            "row_version > 0",
            name=op.f("ck_document_versions_row_version_positive"),
        ),
        sa.CheckConstraint(
            "CHAR_LENGTH(sha256) = 64",
            name=op.f("ck_document_versions_sha256_length"),
        ),
        sa.CheckConstraint(
            "size_bytes >= 0",
            name=op.f("ck_document_versions_size_bytes_non_negative"),
        ),
        sa.CheckConstraint(
            "version_number > 0",
            name=op.f("ck_document_versions_version_number_positive"),
        ),
        sa.ForeignKeyConstraint(
            ["knowledge_base_id", "document_id"],
            ["documents.knowledge_base_id", "documents.id"],
            name="fk_document_versions_document",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_document_versions")),
        sa.UniqueConstraint(
            "knowledge_base_id",
            "document_id",
            "version_number",
            name="uq_document_versions_number",
        ),
        sa.UniqueConstraint(
            "knowledge_base_id",
            "document_id",
            "id",
            name="uq_document_versions_scope_id",
        ),
        sa.UniqueConstraint(
            "storage_bucket",
            "storage_object_key",
            name="uq_document_versions_storage_object",
        ),
    )
    op.create_index(
        "ix_document_versions_knowledge_base_status",
        "document_versions",
        ["knowledge_base_id", "ingestion_status"],
    )

    op.create_table(
        "ingestion_jobs",
        sa.Column("knowledge_base_id", sa.String(length=36), nullable=False),
        sa.Column("document_id", sa.String(length=36), nullable=False),
        sa.Column("document_version_id", sa.String(length=36), nullable=False),
        sa.Column("job_type", sa.String(length=8), nullable=False),
        sa.Column("status", sa.String(length=9), server_default="PENDING", nullable=False),
        sa.Column("attempt_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("max_attempts", sa.Integer(), server_default=sa.text("3"), nullable=False),
        sa.Column("available_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("row_version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.CheckConstraint(
            "attempt_count >= 0",
            name=op.f("ck_ingestion_jobs_attempt_count_non_negative"),
        ),
        sa.CheckConstraint(
            "attempt_count <= max_attempts",
            name=op.f("ck_ingestion_jobs_attempt_count_within_limit"),
        ),
        sa.CheckConstraint(
            "job_type IN ('INGEST', 'DELETE')",
            name=op.f("ck_ingestion_jobs_ingestion_job_type"),
        ),
        sa.CheckConstraint(
            "max_attempts > 0",
            name=op.f("ck_ingestion_jobs_max_attempts_positive"),
        ),
        sa.CheckConstraint(
            "row_version > 0",
            name=op.f("ck_ingestion_jobs_row_version_positive"),
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'RUNNING', 'SUCCEEDED', 'FAILED', 'CANCELLED')",
            name=op.f("ck_ingestion_jobs_ingestion_job_status"),
        ),
        sa.ForeignKeyConstraint(
            ["knowledge_base_id", "document_id", "document_version_id"],
            [
                "document_versions.knowledge_base_id",
                "document_versions.document_id",
                "document_versions.id",
            ],
            name="fk_ingestion_jobs_document_version",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ingestion_jobs")),
        sa.UniqueConstraint(
            "knowledge_base_id",
            "document_id",
            "document_version_id",
            "job_type",
            name="uq_ingestion_jobs_version_type",
        ),
    )
    op.create_index(
        "ix_ingestion_jobs_status_available",
        "ingestion_jobs",
        ["status", "available_at"],
    )


def downgrade() -> None:
    op.drop_table("ingestion_jobs")
    op.drop_table("document_versions")
    op.drop_table("documents")
