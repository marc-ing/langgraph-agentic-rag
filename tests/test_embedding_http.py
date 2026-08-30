import asyncio

import pytest

from app.core.http_json import JsonHttpResponse
from app.modules.retrieval.embedding import EmbeddingProviderError, HttpEmbeddingProvider


class FakeHttpClient:
    def __init__(self, body) -> None:
        self.body = body
        self.requests = []

    async def request(self, **kwargs):
        self.requests.append(kwargs)
        return JsonHttpResponse(status_code=200, body=self.body)


def provider(client: FakeHttpClient) -> HttpEmbeddingProvider:
    return HttpEmbeddingProvider(
        endpoint="https://embedding.example/v1/embeddings",
        api_key="secret-key",
        model="enterprise-embedding",
        dimension=3,
        revision="model-2026-08",
        timeout_seconds=5,
        http_client=client,
    )


def test_http_embedding_provider_preserves_response_index_order():
    async def scenario() -> None:
        client = FakeHttpClient(
            {
                "data": [
                    {"index": 1, "embedding": [0.4, 0.5, 0.6]},
                    {"index": 0, "embedding": [0.1, 0.2, 0.3]},
                ]
            }
        )
        result = await provider(client).embed_documents(("alpha", "beta"))

        assert result == ((0.1, 0.2, 0.3), (0.4, 0.5, 0.6))
        assert client.requests[0]["headers"] == {
            "Authorization": "Bearer secret-key"
        }
        assert client.requests[0]["json_body"] == {
            "model": "enterprise-embedding",
            "input": ["alpha", "beta"],
            "dimensions": 3,
        }

    asyncio.run(scenario())


def test_http_embedding_provider_rejects_dimension_mismatch():
    async def scenario() -> None:
        client = FakeHttpClient({"data": [{"index": 0, "embedding": [0.1]}]})
        with pytest.raises(EmbeddingProviderError, match="dimension"):
            await provider(client).embed_query("question")

    asyncio.run(scenario())


def test_http_embedding_provider_rejects_non_finite_values():
    async def scenario() -> None:
        client = FakeHttpClient(
            {"data": [{"index": 0, "embedding": [0.1, float("nan"), 0.3]}]}
        )
        with pytest.raises(EmbeddingProviderError, match="non-finite"):
            await provider(client).embed_query("question")

    asyncio.run(scenario())
