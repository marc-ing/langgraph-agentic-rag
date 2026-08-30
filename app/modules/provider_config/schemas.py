from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator


ProviderMode = Literal["disabled", "http"]
ProviderKind = Literal["embedding", "rerank", "llm"]


class EmbeddingSettingsUpdate(BaseModel):
    provider: ProviderMode = "disabled"
    endpoint: str = Field(default="", max_length=2_048)
    api_key: str | None = Field(default=None, max_length=8_192)
    clear_api_key: bool = False
    model: str = Field(default="", max_length=256)
    dimension: int = Field(default=1_024, ge=1, le=65_536)
    revision: str = Field(default="v1", min_length=1, max_length=128)
    timeout_seconds: float = Field(default=30, ge=1, le=10 * 60)

    @field_validator("endpoint", "model", "revision")
    @classmethod
    def strip_text(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def validate_enabled_provider(self) -> "EmbeddingSettingsUpdate":
        _validate_secret_change(self.api_key, self.clear_api_key)
        if self.provider == "http":
            _validate_http_fields(self.endpoint, self.model, "Embedding")
        return self


class RerankSettingsUpdate(BaseModel):
    provider: ProviderMode = "disabled"
    endpoint: str = Field(default="", max_length=2_048)
    api_key: str | None = Field(default=None, max_length=8_192)
    clear_api_key: bool = False
    model: str = Field(default="", max_length=256)
    timeout_seconds: float = Field(default=20, ge=1, le=10 * 60)
    max_candidates: int = Field(default=50, ge=1, le=200)

    @field_validator("endpoint", "model")
    @classmethod
    def strip_text(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def validate_enabled_provider(self) -> "RerankSettingsUpdate":
        _validate_secret_change(self.api_key, self.clear_api_key)
        if self.provider == "http":
            _validate_http_fields(self.endpoint, self.model, "Rerank")
        return self


class LlmSettingsUpdate(BaseModel):
    provider: ProviderMode = "disabled"
    endpoint: str = Field(default="", max_length=2_048)
    api_key: str | None = Field(default=None, max_length=8_192)
    clear_api_key: bool = False
    model: str = Field(default="", max_length=256)
    timeout_seconds: float = Field(default=60, ge=1, le=15 * 60)
    max_output_tokens: int = Field(default=1_200, ge=64, le=16_384)
    temperature: float = Field(default=0.1, ge=0, le=1)

    @field_validator("endpoint", "model")
    @classmethod
    def strip_text(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def validate_enabled_provider(self) -> "LlmSettingsUpdate":
        _validate_secret_change(self.api_key, self.clear_api_key)
        if self.provider == "http":
            _validate_http_fields(self.endpoint, self.model, "LLM")
        return self


class ProviderSettingsUpdate(BaseModel):
    expected_configuration_version: int = Field(default=0, ge=0)
    embedding: EmbeddingSettingsUpdate
    rerank: RerankSettingsUpdate
    llm: LlmSettingsUpdate


class ProviderConnectionTestRequest(BaseModel):
    provider_kind: ProviderKind
    endpoint: str = Field(min_length=1, max_length=2_048)
    api_key: str | None = Field(default=None, max_length=8_192)
    use_saved_api_key: bool = True
    model: str = Field(min_length=1, max_length=256)
    timeout_seconds: float = Field(default=30, ge=1, le=120)
    dimension: int | None = Field(default=None, ge=1, le=65_536)

    @field_validator("endpoint", "model")
    @classmethod
    def strip_connection_text(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def validate_connection_fields(self) -> "ProviderConnectionTestRequest":
        _validate_http_fields(self.endpoint, self.model, self.provider_kind)
        if self.provider_kind == "embedding" and self.dimension is None:
            raise ValueError("Embedding dimension is required")
        return self


class StoredEmbeddingSettings(BaseModel):
    provider: ProviderMode
    endpoint: str
    model: str
    dimension: int
    revision: str
    timeout_seconds: float


class StoredRerankSettings(BaseModel):
    provider: ProviderMode
    endpoint: str
    model: str
    timeout_seconds: float
    max_candidates: int


class StoredLlmSettings(BaseModel):
    provider: ProviderMode
    endpoint: str
    model: str
    timeout_seconds: float
    max_output_tokens: int
    temperature: float


class StoredProviderSettings(BaseModel):
    schema_version: Literal[1] = 1
    embedding: StoredEmbeddingSettings
    rerank: StoredRerankSettings
    llm: StoredLlmSettings


def _validate_http_fields(endpoint: str, model: str, label: str) -> None:
    if not endpoint.startswith(("http://", "https://")):
        raise ValueError(f"{label} endpoint must be an http or https URL")
    if not model:
        raise ValueError(f"{label} model is required when enabled")


def _validate_secret_change(api_key: str | None, clear_api_key: bool) -> None:
    if clear_api_key and api_key and api_key.strip():
        raise ValueError("api_key and clear_api_key cannot be set together")
