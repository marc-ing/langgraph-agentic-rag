import base64
import hashlib
import time
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlsplit

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import DomainError
from app.modules.provider_config.models import ModelProviderSettings
from app.modules.provider_config.schemas import (
    ProviderSettingsUpdate,
    ProviderConnectionTestRequest,
    StoredEmbeddingSettings,
    StoredLlmSettings,
    StoredProviderSettings,
    StoredRerankSettings,
)
from app.core.http_json import AsyncJsonHttpClient
from app.modules.retrieval.embedding import (
    EmbeddingProviderError,
    HttpEmbeddingProvider,
)
from app.modules.retrieval.llm import AnswerEvidence, HttpLlmProvider, LlmProviderError
from app.modules.retrieval.rerank import HttpRerankProvider, RerankProviderError


class ProviderSettingsConflictError(DomainError):
    code = "PROVIDER_SETTINGS_VERSION_CONFLICT"


class ProviderSettingsEncryptionError(DomainError):
    code = "PROVIDER_SETTINGS_ENCRYPTION_ERROR"


class ProviderSettingsInvalidError(DomainError):
    code = "INVALID_PROVIDER_SETTINGS"


@dataclass(frozen=True)
class ResolvedEmbeddingSettings:
    provider: str
    endpoint: str
    api_key: str
    model: str
    dimension: int
    revision: str
    timeout_seconds: float


@dataclass(frozen=True)
class ResolvedRerankSettings:
    provider: str
    endpoint: str
    api_key: str
    model: str
    timeout_seconds: float
    max_candidates: int


@dataclass(frozen=True)
class ResolvedLlmSettings:
    provider: str
    endpoint: str
    api_key: str
    model: str
    timeout_seconds: float
    max_output_tokens: int
    temperature: float


@dataclass(frozen=True)
class ResolvedProviderSettings:
    source: str
    configuration_version: int
    updated_at: datetime | None
    updated_by: str | None
    embedding: ResolvedEmbeddingSettings
    rerank: ResolvedRerankSettings
    llm: ResolvedLlmSettings

    def public_dict(self) -> dict:
        return {
            "source": self.source,
            "configuration_version": self.configuration_version,
            "updated_at": self.updated_at,
            "updated_by": self.updated_by,
            "embedding": {
                "provider": self.embedding.provider,
                "endpoint": self.embedding.endpoint,
                "api_key_configured": bool(self.embedding.api_key),
                "model": self.embedding.model,
                "dimension": self.embedding.dimension,
                "revision": self.embedding.revision,
                "timeout_seconds": self.embedding.timeout_seconds,
            },
            "rerank": {
                "provider": self.rerank.provider,
                "endpoint": self.rerank.endpoint,
                "api_key_configured": bool(self.rerank.api_key),
                "model": self.rerank.model,
                "timeout_seconds": self.rerank.timeout_seconds,
                "max_candidates": self.rerank.max_candidates,
            },
            "llm": {
                "provider": self.llm.provider,
                "endpoint": self.llm.endpoint,
                "api_key_configured": bool(self.llm.api_key),
                "model": self.llm.model,
                "timeout_seconds": self.llm.timeout_seconds,
                "max_output_tokens": self.llm.max_output_tokens,
                "temperature": self.llm.temperature,
            },
        }


@dataclass(frozen=True)
class ProviderConnectionTestResult:
    provider_kind: str
    endpoint: str
    model: str
    ok: bool
    latency_ms: int
    message: str
    error_type: str | None = None

    def public_dict(self) -> dict:
        return {
            "provider_kind": self.provider_kind,
            "endpoint": self.endpoint,
            "model": self.model,
            "ok": self.ok,
            "latency_ms": self.latency_ms,
            "message": self.message,
            "error_type": self.error_type,
        }


class ProviderSecretCipher:
    def __init__(self, passphrase: str) -> None:
        if len(passphrase) < 32:
            raise ValueError("Provider settings encryption key must contain 32 characters")
        digest = hashlib.sha256(passphrase.encode("utf-8")).digest()
        self._fernet = Fernet(base64.urlsafe_b64encode(digest))
        self.fingerprint = hashlib.sha256(digest).hexdigest()[:16]

    def encrypt(self, value: str) -> str | None:
        normalized = value.strip()
        if not normalized:
            return None
        return self._fernet.encrypt(normalized.encode("utf-8")).decode("ascii")

    def decrypt(self, value: str | None) -> str:
        if not value:
            return ""
        try:
            return self._fernet.decrypt(value.encode("ascii")).decode("utf-8")
        except (InvalidToken, UnicodeError, ValueError) as exc:
            raise ProviderSettingsEncryptionError(
                "Stored provider credential cannot be decrypted"
            ) from exc


def cipher_from_settings(settings: Settings) -> ProviderSecretCipher:
    return ProviderSecretCipher(
        settings.provider_settings_encryption_key.get_secret_value()
    )


