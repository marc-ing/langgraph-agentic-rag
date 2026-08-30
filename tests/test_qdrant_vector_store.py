import asyncio

from app.core.http_json import JsonHttpError, JsonHttpResponse
from app.modules.retrieval.qdrant import QdrantVectorStore, VectorPoint
from app.modules.retrieval.sparse import SparseVector


class FakeQdrantHttpClient:
    def __init__(self, *, collection_exists: bool) -> None:
        self.collection_exists = collection_exists
        self.requests = []
        self.payload_schema = {}

    async def request(self, **kwargs):
        self.requests.append(kwargs)
        url = kwargs["url"]
        method = kwargs["method"]
        if url.endswith("/collections/permission_rag_chunks_v1") and method == "GET":
            if not self.collection_exists:
                raise JsonHttpError("not found", status_code=404)
            return JsonHttpResponse(
                200,
                {
                    "status": "ok",
                    "result": {
                        "config": {
                            "params": {
                                "vectors": {
                                    "dense": {"size": 3, "distance": "Cosine"}
                                },
                                "sparse_vectors": {"sparse": {"index": {}}},
                            }
                        },
                        "payload_schema": self.payload_schema,
                    },
                },
            )
        if url.endswith("/collections/permission_rag_chunks_v1") and method == "PUT":
            self.collection_exists = True
            return JsonHttpResponse(200, {"status": "ok", "result": True})
        if "/index?wait=true" in url:
            self.payload_schema[kwargs["json_body"]["field_name"]] = {
                "data_type": "keyword"
            }
            return JsonHttpResponse(200, {"status": "ok", "result": True})
        if url.endswith("/points/query"):
            return JsonHttpResponse(
                200,
                {
                    "status": "ok",
                    "result": {
                        "points": [
                            {
                                "id": "chunk-1",
                                "score": 0.91,
                                "payload": {"folder_scope_id": "folder-a"},
                            }
                        ]
                    },
                },
            )
        if url.endswith("/points/count"):
            return JsonHttpResponse(
                200,
                {"status": "ok", "result": {"count": 7}},
            )
        return JsonHttpResponse(200, {"status": "ok", "result": True})


def store(client: FakeQdrantHttpClient) -> QdrantVectorStore:
    return QdrantVectorStore(
        url="http://qdrant:6333",
        collection="permission_rag_chunks_v1",
        timeout_seconds=3,
        http_client=client,
    )


def test_ensure_collection_creates_schema_and_keyword_payload_indexes():
    async def scenario() -> None:
        client = FakeQdrantHttpClient(collection_exists=False)
        await store(client).ensure_collection(dimension=3)

        create_request = next(
            request
            for request in client.requests
            if request["method"] == "PUT"
            and request["url"].endswith("/permission_rag_chunks_v1")
        )
        assert create_request["json_body"] == {
            "vectors": {"dense": {"size": 3, "distance": "Cosine"}},
            "sparse_vectors": {"sparse": {"index": {"on_disk": False}}},
        }
        assert set(client.payload_schema) == {
            "knowledge_base_id",
            "folder_scope_id",
            "document_id",
            "document_version_id",
        }

    asyncio.run(scenario())


def test_query_always_contains_knowledge_base_and_allowed_scope_filter():
    async def scenario() -> None:
        client = FakeQdrantHttpClient(collection_exists=True)
        vector_store = store(client)
        result = await vector_store.query(
            vector=(0.1, 0.2, 0.3),
            sparse_vector=SparseVector((10, 20), (0.6, 0.8)),
            knowledge_base_id="kb-1",
            allowed_folder_ids=("folder-a", "folder-b"),
            limit=20,
        )

        assert result[0].id == "chunk-1"
        query_request = client.requests[-1]
        expected_filter = {
            "must": [
                {"key": "knowledge_base_id", "match": {"value": "kb-1"}},
                {
                    "key": "folder_scope_id",
                    "match": {"any": ["folder-a", "folder-b"]},
                },
            ]
        }
        assert query_request["json_body"]["query"] == {"fusion": "rrf"}
        assert len(query_request["json_body"]["prefetch"]) == 2
        assert all(
            prefetch["filter"] == expected_filter
            for prefetch in query_request["json_body"]["prefetch"]
        )
        assert {
            prefetch["using"] for prefetch in query_request["json_body"]["prefetch"]
        } == {"dense", "sparse"}

    asyncio.run(scenario())


def test_upsert_payload_does_not_modify_application_fields():
    async def scenario() -> None:
        client = FakeQdrantHttpClient(collection_exists=True)
        vector_store = store(client)
        payload = {"folder_scope_id": "folder-a", "text": "safe"}
        await vector_store.upsert_points(
            (
                VectorPoint(
                    id="chunk-1",
                    vector=(1.0, 0.0, 0.0),
                    payload=payload,
                    sparse_vector=SparseVector((10,), (1.0,)),
                ),
            )
        )

        request = client.requests[-1]
        assert request["json_body"]["points"][0]["payload"] == payload
        assert request["json_body"]["points"][0]["vector"] == {
            "dense": [1.0, 0.0, 0.0],
            "sparse": {"indices": [10], "values": [1.0]},
        }

    asyncio.run(scenario())


def test_delete_is_idempotent_when_collection_does_not_exist():
    class MissingCollectionClient:
        async def request(self, **kwargs):
            raise JsonHttpError("not found", status_code=404)

    async def scenario() -> None:
        vector_store = QdrantVectorStore(
            url="http://qdrant:6333",
            collection="missing",
            http_client=MissingCollectionClient(),
        )
        await vector_store.delete_knowledge_base(knowledge_base_id="kb-1")
        await vector_store.delete_document_version(
            knowledge_base_id="kb-1",
            document_id="document-1",
            document_version_id="version-1",
        )

    asyncio.run(scenario())


def test_count_document_version_uses_exact_three_part_scope_filter():
    async def scenario() -> None:
        client = FakeQdrantHttpClient(collection_exists=True)
        count = await store(client).count_document_version(
            knowledge_base_id="kb-1",
            document_id="document-1",
            document_version_id="version-1",
        )
        assert count == 7
        request = client.requests[-1]
        assert request["json_body"] == {
            "filter": {
                "must": [
                    {"key": "knowledge_base_id", "match": {"value": "kb-1"}},
                    {"key": "document_id", "match": {"value": "document-1"}},
                    {
                        "key": "document_version_id",
                        "match": {"value": "version-1"},
                    },
                ]
            },
            "exact": True,
        }

    asyncio.run(scenario())
