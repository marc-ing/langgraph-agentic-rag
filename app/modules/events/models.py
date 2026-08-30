from datetime import datetime
from enum import StrEnum

from sqlalchemy import BigInteger, CheckConstraint, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.models import Base, CreatedAtMixin, UUIDPrimaryKeyMixin


class ChangeEventStatus(StrEnum):
    RECORDED = "RECORDED"
    IGNORED = "IGNORED"


class ChangeEvent(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "change_events"
    __table_args__ = (
        UniqueConstraint("source", "event_id", name="uq_change_events_source_event"),
        CheckConstraint("sequence_number >= 0", name="sequence_number_non_negative"),
        CheckConstraint(
            "status IN ('RECORDED', 'IGNORED')",
            name="change_event_status",
        ),
        Index(
            "ix_change_events_entity_sequence",
            "source",
            "entity_key",
            "sequence_number",
        ),
    )

    source: Mapped[str] = mapped_column(String(100), nullable=False)
    event_id: Mapped[str] = mapped_column(String(128), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(16), nullable=False)
    entity_key: Mapped[str] = mapped_column(String(128), nullable=False)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    sequence_number: Mapped[int] = mapped_column(BigInteger, nullable=False)
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(8), nullable=False)
    occurred_at: Mapped[datetime | None] = mapped_column(nullable=True)


class ChangeEventCursor(Base):
    __tablename__ = "change_event_cursors"
    __table_args__ = (
        CheckConstraint("last_sequence_number >= 0", name="last_sequence_non_negative"),
    )

    source: Mapped[str] = mapped_column(String(100), primary_key=True)
    entity_key: Mapped[str] = mapped_column(String(128), primary_key=True)
    last_sequence_number: Mapped[int] = mapped_column(BigInteger, nullable=False)
    last_event_id: Mapped[str] = mapped_column(String(128), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(nullable=False)
