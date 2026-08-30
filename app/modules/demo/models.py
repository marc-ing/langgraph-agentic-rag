from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    JSON,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.models import Base, CreatedAtMixin, TimestampMixin, UUIDPrimaryKeyMixin


class DemoSessionStatus(StrEnum):
    ACTIVE = "ACTIVE"
    CLOSED = "CLOSED"


class AuditDecision(StrEnum):
    ANSWERED = "ANSWERED"
    REFUSED = "REFUSED"
    DENIED = "DENIED"
    FAILED = "FAILED"


class DemoSession(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "demo_sessions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('ACTIVE', 'CLOSED')",
            name="demo_session_status",
        ),
        Index("ix_demo_sessions_expires_status", "expires_at", "status"),
    )

    knowledge_base_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("knowledge_bases.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("kb_users.id", ondelete="CASCADE"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(6),
        nullable=False,
        default=DemoSessionStatus.ACTIVE.value,
        server_default=DemoSessionStatus.ACTIVE.value,
    )
    permission_version_at_creation: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
    )
    expires_at: Mapped[datetime] = mapped_column(nullable=False)
    closed_at: Mapped[datetime | None] = mapped_column(nullable=True)


class Citation(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "citations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["knowledge_base_id", "document_id"],
            ["documents.knowledge_base_id", "documents.id"],
            name="fk_citations_document",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["knowledge_base_id", "document_id", "document_version_id"],
            [
                "document_versions.knowledge_base_id",
                "document_versions.document_id",
                "document_versions.id",
            ],
            name="fk_citations_document_version",
            ondelete="CASCADE",
        ),
        Index("ix_citations_session_message", "demo_session_id", "message_id"),
        Index("ix_citations_expires_at", "expires_at"),
    )

    demo_session_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("demo_sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    message_id: Mapped[str] = mapped_column(String(36), nullable=False)
    user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    knowledge_base_id: Mapped[str] = mapped_column(String(36), nullable=False)
    folder_scope_id: Mapped[str] = mapped_column(String(36), nullable=False)
    document_id: Mapped[str] = mapped_column(String(36), nullable=False)
    document_version_id: Mapped[str] = mapped_column(String(36), nullable=False)
    chunk_id: Mapped[str] = mapped_column(String(36), nullable=False)
    label: Mapped[str] = mapped_column(String(500), nullable=False)
    location: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_permission_version: Mapped[int] = mapped_column(BigInteger, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(nullable=False)


class AuditLog(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "audit_logs"
    __table_args__ = (
        CheckConstraint(
            "decision IN ('ANSWERED', 'REFUSED', 'DENIED', 'FAILED')",
            name="audit_decision",
        ),
        Index("ix_audit_logs_request_id", "request_id"),
        Index("ix_audit_logs_kb_created", "knowledge_base_id", "created_at"),
        Index("ix_audit_logs_user_created", "user_id", "created_at"),
    )

    request_id: Mapped[str] = mapped_column(String(128), nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_type: Mapped[str] = mapped_column(String(32), nullable=False)
    user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    knowledge_base_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    demo_session_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    question_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    route_folder_ids: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    tool_calls: Mapped[list[dict] | None] = mapped_column(JSON, nullable=True)
    referenced_document_ids: Mapped[list[str] | None] = mapped_column(
        JSON,
        nullable=True,
    )
    permission_version: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    decision: Mapped[str] = mapped_column(String(8), nullable=False)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    detail: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    security_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
