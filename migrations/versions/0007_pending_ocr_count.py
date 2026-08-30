"""Track normalized images that still require OCR.

Revision ID: 0007_pending_ocr_count
Revises: 0006_parsed_asset_manifest
Create Date: 2026-08-27
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "0007_pending_ocr_count"
down_revision: str | Sequence[str] | None = "0006_parsed_asset_manifest"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "document_versions",
        sa.Column(
            "pending_ocr_count",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
    )
    op.create_check_constraint(
        op.f("ck_document_versions_pending_ocr_count_non_negative"),
        "document_versions",
        "pending_ocr_count >= 0",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_document_versions_pending_ocr_count_non_negative"),
        "document_versions",
        type_="check",
    )
    op.drop_column("document_versions", "pending_ocr_count")
