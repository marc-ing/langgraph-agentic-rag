from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.models import (
    Base,
    CreatedAtMixin,
    RowVersionMixin,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
)


class KnowledgeBaseStatus(StrEnum):
    ACTIVE = "ACTIVE"
    DISABLED = "DISABLED"


class FolderStatus(StrEnum):
    ACTIVE = "ACTIVE"
    DELETED = "DELETED"


class KnowledgeBase(UUIDPrimaryKeyMixin, RowVersionMixin, TimestampMixin, Base):
    __tablename__ = "knowledge_bases"
    __table_args__ = (
        CheckConstraint("permission_version > 0", name="permission_version_positive"),
        CheckConstraint("content_version > 0", name="content_version_positive"),
        CheckConstraint("row_version > 0", name="row_version_positive"),
        CheckConstraint(
            "status IN ('ACTIVE', 'DISABLED')",
            name="knowledge_base_status",
        ),
        ForeignKeyConstraint(
            ["id", "root_folder_id"],
            ["folders.knowledge_base_id", "folders.id"],
            name="fk_knowledge_bases_root_folder",
            ondelete="RESTRICT",
            use_alter=True,
        ),
    )

    name: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    root_folder_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    permission_version: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        default=1,
        server_default=text("1"),
    )
    content_version: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        default=1,
        server_default=text("1"),
    )
    status: Mapped[str] = mapped_column(
        String(8),
        nullable=False,
        default=KnowledgeBaseStatus.ACTIVE.value,
        server_default=KnowledgeBaseStatus.ACTIVE.value,
    )


class Folder(UUIDPrimaryKeyMixin, RowVersionMixin, TimestampMixin, Base):
    __tablename__ = "folders"
    __table_args__ = (
        UniqueConstraint(
            "knowledge_base_id",
            "id",
            name="uq_folders_knowledge_base_id_id",
        ),
        UniqueConstraint(
            "knowledge_base_id",
            "parent_id",
            "name",
            name="uq_folders_sibling_name",
        ),
        ForeignKeyConstraint(
            ["knowledge_base_id", "parent_id"],
            ["folders.knowledge_base_id", "folders.id"],
            name="fk_folders_parent_same_knowledge_base",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "(is_root = 1 AND parent_id IS NULL) OR "
            "(is_root = 0 AND parent_id IS NOT NULL)",
            name="root_parent_consistent",
        ),
        CheckConstraint("row_version > 0", name="row_version_positive"),
        CheckConstraint(
            "status IN ('ACTIVE', 'DELETED')",
            name="folder_status",
        ),
        Index("ix_folders_knowledge_base_status", "knowledge_base_id", "status"),
        Index("ix_folders_parent_id", "parent_id"),
    )

    knowledge_base_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("knowledge_bases.id", ondelete="RESTRICT"),
        nullable=False,
    )
    parent_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    is_root: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("0"),
    )
    status: Mapped[str] = mapped_column(
        String(7),
        nullable=False,
        default=FolderStatus.ACTIVE.value,
        server_default=FolderStatus.ACTIVE.value,
    )
    deleted_at: Mapped[datetime | None] = mapped_column(nullable=True)


class FolderClosure(CreatedAtMixin, Base):
    __tablename__ = "folder_closure"
    __table_args__ = (
        ForeignKeyConstraint(
            ["knowledge_base_id", "ancestor_id"],
            ["folders.knowledge_base_id", "folders.id"],
            name="fk_folder_closure_ancestor",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["knowledge_base_id", "descendant_id"],
            ["folders.knowledge_base_id", "folders.id"],
            name="fk_folder_closure_descendant",
            ondelete="CASCADE",
        ),
        CheckConstraint("depth >= 0", name="depth_non_negative"),
        Index(
            "ix_folder_closure_kb_descendant",
            "knowledge_base_id",
            "descendant_id",
        ),
    )

    knowledge_base_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    ancestor_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    descendant_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    depth: Mapped[int] = mapped_column(Integer, nullable=False)
