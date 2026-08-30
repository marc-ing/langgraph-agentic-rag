import asyncio
from io import BytesIO
import os
from uuid import uuid4

import pytest

from app.core.config import Settings
from app.modules.document.storage import MinioObjectStorage


pytestmark = pytest.mark.minio_integration


def test_real_minio_upload_stat_and_delete():
    if os.getenv("RAG_RUN_MINIO_TESTS") != "1":
        pytest.skip("set RAG_RUN_MINIO_TESTS=1 to run the MinIO integration test")

    async def scenario() -> None:
        storage = MinioObjectStorage(Settings())
        object_key = f"integration-tests/{uuid4()}.md"
        content = b"permission-aware-rag MinIO integration test"
        await storage.initialize()
        try:
            stored = await storage.put_object(
                object_key=object_key,
                data=BytesIO(content),
                length=len(content),
                content_type="text/markdown",
                metadata={"purpose": "integration-test"},
            )
            stat = await storage.stat_object(object_key=object_key)
            destination = BytesIO()
            downloaded = await storage.download_object(
                object_key=object_key,
                destination=destination,
            )

            assert stored.bucket == Settings().minio_bucket
            assert stat.size == len(content)
            assert stat.content_type == "text/markdown"
            assert downloaded.size == len(content)
            assert destination.getvalue() == content
        finally:
            await storage.remove_object(object_key=object_key)

    asyncio.run(scenario())
