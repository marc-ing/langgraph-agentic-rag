import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from app.core.config import Settings
from app.core.http_json import AsyncJsonHttpClient, JsonHttpError


class EmbeddingProviderError(RuntimeError):
    """Raised when the external embedding contract cannot be satisfied."""


@dataclass(frozen=True)
class EmbeddingDescriptor:
    provider: str
    model: str
    dimension: int
    revision: str


class EmbeddingProvider(Protocol):
    @property
    def descriptor(self) -> EmbeddingDescriptor: ...

    async def embed_documents(
        self,
        texts: Sequence[str],
    ) -> tuple[tuple[float, ...], ...]: ...

    async def embed_query(self, text: str) -> tuple[float, ...]: ...


class HttpEmbeddingProvider:
    """OpenAI-compatible external `/embeddings` provider."""

    def __init__(
        self,
        *,
        endpoint: str,
        api_key: str,
        model: str,
        dimension: int,
        revision: str,
        timeout_seconds: float,
        http_client: AsyncJsonHttpClient | None = None,
    ) -> None:
        if not endpoint.startswith(("http://", "https://")):
            raise ValueError("Embedding endpoint must be an HTTP URL")
        if not model.strip() or not revision.strip() or dimension <= 0:
            raise ValueError("Embedding model, revision, and dimension are required")
        self._endpoint = endpoint.rstrip("/")
        self._api_key = api_key.strip()
        self._timeout_seconds = timeout_seconds
        self._http = http_client or AsyncJsonHttpClient()
        self._descriptor = EmbeddingDescriptor(
            provider="http",
            model=model.strip(),
            dimension=dimension,
            revision=revision.strip(),
        )

    @property
    def descriptor(self) -> EmbeddingDescriptor:
        return self._descriptor

    async def embed_documents(
        self,
        texts: Sequence[str],
    ) -> tuple[tuple[float, ...], ...]:
        normalized = tuple(text for text in texts)
        if not normalized:
            return ()
        if any(not text.strip() for text in normalized):
            raise EmbeddingProviderError("Embedding input cannot be empty")
        headers = {}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        try:
            response = await self._http.request(
                method="POST",
                url=self._endpoint,
                headers=headers,
                json_body={
                    "model": self._descriptor.model,
                    "input": list(normalized),
                    "dimensions": self._descriptor.dimension,
                },
                timeout_seconds=self._timeout_seconds,
            )
        except JsonHttpError as exc:
            raise EmbeddingProviderError(str(exc)) from exc
        return self._parse_vectors(response.body, expected_count=len(normalized))

    async def embed_query(self, text: str) -> tuple[float, ...]:
        vectors = await self.embed_documents((text,))
        return vectors[0]

    def _parse_vectors(
        self,
        payload: Any,
        *,
        expected_count: int,
    ) -> tuple[tuple[float, ...], ...]:
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise EmbeddingProviderError("Embedding response does not contain data")
        indexed: dict[int, tuple[float, ...]] = {}
        for fallback_index, item in enumerate(payload["data"]):
            if not isinstance(item, dict) or not isinstance(item.get("embedding"), list):
                raise EmbeddingProviderError("Embedding response item is invalid")
            index = item.get("index", fallback_index)
            if not isinstance(index, int) or index < 0 or index >= expected_count:
                raise EmbeddingProviderError("Embedding response index is invalid")
            try:
                vector = tuple(float(value) for value in item["embedding"])
            except (TypeError, ValueError) as exc:
                raise EmbeddingProviderError("Embedding vector is not numeric") from exc
            if len(vector) != self._descriptor.dimension:
                raise EmbeddingProviderError("Embedding vector dimension does not match configuration")
            if not all(math.isfinite(value) for value in vector):
                raise EmbeddingProviderError("Embedding vector contains a non-finite value")
            if index in indexed:
                raise EmbeddingProviderError("Embedding response contains a duplicate index")
            indexed[index] = vector
        if set(indexed) != set(range(expected_count)):
            raise EmbeddingProviderError("Embedding response count does not match input")
        return tuple(indexed[index] for index in range(expected_count))


def build_embedding_provider(settings: Settings) -> EmbeddingProvider | None:
    if settings.embedding_provider == "disabled":
        return None
    return HttpEmbeddingProvider(
        endpoint=settings.embedding_endpoint,
        api_key=settings.embedding_api_key.get_secret_value(),
        model=settings.embedding_model,
        dimension=settings.embedding_dimension,
        revision=settings.embedding_revision,
        timeout_seconds=settings.embedding_timeout_seconds,
    )
