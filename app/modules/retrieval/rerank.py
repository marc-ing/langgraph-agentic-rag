import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from app.core.config import Settings
from app.core.http_json import AsyncJsonHttpClient, JsonHttpError


class RerankProviderError(RuntimeError):
    """Raised when the external rerank contract cannot be satisfied."""


@dataclass(frozen=True)
class RerankResult:
    index: int
    score: float


class RerankProvider(Protocol):
    @property
    def model(self) -> str: ...

    async def rerank(
        self,
        *,
        query: str,
        documents: Sequence[str],
        top_n: int,
    ) -> tuple[RerankResult, ...]: ...


class HttpRerankProvider:
    """Provider-neutral HTTP adapter for common `/rerank` contracts."""

    def __init__(
        self,
        *,
        endpoint: str,
        api_key: str,
        model: str,
        timeout_seconds: float,
        http_client: AsyncJsonHttpClient | None = None,
    ) -> None:
        if not endpoint.startswith(("http://", "https://")):
            raise ValueError("Rerank endpoint must be an HTTP URL")
        if not model.strip() or timeout_seconds <= 0:
            raise ValueError("Rerank model and timeout are required")
        self._endpoint = endpoint.rstrip("/")
        self._api_key = api_key.strip()
        self._model = model.strip()
        self._timeout_seconds = timeout_seconds
        self._http = http_client or AsyncJsonHttpClient()

    @property
    def model(self) -> str:
        return self._model

    async def rerank(
        self,
        *,
        query: str,
        documents: Sequence[str],
        top_n: int,
    ) -> tuple[RerankResult, ...]:
        if not query.strip() or not documents:
            return ()
        if top_n <= 0 or top_n > len(documents):
            raise ValueError("Rerank top_n must fit the candidate count")
        headers = {}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        try:
            response = await self._http.request(
                method="POST",
                url=self._endpoint,
                headers=headers,
                json_body={
                    "model": self._model,
                    "query": query,
                    "documents": list(documents),
                    "top_n": top_n,
                    "return_documents": False,
                },
                timeout_seconds=self._timeout_seconds,
            )
        except JsonHttpError as exc:
            raise RerankProviderError(str(exc)) from exc
        return self._parse_results(
            response.body,
            candidate_count=len(documents),
            top_n=top_n,
        )

    @staticmethod
    def _parse_results(
        payload: Any,
        *,
        candidate_count: int,
        top_n: int,
    ) -> tuple[RerankResult, ...]:
        raw_results = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(raw_results, list):
            raise RerankProviderError("Rerank response does not contain results")
        parsed: list[RerankResult] = []
        seen: set[int] = set()
        for item in raw_results:
            if not isinstance(item, dict):
                raise RerankProviderError("Rerank result is invalid")
            index = item.get("index")
            score = item.get("relevance_score", item.get("score"))
            if (
                not isinstance(index, int)
                or index < 0
                or index >= candidate_count
                or index in seen
            ):
                raise RerankProviderError("Rerank result index is invalid")
            try:
                numeric_score = float(score)
            except (TypeError, ValueError) as exc:
                raise RerankProviderError("Rerank score is invalid") from exc
            if not math.isfinite(numeric_score):
                raise RerankProviderError("Rerank score is not finite")
            seen.add(index)
            parsed.append(RerankResult(index=index, score=numeric_score))
        if not parsed or len(parsed) > top_n:
            raise RerankProviderError("Rerank result count is invalid")
        return tuple(parsed)


def build_rerank_provider(settings: Settings) -> RerankProvider | None:
    if settings.rerank_provider == "disabled":
        return None
    return HttpRerankProvider(
        endpoint=settings.rerank_endpoint,
        api_key=settings.rerank_api_key.get_secret_value(),
        model=settings.rerank_model,
        timeout_seconds=settings.rerank_timeout_seconds,
    )
