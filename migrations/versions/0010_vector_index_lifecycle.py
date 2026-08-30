"""Add permission-aware vector index lifecycle metadata.

Revision ID: 0010_vector_index_lifecycle
Revises: 0009_chunk_artifacts
Create Date: 2026-08-28
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "0010_vector_index_lifecycle"
down_revision: str | Sequence[str] | None = "0009_chunk_artifacts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "document_versions",
        sa.Column(
            "indexing_status",
            sa.String(length=10),
            server_default="PENDING",
            nullable=False,
        ),
    )
    op.add_column(
        "document_versions",
        sa.Column("embedding_provider", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "document_versions",
        sa.Column("embedding_model", sa.String(length=128), nullable=True),
    )
    op.add_column(
        "document_versions",
        sa.Column("embedding_dimension", sa.Integer(), nullable=True),
    )
    op.add_column(
        "document_versions",
        sa.Column("index_revision", sa.String(length=128), nullable=True),
    )
    op.add_column(
        "document_versions",
        sa.Column(
            "indexed_point_count",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
    )
    op.add_column(
        "document_versions",
        sa.Column("indexed_at", sa.DateTime(), nullable=True),
    )
    op.add_column(
        "document_versions",
        sa.Column("index_error_message", sa.Text(), nullable=True),
    )
    op.create_check_constraint(
        op.f("ck_document_versions_indexing_status"),
        "document_versions",
        "indexing_status IN ('PENDING', 'PROCESSING', 'READY', 'FAILED', 'DELETED')",
    )
    op.create_check_constraint(
        op.f("ck_document_versions_embedding_dimension_positive"),
        "document_versions",
        "embedding_dimension IS NULL OR embedding_dimension > 0",
    )
    op.create_check_constraint(
        op.f("ck_document_versions_indexed_point_count_non_negative"),
        "document_versions",
        "indexed_point_count >= 0",
    )
    op.create_index(
        "ix_document_versions_knowledge_base_indexing_status",
        "document_versions",
        ["knowledge_base_id", "indexing_status"],
    )

    op.drop_constraint(
        op.f("ck_ingestion_jobs_ingestion_job_type"),
        "ingestion_jobs",
        type_="check",
    )
    op.alter_column(
        "ingestion_jobs",
        "job_type",
        existing_type=sa.String(length=8),
        type_=sa.String(length=12),
        existing_nullable=False,
    )
    op.create_check_constraint(
        op.f("ck_ingestion_jobs_ingestion_job_type"),
        "ingestion_jobs",
        "job_type IN ('INGEST', 'DELETE', 'INDEX', 'DELETE_INDEX')",
    )

    # Existing current, parsed versions become index work without touching user data.
    op.execute(
        sa.text(
            """
            INSERT INTO ingestion_jobs (
                id, knowledge_base_id, document_id, document_version_id,
                job_type, status, attempt_count, max_attempts, available_at,
                row_version
            )
            SELECT
                UUID(), dv.knowledge_base_id, dv.document_id, dv.id,
                'INDEX', 'PENDING', 0, 3, CURRENT_TIMESTAMP, 1
            FROM document_versions AS dv
            INNER JOIN documents AS d
                ON d.knowledge_base_id = dv.knowledge_base_id
                AND d.id = dv.document_id
                AND d.current_version_number = dv.version_number
            WHERE d.status = 'ACTIVE'
                AND dv.ingestion_status = 'READY'
                AND dv.chunk_storage_object_key IS NOT NULL
                AND NOT EXISTS (
                    SELECT 1
                    FROM ingestion_jobs AS existing
                    WHERE existing.knowledge_base_id = dv.knowledge_base_id
                        AND existing.document_id = dv.document_id
                        AND existing.document_version_id = dv.id
                        AND existing.job_type = 'INDEX'
                )
            """
        )
    )
    op.execute(
        sa.text(
            """
            UPDATE document_versions AS dv
            INNER JOIN documents AS d
                ON d.knowledge_base_id = dv.knowledge_base_id
                AND d.id = dv.document_id
            SET dv.indexing_status = 'DELETED'
            WHERE d.status = 'DELETED' OR dv.ingestion_status = 'DELETED'
            """
        )
    )


def downgrade() -> None:
    op.execute(
        sa.text(
            "DELETE FROM ingestion_jobs WHERE job_type IN ('INDEX', 'DELETE_INDEX')"
        )
    )
    op.drop_constraint(
        op.f("ck_ingestion_jobs_ingestion_job_type"),
        "ingestion_jobs",
        type_="check",
    )
    op.alter_column(
        "ingestion_jobs",
        "job_type",
        existing_type=sa.String(length=12),
        type_=sa.String(length=8),
        existing_nullable=False,
    )
    op.create_check_constraint(
        op.f("ck_ingestion_jobs_ingestion_job_type"),
        "ingestion_jobs",
        "job_type IN ('INGEST', 'DELETE')",
    )

    op.drop_index(
        "ix_document_versions_knowledge_base_indexing_status",
        table_name="document_versions",
    )
    op.drop_constraint(
        op.f("ck_document_versions_indexed_point_count_non_negative"),
        "document_versions",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_document_versions_embedding_dimension_positive"),
        "document_versions",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_document_versions_indexing_status"),
        "document_versions",
        type_="check",
    )
    op.drop_column("document_versions", "index_error_message")
    op.drop_column("document_versions", "indexed_at")
    op.drop_column("document_versions", "indexed_point_count")
    op.drop_column("document_versions", "index_revision")
    op.drop_column("document_versions", "embedding_dimension")
    op.drop_column("document_versions", "embedding_model")
    op.drop_column("document_versions", "embedding_provider")
    op.drop_column("document_versions", "indexing_status")
