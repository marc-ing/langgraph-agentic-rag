"""Track completed OCR work on document versions.

Revision ID: 0008_ocr_completion_metadata
Revises: 0007_pending_ocr_count
Create Date: 2026-08-27
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "0008_ocr_completion_metadata"
down_revision: str | Sequence[str] | None = "0007_pending_ocr_count"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "document_versions",
        sa.Column(
            "completed_ocr_count",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
    )
    op.add_column(
        "document_versions",
        sa.Column("ocr_provider", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "document_versions",
        sa.Column("ocr_completed_at", sa.DateTime(), nullable=True),
    )
    op.create_check_constraint(
        op.f("ck_document_versions_completed_ocr_count_non_negative"),
        "document_versions",
        "completed_ocr_count >= 0",
    )
    op.create_check_constraint(
        op.f("ck_document_versions_completed_ocr_requires_provider"),
        "document_versions",
        "completed_ocr_count = 0 OR ocr_provider IS NOT NULL",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_document_versions_completed_ocr_requires_provider"),
        "document_versions",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_document_versions_completed_ocr_count_non_negative"),
        "document_versions",
        type_="check",
    )
    op.drop_column("document_versions", "ocr_completed_at")
    op.drop_column("document_versions", "ocr_provider")
    op.drop_column("document_versions", "completed_ocr_count")
