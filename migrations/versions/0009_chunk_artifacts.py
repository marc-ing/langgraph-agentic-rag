"""Track structure-aware Chunk artifacts on document versions.

Revision ID: 0009_chunk_artifacts
Revises: 0008_ocr_completion_metadata
Create Date: 2026-08-28
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "0009_chunk_artifacts"
down_revision: str | Sequence[str] | None = "0008_ocr_completion_metadata"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "document_versions",
        sa.Column("chunk_schema_version", sa.Integer(), nullable=True),
    )
    op.add_column(
        "document_versions",
        sa.Column("chunk_storage_bucket", sa.String(length=63), nullable=True),
    )
    op.add_column(
        "document_versions",
        sa.Column("chunk_storage_object_key", sa.String(length=512), nullable=True),
    )
    op.add_column(
        "document_versions",
        sa.Column("chunk_sha256", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "document_versions",
        sa.Column(
            "chunk_count",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
    )
    op.add_column(
        "document_versions",
        sa.Column("chunked_at", sa.DateTime(), nullable=True),
    )
    op.create_check_constraint(
        op.f("ck_document_versions_chunk_schema_version_positive"),
        "document_versions",
        "chunk_schema_version IS NULL OR chunk_schema_version > 0",
    )
    op.create_check_constraint(
        op.f("ck_document_versions_chunk_sha256_length"),
        "document_versions",
        "chunk_sha256 IS NULL OR CHAR_LENGTH(chunk_sha256) = 64",
    )
    op.create_check_constraint(
        op.f("ck_document_versions_chunk_count_non_negative"),
        "document_versions",
        "chunk_count >= 0",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_document_versions_chunk_count_non_negative"),
        "document_versions",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_document_versions_chunk_sha256_length"),
        "document_versions",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_document_versions_chunk_schema_version_positive"),
        "document_versions",
        type_="check",
    )
    op.drop_column("document_versions", "chunked_at")
    op.drop_column("document_versions", "chunk_count")
    op.drop_column("document_versions", "chunk_sha256")
    op.drop_column("document_versions", "chunk_storage_object_key")
    op.drop_column("document_versions", "chunk_storage_bucket")
    op.drop_column("document_versions", "chunk_schema_version")