async def load_provider_settings(
    session: AsyncSession,
    *,
    settings: Settings,
    cipher: ProviderSecretCipher,
    lock: bool = False,
) -> ResolvedProviderSettings:
    statement = select(ModelProviderSettings).where(ModelProviderSettings.id == 1)
    if lock:
        statement = statement.with_for_update()
    row = await session.scalar(statement)
    if row is None:
        return settings_from_environment(settings)
    if row.encryption_key_fingerprint != cipher.fingerprint and any(
        (
            row.embedding_api_key_ciphertext,
            row.rerank_api_key_ciphertext,
            row.llm_api_key_ciphertext,
        )
    ):
        raise ProviderSettingsEncryptionError(
            "Provider settings encryption key does not match stored credentials"
        )
    try:
        stored = StoredProviderSettings.model_validate(row.config_json)
    except ValueError as exc:
        raise ProviderSettingsInvalidError(
            "Stored provider configuration is invalid"
        ) from exc
    return ResolvedProviderSettings(
        source="database",
        configuration_version=row.configuration_version,
        updated_at=row.updated_at,
        updated_by=row.updated_by,
        embedding=ResolvedEmbeddingSettings(
            **stored.embedding.model_dump(),
            api_key=cipher.decrypt(row.embedding_api_key_ciphertext),
        ),
        rerank=ResolvedRerankSettings(
            **stored.rerank.model_dump(),
            api_key=cipher.decrypt(row.rerank_api_key_ciphertext),
        ),
        llm=ResolvedLlmSettings(
            **stored.llm.model_dump(),
            api_key=cipher.decrypt(row.llm_api_key_ciphertext),
        ),
    )


async def save_provider_settings(
    session: AsyncSession,
    *,
    settings: Settings,
    cipher: ProviderSecretCipher,
    payload: ProviderSettingsUpdate,
    updated_by: str,
) -> ResolvedProviderSettings:
    current = await load_provider_settings(
        session,
        settings=settings,
        cipher=cipher,
        lock=True,
    )
    if payload.expected_configuration_version != current.configuration_version:
        raise ProviderSettingsConflictError()
    _validate_environment_policy(payload, settings)

    embedding_key = _updated_secret(
        payload.embedding.api_key,
        payload.embedding.clear_api_key,
        current.embedding.api_key,
    )
    rerank_key = _updated_secret(
        payload.rerank.api_key,
        payload.rerank.clear_api_key,
        current.rerank.api_key,
    )
    llm_key = _updated_secret(
        payload.llm.api_key,
        payload.llm.clear_api_key,
        current.llm.api_key,
    )
    stored = StoredProviderSettings(
        embedding=StoredEmbeddingSettings(
            provider=payload.embedding.provider,
            endpoint=payload.embedding.endpoint,
            model=payload.embedding.model,
            dimension=payload.embedding.dimension,
            revision=payload.embedding.revision,
            timeout_seconds=payload.embedding.timeout_seconds,
        ),
        rerank=StoredRerankSettings(
            provider=payload.rerank.provider,
            endpoint=payload.rerank.endpoint,
            model=payload.rerank.model,
            timeout_seconds=payload.rerank.timeout_seconds,
            max_candidates=payload.rerank.max_candidates,
        ),
        llm=StoredLlmSettings(
            provider=payload.llm.provider,
            endpoint=payload.llm.endpoint,
            model=payload.llm.model,
            timeout_seconds=payload.llm.timeout_seconds,
            max_output_tokens=payload.llm.max_output_tokens,
            temperature=payload.llm.temperature,
        ),
    )
    row = await session.get(ModelProviderSettings, 1)
    next_version = current.configuration_version + 1
    if row is None:
        row = ModelProviderSettings(id=1)
        session.add(row)
    row.config_json = stored.model_dump(mode="json")
    row.embedding_api_key_ciphertext = cipher.encrypt(embedding_key)
    row.rerank_api_key_ciphertext = cipher.encrypt(rerank_key)
    row.llm_api_key_ciphertext = cipher.encrypt(llm_key)
    row.encryption_key_fingerprint = cipher.fingerprint
    row.configuration_version = next_version
    row.updated_by = updated_by
    await session.flush()
    return await load_provider_settings(
        session,
        settings=settings,
        cipher=cipher,
    )


