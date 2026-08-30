import asyncio
import os
from uuid import uuid4

import httpx2 as httpx
import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.core.database import Database
from app.main import create_app
from app.modules.document.models import DocumentVersion
from app.modules.document.storage import ObjectStorageUnavailableError
from app.modules.knowledge.models import KnowledgeBase
from app.modules.knowledge.service import delete_knowledge_base


pytestmark = [pytest.mark.integration, pytest.mark.minio_integration]


def test_admin_document_upload_version_list_and_delete_flow():
    if os.getenv("RAG_RUN_DB_TESTS") != "1":
        pytest.skip("set RAG_RUN_DB_TESTS=1 to run the MySQL integration test")
    if os.getenv("RAG_RUN_MINIO_TESTS") != "1":
        pytest.skip("set RAG_RUN_MINIO_TESTS=1 to run the MinIO integration test")

    async def scenario() -> None:
        suffix = uuid4().hex
        settings = Settings(
            _env_file=None,
            app_env="test",
            admin_username="document-api-admin",
            admin_password="document-api-password",
            admin_session_secret=f"document-api-session-secret-{suffix}",
            document_max_upload_bytes=64,
        )
        database = Database(settings)
        app = create_app(settings, database=database)
        transport = httpx.ASGITransport(app=app)
        knowledge_base_id: str | None = None
        try:
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
            ) as client:
                login = await client.post(
                    "/api/v1/auth/login",
                    json={
                        "username": settings.admin_username,
                        "password": "document-api-password",
                    },
                )
                assert login.status_code == 200
                headers = {"X-CSRF-Token": login.json()["data"]["csrf_token"]}

                create_kb = await client.post(
                    "/api/v1/admin/knowledge-bases",
                    headers=headers,
                    json={
                        "name": f"document-api-{suffix}",
                        "root_name": "共享知识库",
                    },
                )
                assert create_kb.status_code == 201
                knowledge_base_id = create_kb.json()["data"]["knowledge_base"]["id"]
                root_id = create_kb.json()["data"]["root_folder"]["id"]

                create_folder = await client.post(
                    f"/api/v1/admin/knowledge-bases/{knowledge_base_id}/folders",
                    headers=headers,
                    json={"parent_id": root_id, "name": "研发"},
                )
                assert create_folder.status_code == 201
                folder_id = create_folder.json()["data"]["folder_id"]

                root_upload = await client.post(
                    f"/api/v1/admin/knowledge-bases/{knowledge_base_id}/folders/{root_id}/documents",
                    headers=headers,
                    files={"file": ("root.pdf", b"root", "application/pdf")},
                )
                assert root_upload.status_code == 403
                assert root_upload.json()["error"]["code"] == "ROOT_FOLDER_UPLOAD_FORBIDDEN"

                unsupported = await client.post(
                    f"/api/v1/admin/knowledge-bases/{knowledge_base_id}/folders/{folder_id}/documents",
                    headers=headers,
                    files={"file": ("notes.txt", b"notes", "text/plain")},
                )
                assert unsupported.status_code == 422
                assert unsupported.json()["error"]["code"] == "UNSUPPORTED_DOCUMENT_TYPE"

                too_large = await client.post(
                    f"/api/v1/admin/knowledge-bases/{knowledge_base_id}/folders/{folder_id}/documents",
                    headers=headers,
                    files={"file": ("large.pdf", b"x" * 65, "application/pdf")},
                )
                assert too_large.status_code == 413
                assert too_large.json()["error"]["code"] == "DOCUMENT_TOO_LARGE"

                uploaded = await client.post(
                    f"/api/v1/admin/knowledge-bases/{knowledge_base_id}/folders/{folder_id}/documents",
                    headers=headers,
                    files={
                        "file": (
                            "研发手册.pdf",
                            b"first API version",
                            "application/pdf",
                        )
                    },
                )
                assert uploaded.status_code == 201
                document_id = uploaded.json()["data"]["id"]
                assert uploaded.json()["data"]["current_version_number"] == 1
                assert uploaded.json()["data"]["pending_ocr_count"] == 0
                assert uploaded.json()["data"]["completed_ocr_count"] == 0
                assert uploaded.json()["data"]["ocr_provider"] is None
                assert uploaded.json()["data"]["content_version"] == 3

                listed = await client.get(
                    f"/api/v1/admin/knowledge-bases/{knowledge_base_id}/documents",
                    params={"folder_id": folder_id},
                )
                assert listed.status_code == 200
                assert len(listed.json()["data"]) == 1
                assert listed.json()["data"][0]["name"] == "研发手册.pdf"
                assert listed.json()["data"][0]["ingestion_status"] == "PENDING"
                assert listed.json()["data"][0]["pending_ocr_count"] == 0
                assert listed.json()["data"][0]["completed_ocr_count"] == 0
                assert listed.json()["data"][0]["ocr_provider"] is None

                new_version = await client.post(
                    f"/api/v1/admin/knowledge-bases/{knowledge_base_id}/documents/{document_id}/versions",
                    headers=headers,
                    files={
                        "file": (
                            "研发手册-v2.pdf",
                            b"second API version",
                            "application/pdf",
                        )
                    },
                )
                assert new_version.status_code == 201
                assert new_version.json()["data"]["current_version_number"] == 2
                assert new_version.json()["data"]["pending_ocr_count"] == 0
                assert new_version.json()["data"]["completed_ocr_count"] == 0
                assert new_version.json()["data"]["content_version"] == 4

                current = await client.get(
                    f"/api/v1/admin/knowledge-bases/{knowledge_base_id}/documents"
                )
                assert len(current.json()["data"]) == 1
                assert current.json()["data"][0]["current_version_number"] == 2
                assert current.json()["data"][0]["original_filename"] == "研发手册-v2.pdf"

                deleted = await client.delete(
                    f"/api/v1/admin/knowledge-bases/{knowledge_base_id}/documents/{document_id}",
                    headers=headers,
                )
                assert deleted.status_code == 200
                assert deleted.json()["data"]["cleanup_succeeded"] == 2
                assert deleted.json()["data"]["cleanup_pending"] == 0
                assert deleted.json()["data"]["content_version"] == 5

                after_delete = await client.get(
                    f"/api/v1/admin/knowledge-bases/{knowledge_base_id}/documents"
                )
                assert after_delete.status_code == 200
                assert after_delete.json()["data"] == []

                active_before_kb_delete = await client.post(
                    f"/api/v1/admin/knowledge-bases/{knowledge_base_id}/folders/{folder_id}/documents",
                    headers=headers,
                    files={
                        "file": (
                            "随知识库删除.md",
                            b"knowledge base cleanup",
                            "text/markdown",
                        )
                    },
                )
                assert active_before_kb_delete.status_code == 201
                async with database.session_factory() as session:
                    active_object_key = await session.scalar(
                        select(DocumentVersion.storage_object_key).where(
                            DocumentVersion.id
                            == active_before_kb_delete.json()["data"]["version_id"]
                        )
                    )
                assert active_object_key is not None

                delete_kb = await client.delete(
                    f"/api/v1/admin/knowledge-bases/{knowledge_base_id}",
                    headers=headers,
                )
                assert delete_kb.status_code == 200
                assert delete_kb.json()["data"]["deleted_folder_count"] == 2
                with pytest.raises(ObjectStorageUnavailableError):
                    await app.state.object_storage.stat_object(
                        object_key=active_object_key,
                    )
        finally:
            if knowledge_base_id is not None:
                async with database.session_factory() as session:
                    object_keys = tuple(
                        (
                            await session.scalars(
                                select(DocumentVersion.storage_object_key).where(
                                    DocumentVersion.knowledge_base_id
                                    == knowledge_base_id,
                                )
                            )
                        ).all()
                    )
                for object_key in object_keys:
                    await app.state.object_storage.remove_object(
                        object_key=object_key,
                    )
                async with database.session() as session:
                    if await session.get(KnowledgeBase, knowledge_base_id) is not None:
                        await delete_knowledge_base(
                            session,
                            knowledge_base_id=knowledge_base_id,
                        )
            await database.dispose()

    asyncio.run(scenario())
