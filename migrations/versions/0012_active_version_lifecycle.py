"""Publish only fully indexed document versions.

Revision ID: 0012_active_version_lifecycle
Revises: 0011_demo_chat_audit
Create Date: 2026-08-28
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "0012_active_version_lifecycle"
down_revision: str | Sequence[str] | None = "0011_demo_chat_audit"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "documents",
        sa.Column("active_version_id", sa.String(length=36), nullable=True),
    )
    op.create_index(
        "ix_documents_active_version_id",
        "documents",
        ["active_version_id"],
    )
    # Preserve every version that was already safe to retrieve before this
    # explicit publication pointer existed.
    op.execute(
        sa.text(
            """
            UPDATE documents AS d
            INNER JOIN document_versions AS dv
                ON dv.knowledge_base_id = d.knowledge_base_id
                AND dv.document_id = d.id
                AND dv.version_number = d.current_version_number
            SET d.active_version_id = dv.id
            WHERE d.status = 'ACTIVE'
                AND dv.ingestion_status = 'READY'
                AND dv.indexing_status = 'READY'
            """
        )
    )
    op.create_foreign_key(
        "fk_documents_active_version",
        "documents",
        "document_versions",
        ["knowledge_base_id", "id", "active_version_id"],
        ["knowledge_base_id", "document_id", "id"],
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_documents_active_version",
        "documents",
        type_="foreignkey",
    )
    op.drop_index("ix_documents_active_version_id", table_name="documents")
    op.drop_column("documents", "active_version_id")