async def probe_provider_connection(
    session: AsyncSession,
    *,
    settings: Settings,
    cipher: ProviderSecretCipher,
    payload: ProviderConnectionTestRequest,
    http_client: AsyncJsonHttpClient | None = None,
) -> ProviderConnectionTestResult:
    """Test a draft endpoint without saving it or returning its credential."""
    _validate_endpoint_policy(payload.endpoint, settings)
    current = await load_provider_settings(
        session,
        settings=settings,
        cipher=cipher,
    )
    api_key = (payload.api_key or "").strip()
    if not api_key and payload.use_saved_api_key:
        api_key = getattr(current, payload.provider_kind).api_key

    started = time.perf_counter()
    try:
        if payload.provider_kind == "embedding":
            provider = HttpEmbeddingProvider(
                endpoint=payload.endpoint,
                api_key=api_key,
                model=payload.model,
                dimension=payload.dimension or 1,
                revision="connection-test",
                timeout_seconds=payload.timeout_seconds,
                http_client=http_client,
            )
            await provider.embed_query("企业知识库连接测试")
        elif payload.provider_kind == "rerank":
            provider = HttpRerankProvider(
                endpoint=payload.endpoint,
                api_key=api_key,
                model=payload.model,
                timeout_seconds=payload.timeout_seconds,
                http_client=http_client,
            )
            await provider.rerank(
                query="企业知识库连接测试",
                documents=("这是一条用于验证重排序接口的最小测试文档。",),
                top_n=1,
            )
        else:
            provider = HttpLlmProvider(
                endpoint=payload.endpoint,
                api_key=api_key,
                model=payload.model,
                timeout_seconds=payload.timeout_seconds,
                max_output_tokens=64,
                temperature=0,
                http_client=http_client,
            )
            await provider.generate_answer(
                question="测试连接是否成功？",
                evidence=(
                    AnswerEvidence(
                        ordinal=1,
                        document_name="connection-test.md",
                        version_number=1,
                        location_label="第 1 行",
                        text="连接测试成功。",
                    ),
                ),
            )
    except (EmbeddingProviderError, RerankProviderError, LlmProviderError) as exc:
        return ProviderConnectionTestResult(
            provider_kind=payload.provider_kind,
            endpoint=payload.endpoint,
            model=payload.model,
            ok=False,
            latency_ms=round((time.perf_counter() - started) * 1_000),
            message=_connection_error_message(str(exc)),
            error_type=type(exc).__name__,
        )
    return ProviderConnectionTestResult(
        provider_kind=payload.provider_kind,
        endpoint=payload.endpoint,
        model=payload.model,
        ok=True,
        latency_ms=round((time.perf_counter() - started) * 1_000),
        message="接口请求与响应格式验证成功",
    )


def settings_from_environment(settings: Settings) -> ResolvedProviderSettings:
    return ResolvedProviderSettings(
        source="environment",
        configuration_version=0,
        updated_at=None,
        updated_by=None,
        embedding=ResolvedEmbeddingSettings(
            provider=settings.embedding_provider,
            endpoint=settings.embedding_endpoint,
            api_key=settings.embedding_api_key.get_secret_value(),
            model=settings.embedding_model,
            dimension=settings.embedding_dimension,
            revision=settings.embedding_revision,
            timeout_seconds=settings.embedding_timeout_seconds,
        ),
        rerank=ResolvedRerankSettings(
            provider=settings.rerank_provider,
            endpoint=settings.rerank_endpoint,
            api_key=settings.rerank_api_key.get_secret_value(),
            model=settings.rerank_model,
            timeout_seconds=settings.rerank_timeout_seconds,
            max_candidates=settings.rerank_max_candidates,
        ),
        llm=ResolvedLlmSettings(
            provider=settings.llm_provider,
            endpoint=settings.llm_endpoint,
            api_key=settings.llm_api_key.get_secret_value(),
            model=settings.llm_model,
            timeout_seconds=settings.llm_timeout_seconds,
            max_output_tokens=settings.llm_max_output_tokens,
            temperature=settings.llm_temperature,
        ),
    )


def _updated_secret(replacement: str | None, clear: bool, current: str) -> str:
    if clear:
        return ""
    if replacement is None or not replacement.strip():
        return current
    return replacement.strip()


def _validate_environment_policy(
    payload: ProviderSettingsUpdate,
    settings: Settings,
) -> None:
    if payload.embedding.provider == "http" and not settings.qdrant_enabled:
        raise ProviderSettingsInvalidError(
            "Qdrant must be enabled before Embedding can be enabled"
        )
    for provider in (payload.embedding, payload.rerank, payload.llm):
        if provider.provider == "disabled":
            continue
        _validate_endpoint_policy(provider.endpoint, settings)


def _validate_endpoint_policy(endpoint: str, settings: Settings) -> None:
    parsed = urlsplit(endpoint)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        raise ProviderSettingsInvalidError("Provider endpoint URL is invalid")
    if settings.app_env == "production" and parsed.scheme != "https":
        raise ProviderSettingsInvalidError(
            "Production provider endpoints must use HTTPS"
        )


def _connection_error_message(message: str) -> str:
    if "returned 401" in message or "returned 403" in message:
        return "服务拒绝认证，请检查 API Key 是否正确且有权使用该模型"
    if "returned 404" in message:
        return "服务返回 HTTP 404，请检查 Endpoint 是否包含完整接口路径"
    if "returned 429" in message:
        return "服务返回 HTTP 429，请检查配额或稍后重试"
    if "unavailable" in message:
        return "无法连接服务或请求超时，请检查 Endpoint、网络和超时设置"
    return "已连接服务，但响应格式或模型参数与当前适配器不兼容"
