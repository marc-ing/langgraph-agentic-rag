"""Store normalized document child asset object keys.

Revision ID: 0006_parsed_asset_manifest
Revises: 0005_normalized_artifacts
Create Date: 2026-08-27
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "0006_parsed_asset_manifest"
down_revision: str | Sequence[str] | None = "0005_normalized_artifacts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "document_versions",
        sa.Column("parsed_asset_manifest", sa.JSON(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("document_versions", "parsed_asset_manifest")
