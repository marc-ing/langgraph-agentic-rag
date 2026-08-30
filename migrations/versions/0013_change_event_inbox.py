"""Add idempotent, ordered change-event inbox.

Revision ID: 0013_change_event_inbox
Revises: 0012_active_version_lifecycle
Create Date: 2026-08-28
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "0013_change_event_inbox"
down_revision: str | Sequence[str] | None = "0012_active_version_lifecycle"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "change_event_cursors",
        sa.Column("source", sa.String(length=100), nullable=False),
        sa.Column("entity_key", sa.String(length=128), nullable=False),
        sa.Column("last_sequence_number", sa.BigInteger(), nullable=False),
        sa.Column("last_event_id", sa.String(length=128), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "last_sequence_number >= 0",
            name=op.f("ck_change_event_cursors_last_sequence_non_negative"),
        ),
        sa.PrimaryKeyConstraint(
            "source",
            "entity_key",
            name=op.f("pk_change_event_cursors"),
        ),
    )
    op.create_table(
        "change_events",
        sa.Column("source", sa.String(length=100), nullable=False),
        sa.Column("event_id", sa.String(length=128), nullable=False),
        sa.Column("entity_type", sa.String(length=16), nullable=False),
        sa.Column("entity_key", sa.String(length=128), nullable=False),
        sa.Column("event_type", sa.String(length=32), nullable=False),
        sa.Column("sequence_number", sa.BigInteger(), nullable=False),
        sa.Column("payload_sha256", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=8), nullable=False),
        sa.Column("occurred_at", sa.DateTime(), nullable=True),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "sequence_number >= 0",
            name=op.f("ck_change_events_sequence_number_non_negative"),
        ),
        sa.CheckConstraint(
            "status IN ('RECORDED', 'IGNORED')",
            name=op.f("ck_change_events_change_event_status"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_change_events")),
        sa.UniqueConstraint(
            "source",
            "event_id",
            name="uq_change_events_source_event",
        ),
    )
    op.create_index(
        "ix_change_events_entity_sequence",
        "change_events",
        ["source", "entity_key", "sequence_number"],
    )


def downgrade() -> None:
    op.drop_index("ix_change_events_entity_sequence", table_name="change_events")
    op.drop_table("change_events")
    op.drop_table("change_event_cursors")
