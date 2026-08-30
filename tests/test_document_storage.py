import asyncio
from io import BytesIO
from types import SimpleNamespace

import pytest

from app.core.config import Settings
from app.modules.document.storage import (
    MinioObjectStorage,
    ObjectStorageUnavailableError,
)


class FakeMinioClient:
    def __init__(self, *, bucket_exists: bool = True, fail: bool = False) -> None:
        self.exists = bucket_exists
        self.fail = fail
        self.created_buckets: list[tuple[str, str | None]] = []
        self.objects: dict[tuple[str, str], bytes] = {}

    def bucket_exists(self, bucket: str) -> bool:
        if self.fail:
            raise RuntimeError("storage unavailable")
        return self.exists

    def make_bucket(self, bucket: str, *, location: str | None = None) -> None:
        if self.fail:
            raise RuntimeError("storage unavailable")
        self.exists = True
        self.created_buckets.append((bucket, location))

    def put_object(
        self,
        bucket: str,
        object_key: str,
        data: BytesIO,
        length: int,
        *,
        content_type: str,
        metadata: dict[str, str] | None,
    ):
        if self.fail:
            raise RuntimeError("storage unavailable")
        self.objects[(bucket, object_key)] = data.read(length)
        return SimpleNamespace(etag="test-etag", version_id=None)

    def remove_object(self, bucket: str, object_key: str) -> None:
        if self.fail:
            raise RuntimeError("storage unavailable")
        self.objects.pop((bucket, object_key), None)

    def stat_object(self, bucket: str, object_key: str):
        if self.fail:
            raise RuntimeError("storage unavailable")
        content = self.objects[(bucket, object_key)]
        return SimpleNamespace(
            size=len(content),
            content_type="application/pdf",
            etag="test-etag",
        )

    def get_object(self, bucket: str, object_key: str):
        if self.fail:
            raise RuntimeError("storage unavailable")

        class Response(BytesIO):
            def release_conn(self) -> None:
                return None

        return Response(self.objects[(bucket, object_key)])


def settings(**overrides) -> Settings:
    return Settings(_env_file=None, app_env="test", **overrides)


def test_initialize_creates_missing_bucket_when_enabled():
    async def scenario() -> None:
        client = FakeMinioClient(bucket_exists=False)
        storage = MinioObjectStorage(settings(), client=client)

        await storage.initialize()
        await storage.ping()

        assert client.created_buckets == [("permission-rag-documents", None)]

    asyncio.run(scenario())


def test_initialize_fails_when_bucket_is_missing_and_creation_is_disabled():
    async def scenario() -> None:
        storage = MinioObjectStorage(
            settings(minio_auto_create_bucket=False),
            client=FakeMinioClient(bucket_exists=False),
        )

        with pytest.raises(ObjectStorageUnavailableError):
            await storage.initialize()

    asyncio.run(scenario())


def test_put_and_remove_object_use_configured_bucket():
    async def scenario() -> None:
        client = FakeMinioClient()
        storage = MinioObjectStorage(settings(), client=client)
        content = b"permission-aware-rag"

        result = await storage.put_object(
            object_key="kb/document/version.pdf",
            data=BytesIO(content),
            length=len(content),
            content_type="application/pdf",
            metadata={"sha256": "a" * 64},
        )

        assert result.bucket == "permission-rag-documents"
        assert result.object_key == "kb/document/version.pdf"
        assert result.etag == "test-etag"
        assert client.objects[(result.bucket, result.object_key)] == content

        stat = await storage.stat_object(object_key=result.object_key)
        assert stat.size == len(content)
        assert stat.content_type == "application/pdf"

        destination = BytesIO()
        downloaded = await storage.download_object(
            object_key=result.object_key,
            destination=destination,
        )
        assert downloaded.size == len(content)
        assert destination.getvalue() == content

        await storage.remove_object(object_key=result.object_key)
        assert client.objects == {}

    asyncio.run(scenario())


def test_sdk_errors_are_mapped_without_leaking_credentials():
    async def scenario() -> None:
        storage = MinioObjectStorage(settings(), client=FakeMinioClient(fail=True))

        with pytest.raises(ObjectStorageUnavailableError) as captured:
            await storage.ping()

        assert "minioadmin" not in str(captured.value).lower()

    asyncio.run(scenario())
