from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import quote

from app.core.config import Settings
from app.core.http_json import AsyncJsonHttpClient, JsonHttpError
from app.modules.retrieval.sparse import SparseVector


class VectorStoreUnavailableError(RuntimeError):
    """Raised when Qdrant cannot safely serve an index operation."""


@dataclass(frozen=True)
class VectorPoint:
    id: str
    vector: Sequence[float]
    payload: dict[str, Any]
    sparse_vector: SparseVector | None = None


@dataclass(frozen=True)
class VectorSearchResult:
    id: str
    score: float
    payload: dict[str, Any]


class VectorStore(Protocol):
    async def ping(self) -> None: ...

    async def ensure_collection(self, *, dimension: int) -> None: ...

    async def upsert_points(self, points: Sequence[VectorPoint]) -> None: ...

    async def query(
        self,
        *,
        vector: Sequence[float],
        sparse_vector: SparseVector | None = None,
        knowledge_base_id: str,
        allowed_folder_ids: Sequence[str],
        limit: int,
    ) -> tuple[VectorSearchResult, ...]: ...

    async def delete_document_version(
        self,
        *,
        knowledge_base_id: str,
        document_id: str,
        document_version_id: str,
    ) -> None: ...

    async def delete_knowledge_base(self, *, knowledge_base_id: str) -> None: ...

    async def count_document_version(
        self,
        *,
        knowledge_base_id: str,
        document_id: str,
        document_version_id: str,
    ) -> int: ...


