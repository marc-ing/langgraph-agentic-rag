from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


DEFAULT_MINIO_ACCESS_KEY = "permission-rag-dev"
DEFAULT_MINIO_SECRET_KEY = "permission-rag-dev-secret"


class Settings(BaseSettings):
    """Application settings loaded from RAG_* environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="RAG_",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "permission-aware-agentic-rag"
    app_version: str = "0.1.0"
    app_env: Literal["development", "test", "production"] = "development"
    api_v1_prefix: str = Field(default="/api/v1", pattern=r"^/[a-zA-Z0-9/_-]+$")
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    docs_enabled: bool = True

    admin_username: str = "admin"
    admin_password: SecretStr = SecretStr("change-me")
    admin_session_secret: SecretStr = SecretStr(
        "change-this-local-session-secret-before-production"
    )
    provider_settings_encryption_key: SecretStr = SecretStr(
        "change-this-provider-settings-key-before-production"
    )
    admin_session_ttl_seconds: int = Field(default=8 * 60 * 60, ge=300, le=7 * 24 * 60 * 60)

    mysql_host: str = "127.0.0.1"
    mysql_port: int = Field(default=3307, ge=1, le=65535)
    mysql_database: str = Field(default="permission_rag", pattern=r"^[a-zA-Z0-9_]+$")
    mysql_user: str = "rag_app"
    mysql_password: SecretStr = SecretStr("rag_dev_password")
    mysql_pool_size: int = Field(default=5, ge=1, le=50)
    mysql_max_overflow: int = Field(default=10, ge=0, le=100)
    mysql_pool_recycle_seconds: int = Field(default=1800, ge=60)
    mysql_echo: bool = False

    minio_endpoint: str = "127.0.0.1:9100"
    minio_access_key: str = DEFAULT_MINIO_ACCESS_KEY
    minio_secret_key: SecretStr = SecretStr(DEFAULT_MINIO_SECRET_KEY)
    minio_secure: bool = False
    minio_bucket: str = Field(
        default="permission-rag-documents",
        pattern=r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$",
    )
    minio_region: str | None = None
    minio_auto_create_bucket: bool = True
    document_max_upload_bytes: int = Field(
        default=100 * 1024 * 1024,
        ge=1,
        le=5 * 1024 * 1024 * 1024,
    )
    ingestion_worker_lease_seconds: int = Field(default=5 * 60, ge=10, le=60 * 60)
    ingestion_worker_retry_base_seconds: int = Field(
        default=30,
        ge=1,
        le=60 * 60,
    )
    ingestion_worker_poll_seconds: float = Field(default=2.0, ge=0.1, le=60.0)
    scheduler_poll_seconds: float = Field(default=30.0, ge=1, le=60 * 60)
    scheduler_maintenance_batch_size: int = Field(default=200, ge=1, le=2_000)
    audit_retention_days: int = Field(default=90, ge=1, le=3650)
    ingestion_worker_spool_max_bytes: int = Field(
        default=8 * 1024 * 1024,
        ge=1024,
        le=1024 * 1024 * 1024,
    )
    doc_converter: Literal["disabled", "http"] = "disabled"
    doc_converter_endpoint: str = "http://127.0.0.1:9200"
    doc_converter_token: SecretStr = SecretStr(
        "permission-rag-converter-dev-token"
    )
    doc_converter_client_timeout_seconds: float = Field(
        default=35,
        ge=1,
        le=10 * 60,
    )
    doc_converter_max_output_bytes: int = Field(
        default=200 * 1024 * 1024,
        ge=1,
        le=2 * 1024 * 1024 * 1024,
    )
    ocr_provider: Literal["disabled", "rapidocr"] = "rapidocr"
    ocr_min_confidence: float = Field(default=0.5, ge=0, le=1)
    ocr_max_images_per_document: int = Field(default=200, ge=1, le=2_000)
    ocr_max_image_pixels: int = Field(
        default=40_000_000,
        ge=10_000,
        le=200_000_000,
    )
    chunk_max_chars: int = Field(default=1_200, ge=200, le=20_000)
    chunk_overlap_chars: int = Field(default=120, ge=0, le=5_000)
    chunk_max_chunks_per_document: int = Field(default=10_000, ge=1, le=100_000)
    chunk_preview_max_bytes: int = Field(
        default=10 * 1024 * 1024,
        ge=1024,
        le=100 * 1024 * 1024,
    )
    qdrant_enabled: bool = False
    qdrant_url: str = "http://127.0.0.1:6333"
    qdrant_api_key: SecretStr = SecretStr("")
    qdrant_collection: str = Field(
        default="permission_rag_chunks_v2",
        pattern=r"^[a-zA-Z0-9_-]{1,128}$",
    )
    qdrant_timeout_seconds: float = Field(default=10, ge=0.5, le=120)
    embedding_provider: Literal["disabled", "http"] = "disabled"
    embedding_endpoint: str = ""
    embedding_api_key: SecretStr = SecretStr("")
    embedding_model: str = ""
    embedding_dimension: int = Field(default=1024, ge=1, le=65_536)
    embedding_revision: str = Field(default="v1", min_length=1, max_length=128)
    embedding_batch_size: int = Field(default=32, ge=1, le=512)
    embedding_timeout_seconds: float = Field(default=30, ge=1, le=10 * 60)
    qdrant_upsert_batch_size: int = Field(default=64, ge=1, le=1_000)
    retrieval_candidate_multiplier: int = Field(default=5, ge=1, le=20)
    retrieval_max_candidates: int = Field(default=100, ge=10, le=1_000)
    sparse_hash_space: int = Field(default=1_048_576, ge=65_536, le=16_777_216)
    rerank_provider: Literal["disabled", "http"] = "disabled"
    rerank_endpoint: str = ""
    rerank_api_key: SecretStr = SecretStr("")
    rerank_model: str = ""
    rerank_timeout_seconds: float = Field(default=20, ge=1, le=10 * 60)
    rerank_max_candidates: int = Field(default=50, ge=1, le=200)
    rerank_min_score: float = Field(default=0.20, ge=0, le=1)
    llm_provider: Literal["disabled", "http"] = "disabled"
    llm_endpoint: str = ""
    llm_api_key: SecretStr = SecretStr("")
    llm_model: str = ""
    llm_timeout_seconds: float = Field(default=60, ge=1, le=15 * 60)
    llm_max_output_tokens: int = Field(default=1_200, ge=64, le=16_384)
    llm_temperature: float = Field(default=0.1, ge=0, le=1)
    demo_session_ttl_seconds: int = Field(default=60 * 60, ge=300, le=24 * 60 * 60)
    citation_ttl_seconds: int = Field(default=60 * 60, ge=300, le=24 * 60 * 60)
    agent_max_steps: int = Field(default=5, ge=1, le=10)
    agent_route_max_scopes: int = Field(default=5, ge=1, le=20)
    agent_max_evidence: int = Field(default=8, ge=1, le=20)

    @field_validator("minio_endpoint")
    @classmethod
    def validate_minio_endpoint(cls, value: str) -> str:
        normalized = value.strip().rstrip("/")
        if not normalized or "://" in normalized:
            raise ValueError("RAG_MINIO_ENDPOINT must be host:port without a URL scheme")
        return normalized

    @field_validator("minio_region", mode="before")
    @classmethod
    def normalize_minio_region(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None

    @field_validator("qdrant_url")
    @classmethod
    def validate_qdrant_url(cls, value: str) -> str:
        normalized = value.strip().rstrip("/")
        if not normalized.startswith(("http://", "https://")):
            raise ValueError("RAG_QDRANT_URL must be an http or https URL")
        return normalized

    @field_validator("embedding_endpoint")
    @classmethod
    def normalize_embedding_endpoint(cls, value: str) -> str:
        return value.strip()

    @field_validator("rerank_endpoint")
    @classmethod
    def normalize_rerank_endpoint(cls, value: str) -> str:
        return value.strip()

    @field_validator("llm_endpoint")
    @classmethod
    def normalize_llm_endpoint(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def validate_chunk_configuration(self) -> "Settings":
        if self.chunk_overlap_chars >= self.chunk_max_chars:
            raise ValueError(
                "RAG_CHUNK_OVERLAP_CHARS must be smaller than RAG_CHUNK_MAX_CHARS"
            )
        return self

    @model_validator(mode="after")
    def validate_embedding_configuration(self) -> "Settings":
        if self.embedding_provider == "disabled":
            return self
        if not self.qdrant_enabled:
            raise ValueError(
                "RAG_QDRANT_ENABLED must be true when Embedding is enabled"
            )
        if not self.embedding_endpoint.startswith(("http://", "https://")):
            raise ValueError(
                "RAG_EMBEDDING_ENDPOINT must be an http or https URL"
            )
        if not self.embedding_model.strip():
            raise ValueError("RAG_EMBEDDING_MODEL is required when Embedding is enabled")
        return self

    @model_validator(mode="after")
    def validate_rerank_configuration(self) -> "Settings":
        if self.rerank_provider == "disabled":
            return self
        if not self.rerank_endpoint.startswith(("http://", "https://")):
            raise ValueError("RAG_RERANK_ENDPOINT must be an http or https URL")
        if not self.rerank_model.strip():
            raise ValueError("RAG_RERANK_MODEL is required when Rerank is enabled")
        return self

    @model_validator(mode="after")
    def validate_llm_configuration(self) -> "Settings":
        if self.llm_provider == "disabled":
            return self
        if not self.llm_endpoint.startswith(("http://", "https://")):
            raise ValueError("RAG_LLM_ENDPOINT must be an http or https URL")
        if not self.llm_model.strip():
            raise ValueError("RAG_LLM_MODEL is required when LLM is enabled")
        return self

    @model_validator(mode="after")
    def reject_insecure_production_admin_settings(self) -> "Settings":
        if self.app_env != "production":
            return self
        if self.admin_password.get_secret_value() == "change-me":
            raise ValueError("RAG_ADMIN_PASSWORD must be changed in production")
        if (
            self.admin_session_secret.get_secret_value()
            == "change-this-local-session-secret-before-production"
        ):
            raise ValueError("RAG_ADMIN_SESSION_SECRET must be changed in production")
        if len(self.admin_session_secret.get_secret_value()) < 32:
            raise ValueError("RAG_ADMIN_SESSION_SECRET must contain at least 32 characters")
        if self.minio_access_key == DEFAULT_MINIO_ACCESS_KEY:
            raise ValueError("RAG_MINIO_ACCESS_KEY must be changed in production")
        if self.minio_secret_key.get_secret_value() == DEFAULT_MINIO_SECRET_KEY:
            raise ValueError("RAG_MINIO_SECRET_KEY must be changed in production")
        if (
            self.provider_settings_encryption_key.get_secret_value()
            == "change-this-provider-settings-key-before-production"
        ):
            raise ValueError(
                "RAG_PROVIDER_SETTINGS_ENCRYPTION_KEY must be changed in production"
            )
        if len(self.provider_settings_encryption_key.get_secret_value()) < 32:
            raise ValueError(
                "RAG_PROVIDER_SETTINGS_ENCRYPTION_KEY must contain at least 32 characters"
            )
        if not self.minio_secure:
            raise ValueError("RAG_MINIO_SECURE must be true in production")
        if not self.qdrant_enabled:
            raise ValueError("RAG_QDRANT_ENABLED must be true in production")
        if (
            self.embedding_provider == "http"
            and not self.embedding_endpoint.startswith("https://")
        ):
            raise ValueError("RAG_EMBEDDING_ENDPOINT must use https in production")
        if (
            self.rerank_provider == "http"
            and not self.rerank_endpoint.startswith("https://")
        ):
            raise ValueError("RAG_RERANK_ENDPOINT must use https in production")
        if self.llm_provider == "http" and not self.llm_endpoint.startswith(
            "https://"
        ):
            raise ValueError("RAG_LLM_ENDPOINT must use https in production")
        if (
            self.doc_converter == "http"
            and self.doc_converter_token.get_secret_value()
            == "permission-rag-converter-dev-token"
        ):
            raise ValueError(
                "RAG_DOC_CONVERTER_TOKEN must be changed in production"
            )
        return self

    @property
    def database_url(self) -> URL:
        return URL.create(
            drivername="mysql+asyncmy",
            username=self.mysql_user,
            password=self.mysql_password.get_secret_value(),
            host=self.mysql_host,
            port=self.mysql_port,
            database=self.mysql_database,
            query={"charset": "utf8mb4"},
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
