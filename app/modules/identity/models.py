from enum import StrEnum

from sqlalchemy import CheckConstraint, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.models import (
    Base,
    CreatedAtMixin,
    RowVersionMixin,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
)


class UserStatus(StrEnum):
    ACTIVE = "ACTIVE"
    DISABLED = "DISABLED"


class GroupStatus(StrEnum):
    ACTIVE = "ACTIVE"
    DISABLED = "DISABLED"


class KnowledgeUser(UUIDPrimaryKeyMixin, RowVersionMixin, TimestampMixin, Base):
    __tablename__ = "kb_users"
    __table_args__ = (
        CheckConstraint("row_version > 0", name="row_version_positive"),
        CheckConstraint(
            "status IN ('ACTIVE', 'DISABLED')",
            name="knowledge_user_status",
        ),
    )

    username: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(
        String(8),
        nullable=False,
        default=UserStatus.ACTIVE.value,
        server_default=UserStatus.ACTIVE.value,
    )


class UserGroup(UUIDPrimaryKeyMixin, RowVersionMixin, TimestampMixin, Base):
    __tablename__ = "user_groups"
    __table_args__ = (
        CheckConstraint("row_version > 0", name="row_version_positive"),
        CheckConstraint(
            "status IN ('ACTIVE', 'DISABLED')",
            name="user_group_status",
        ),
    )

    name: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    description: Mapped[str | None] = mapped_column(String(500), nullable=True)
    status: Mapped[str] = mapped_column(
        String(8),
        nullable=False,
        default=GroupStatus.ACTIVE.value,
        server_default=GroupStatus.ACTIVE.value,
    )


class GroupMember(CreatedAtMixin, Base):
    __tablename__ = "group_members"
    __table_args__ = (
        Index("ix_group_members_user_id", "user_id"),
    )

    group_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("user_groups.id", ondelete="CASCADE"),
        primary_key=True,
    )
    user_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("kb_users.id", ondelete="CASCADE"),
        primary_key=True,
    )