class QdrantVectorStore:
    def __init__(
        self,
        *,
        url: str,
        collection: str,
        api_key: str = "",
        timeout_seconds: float = 10,
        http_client: AsyncJsonHttpClient | None = None,
    ) -> None:
        self._url = url.rstrip("/")
        self._collection = collection
        self._api_key = api_key.strip()
        self._timeout_seconds = timeout_seconds
        self._http = http_client or AsyncJsonHttpClient()

    @property
    def collection(self) -> str:
        return self._collection

    async def ping(self) -> None:
        await self._request(method="GET", path="/collections")

    async def ensure_collection(self, *, dimension: int) -> None:
        if dimension <= 0:
            raise ValueError("Vector dimension must be positive")
        path = f"/collections/{quote(self._collection, safe='')}"
        try:
            existing = await self._request(method="GET", path=path)
        except VectorStoreUnavailableError as exc:
            if getattr(exc, "status_code", None) != 404:
                raise
            await self._request(
                method="PUT",
                path=path,
                body={
                    "vectors": {
                        "dense": {"size": dimension, "distance": "Cosine"},
                    },
                    "sparse_vectors": {
                        "sparse": {"index": {"on_disk": False}},
                    },
                },
            )
            existing = await self._request(method="GET", path=path)

        configured = self._collection_dimension(existing)
        if configured != dimension:
            raise VectorStoreUnavailableError(
                f"Qdrant collection dimension {configured} does not match {dimension}"
            )
        if not self._has_sparse_vector(existing):
            raise VectorStoreUnavailableError(
                "Qdrant collection does not contain the required sparse vector"
            )
        payload_schema = self._payload_schema(existing)
        for field_name in (
            "knowledge_base_id",
            "folder_scope_id",
            "document_id",
            "document_version_id",
        ):
            if field_name in payload_schema:
                continue
            await self._request(
                method="PUT",
                path=f"{path}/index?wait=true",
                body={"field_name": field_name, "field_schema": "keyword"},
            )

    async def upsert_points(self, points: Sequence[VectorPoint]) -> None:
        if not points:
            return
        await self._request(
            method="PUT",
            path=f"/collections/{quote(self._collection, safe='')}/points?wait=true",
            body={
                "points": [
                    {
                        "id": point.id,
                        "vector": {
                            "dense": list(point.vector),
                            **(
                                {
                                    "sparse": {
                                        "indices": list(point.sparse_vector.indices),
                                        "values": list(point.sparse_vector.values),
                                    }
                                }
                                if point.sparse_vector is not None
                                and point.sparse_vector.indices
                                else {}
                            ),
                        },
                        "payload": point.payload,
                    }
                    for point in points
                ]
            },
        )

    async def query(
        self,
        *,
        vector: Sequence[float],
        sparse_vector: SparseVector | None = None,
        knowledge_base_id: str,
        allowed_folder_ids: Sequence[str],
        limit: int,
    ) -> tuple[VectorSearchResult, ...]:
        if not allowed_folder_ids or limit <= 0:
            return ()
        permission_filter = {
            "must": [
                {
                    "key": "knowledge_base_id",
                    "match": {"value": knowledge_base_id},
                },
                {
                    "key": "folder_scope_id",
                    "match": {"any": list(allowed_folder_ids)},
                },
            ]
        }
        if sparse_vector is not None and sparse_vector.indices:
            query_body = {
                "prefetch": [
                    {
                        "query": list(vector),
                        "using": "dense",
                        "filter": permission_filter,
                        "limit": limit,
                    },
                    {
                        "query": {
                            "indices": list(sparse_vector.indices),
                            "values": list(sparse_vector.values),
                        },
                        "using": "sparse",
                        "filter": permission_filter,
                        "limit": limit,
                    },
                ],
                "query": {"fusion": "rrf"},
                "limit": limit,
                "with_payload": True,
                "with_vector": False,
            }
        else:
            query_body = {
                "query": list(vector),
                "using": "dense",
                "filter": permission_filter,
                "limit": limit,
                "with_payload": True,
                "with_vector": False,
            }
        payload = await self._request(
            method="POST",
            path=f"/collections/{quote(self._collection, safe='')}/points/query",
            body=query_body,
        )
        result = payload.get("result") if isinstance(payload, dict) else None
        items = result.get("points") if isinstance(result, dict) else result
        if not isinstance(items, list):
            raise VectorStoreUnavailableError("Qdrant query response is invalid")
        parsed: list[VectorSearchResult] = []
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("payload"), dict):
                raise VectorStoreUnavailableError("Qdrant query point is invalid")
            try:
                parsed.append(
                    VectorSearchResult(
                        id=str(item["id"]),
                        score=float(item["score"]),
                        payload=item["payload"],
                    )
                )
            except (KeyError, TypeError, ValueError) as exc:
                raise VectorStoreUnavailableError("Qdrant query point is invalid") from exc
        return tuple(parsed)

    async def delete_document_version(
        self,
        *,
        knowledge_base_id: str,
        document_id: str,
        document_version_id: str,
    ) -> None:
        await self._delete_filter(
            [
                self._match("knowledge_base_id", knowledge_base_id),
                self._match("document_id", document_id),
                self._match("document_version_id", document_version_id),
            ]
        )

    async def delete_knowledge_base(self, *, knowledge_base_id: str) -> None:
        await self._delete_filter([self._match("knowledge_base_id", knowledge_base_id)])

    async def count_document_version(
        self,
        *,
        knowledge_base_id: str,
        document_id: str,
        document_version_id: str,
    ) -> int:
        payload = await self._request(
            method="POST",
            path=(
                f"/collections/{quote(self._collection, safe='')}/points/count"
            ),
            body={
                "filter": {
                    "must": [
                        self._match("knowledge_base_id", knowledge_base_id),
                        self._match("document_id", document_id),
                        self._match("document_version_id", document_version_id),
                    ]
                },
                "exact": True,
            },
        )
        result = payload.get("result") if isinstance(payload, dict) else None
        count = result.get("count") if isinstance(result, dict) else None
        if not isinstance(count, int) or count < 0:
            raise VectorStoreUnavailableError("Qdrant count response is invalid")
        return count

    async def _delete_filter(self, must: list[dict[str, Any]]) -> None:
        try:
            await self._request(
                method="POST",
                path=f"/collections/{quote(self._collection, safe='')}/points/delete?wait=true",
                body={"filter": {"must": must}},
            )
        except VectorStoreUnavailableError as exc:
            # An index that has never been created is already physically clean.
            if getattr(exc, "status_code", None) != 404:
                raise

    @staticmethod
    def _match(key: str, value: str) -> dict[str, Any]:
        return {"key": key, "match": {"value": value}}

    async def _request(
        self,
        *,
        method: str,
        path: str,
        body: Any | None = None,
    ) -> Any:
        headers = {"api-key": self._api_key} if self._api_key else {}
        try:
            response = await self._http.request(
                method=method,
                url=f"{self._url}{path}",
                headers=headers,
                json_body=body,
                timeout_seconds=self._timeout_seconds,
            )
        except JsonHttpError as exc:
            error = VectorStoreUnavailableError(str(exc))
            error.status_code = exc.status_code  # type: ignore[attr-defined]
            raise error from exc
        if not isinstance(response.body, dict):
            raise VectorStoreUnavailableError("Qdrant returned an invalid response")
        status = response.body.get("status")
        if isinstance(status, dict) and status.get("error"):
            raise VectorStoreUnavailableError("Qdrant operation failed")
        return response.body

    @staticmethod
    def _collection_dimension(payload: Any) -> int:
        try:
            vectors = payload["result"]["config"]["params"]["vectors"]
            if isinstance(vectors, dict) and isinstance(vectors.get("dense"), dict):
                return int(vectors["dense"]["size"])
            if isinstance(vectors, dict) and "size" in vectors:
                return int(vectors["size"])
        except (KeyError, TypeError, ValueError):
            pass
        raise VectorStoreUnavailableError("Qdrant collection schema is invalid")

    @staticmethod
    def _has_sparse_vector(payload: Any) -> bool:
        try:
            sparse_vectors = payload["result"]["config"]["params"]["sparse_vectors"]
        except (KeyError, TypeError):
            return False
        return isinstance(sparse_vectors, dict) and "sparse" in sparse_vectors

    @staticmethod
    def _payload_schema(payload: Any) -> dict[str, Any]:
        try:
            schema = payload["result"].get("payload_schema", {})
        except (KeyError, TypeError):
            return {}
        return schema if isinstance(schema, dict) else {}


def build_vector_store(settings: Settings) -> VectorStore | None:
    if not settings.qdrant_enabled:
        return None
    return QdrantVectorStore(
        url=settings.qdrant_url,
        collection=settings.qdrant_collection,
        api_key=settings.qdrant_api_key.get_secret_value(),
        timeout_seconds=settings.qdrant_timeout_seconds,
    )
