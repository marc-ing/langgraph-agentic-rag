"""Track normalized document artifacts on document versions.

Revision ID: 0005_normalized_artifacts
Revises: 0004_ingestion_job_leases
Create Date: 2026-08-27
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "0005_normalized_artifacts"
down_revision: str | Sequence[str] | None = "0004_ingestion_job_leases"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "document_versions",
        sa.Column("parser_tool", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "document_versions",
        sa.Column("normalized_schema_version", sa.Integer(), nullable=True),
    )
    op.add_column(
        "document_versions",
        sa.Column("parsed_storage_bucket", sa.String(length=63), nullable=True),
    )
    op.add_column(
        "document_versions",
        sa.Column("parsed_storage_object_key", sa.String(length=512), nullable=True),
    )
    op.add_column(
        "document_versions",
        sa.Column("parsed_sha256", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "document_versions",
        sa.Column("parsed_at", sa.DateTime(), nullable=True),
    )
    op.create_check_constraint(
        op.f("ck_document_versions_parsed_sha256_length"),
        "document_versions",
        "parsed_sha256 IS NULL OR CHAR_LENGTH(parsed_sha256) = 64",
    )
    op.create_check_constraint(
        op.f("ck_document_versions_normalized_schema_version_positive"),
        "document_versions",
        "normalized_schema_version IS NULL OR normalized_schema_version > 0",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_document_versions_normalized_schema_version_positive"),
        "document_versions",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_document_versions_parsed_sha256_length"),
        "document_versions",
        type_="check",
    )
    op.drop_column("document_versions", "parsed_at")
    op.drop_column("document_versions", "parsed_sha256")
    op.drop_column("document_versions", "parsed_storage_object_key")
    op.drop_column("document_versions", "parsed_storage_bucket")
    op.drop_column("document_versions", "normalized_schema_version")
    op.drop_column("document_versions", "parser_tool")
