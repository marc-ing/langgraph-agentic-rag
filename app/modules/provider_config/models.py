from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, JSON, SmallInteger, String, Text, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.models import Base


class ModelProviderSettings(Base):
    __tablename__ = "model_provider_settings"
    __table_args__ = (
        CheckConstraint("id = 1", name="singleton_id"),
        CheckConstraint(
            "configuration_version >= 1",
            name="configuration_version_positive",
        ),
    )

    id: Mapped[int] = mapped_column(
        SmallInteger,
        primary_key=True,
        default=1,
        server_default=text("1"),
    )
    config_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    embedding_api_key_ciphertext: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )
    rerank_api_key_ciphertext: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )
    llm_api_key_ciphertext: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )
    encryption_key_fingerprint: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
    )
    configuration_version: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        default=1,
        server_default=text("1"),
    )
    updated_by: Mapped[str] = mapped_column(String(100), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        nullable=False,
        server_default=func.current_timestamp(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        nullable=False,
        server_default=func.current_timestamp(),
        onupdate=func.current_timestamp(),
    )
