from sqlalchemy import ForeignKey, ForeignKeyConstraint, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.models import Base, CreatedAtMixin


class FolderUserGrant(CreatedAtMixin, Base):
    __tablename__ = "folder_user_grants"
    __table_args__ = (
        ForeignKeyConstraint(
            ["knowledge_base_id", "folder_id"],
            ["folders.knowledge_base_id", "folders.id"],
            name="fk_folder_user_grants_folder",
            ondelete="CASCADE",
        ),
        Index("ix_folder_user_grants_user_id", "user_id"),
    )

    knowledge_base_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    folder_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("kb_users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    granted_by: Mapped[str] = mapped_column(String(100), nullable=False)


class FolderGroupGrant(CreatedAtMixin, Base):
    __tablename__ = "folder_group_grants"
    __table_args__ = (
        ForeignKeyConstraint(
            ["knowledge_base_id", "folder_id"],
            ["folders.knowledge_base_id", "folders.id"],
            name="fk_folder_group_grants_folder",
            ondelete="CASCADE",
        ),
        Index("ix_folder_group_grants_group_id", "group_id"),
    )

    knowledge_base_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    folder_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    group_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("user_groups.id", ondelete="CASCADE"),
        primary_key=True,
    )
    granted_by: Mapped[str] = mapped_column(String(100), nullable=False)

