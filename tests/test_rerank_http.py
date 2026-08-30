import asyncio

import pytest

from app.core.http_json import JsonHttpResponse
from app.modules.retrieval.rerank import HttpRerankProvider, RerankProviderError


class FakeHttpClient:
    def __init__(self, body) -> None:
        self.body = body
        self.requests = []

    async def request(self, **kwargs):
        self.requests.append(kwargs)
        return JsonHttpResponse(status_code=200, body=self.body)


def provider(client: FakeHttpClient) -> HttpRerankProvider:
    return HttpRerankProvider(
        endpoint="https://rerank.example/v1/rerank",
        api_key="secret-key",
        model="enterprise-reranker",
        timeout_seconds=5,
        http_client=client,
    )


def test_http_reranker_preserves_provider_order_and_contract():
    async def scenario() -> None:
        client = FakeHttpClient(
            {
                "results": [
                    {"index": 1, "relevance_score": 0.98},
                    {"index": 0, "relevance_score": 0.62},
                ]
            }
        )
        result = await provider(client).rerank(
            query="项目何时交付？",
            documents=("普通说明", "项目十月交付"),
            top_n=2,
        )

        assert [(item.index, item.score) for item in result] == [
            (1, 0.98),
            (0, 0.62),
        ]
        assert client.requests[0]["headers"] == {
            "Authorization": "Bearer secret-key"
        }
        assert client.requests[0]["json_body"] == {
            "model": "enterprise-reranker",
            "query": "项目何时交付？",
            "documents": ["普通说明", "项目十月交付"],
            "top_n": 2,
            "return_documents": False,
        }

    asyncio.run(scenario())


def test_http_reranker_rejects_duplicate_or_non_finite_results():
    async def duplicate_scenario() -> None:
        client = FakeHttpClient(
            {
                "results": [
                    {"index": 0, "score": 1},
                    {"index": 0, "score": 0.5},
                ]
            }
        )
        with pytest.raises(RerankProviderError, match="index"):
            await provider(client).rerank(
                query="query",
                documents=("a", "b"),
                top_n=2,
            )

    async def non_finite_scenario() -> None:
        client = FakeHttpClient(
            {"results": [{"index": 0, "score": float("nan")}]}
        )
        with pytest.raises(RerankProviderError, match="finite"):
            await provider(client).rerank(
                query="query",
                documents=("a",),
                top_n=1,
            )

    asyncio.run(duplicate_scenario())
    asyncio.run(non_finite_scenario())
