"""Establish the empty database migration baseline.

Revision ID: 0001_baseline
Revises:
Create Date: 2026-08-27
"""

from collections.abc import Sequence


revision: str = "0001_baseline"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass

