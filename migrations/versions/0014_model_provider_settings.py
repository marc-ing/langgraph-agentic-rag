"""Add encrypted database-backed model provider settings.

Revision ID: 0014_model_provider_settings
Revises: 0013_change_event_inbox
Create Date: 2026-08-28
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "0014_model_provider_settings"
down_revision: str | Sequence[str] | None = "0013_change_event_inbox"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "model_provider_settings",
        sa.Column(
            "id",
            sa.SmallInteger(),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column("config_json", sa.JSON(), nullable=False),
        sa.Column("embedding_api_key_ciphertext", sa.Text(), nullable=True),
        sa.Column("rerank_api_key_ciphertext", sa.Text(), nullable=True),
        sa.Column("llm_api_key_ciphertext", sa.Text(), nullable=True),
        sa.Column("encryption_key_fingerprint", sa.String(length=16), nullable=False),
        sa.Column(
            "configuration_version",
            sa.BigInteger(),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column("updated_by", sa.String(length=100), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint("id = 1", name=op.f("ck_model_provider_settings_singleton_id")),
        sa.CheckConstraint(
            "configuration_version >= 1",
            name=op.f(
                "ck_model_provider_settings_configuration_version_positive"
            ),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_model_provider_settings")),
    )


def downgrade() -> None:
    op.drop_table("model_provider_settings")
