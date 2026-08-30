import asyncio
import os
from uuid import uuid4

import httpx2 as httpx
import pytest
from sqlalchemy import delete, func, select, update

from app.core.config import Settings
from app.core.database import Database
from app.main import create_app
from app.modules.identity.models import GroupMember, KnowledgeUser, UserGroup
from app.modules.knowledge.models import Folder, FolderClosure, KnowledgeBase
from app.modules.permission.models import FolderGroupGrant, FolderUserGrant


pytestmark = pytest.mark.integration


def test_admin_api_full_permission_management_flow():
    if os.getenv("RAG_RUN_DB_TESTS") != "1":
        pytest.skip("set RAG_RUN_DB_TESTS=1 to run MySQL integration tests")

    async def scenario() -> None:
        suffix = uuid4().hex
        kb_name = f"api-kb-{suffix}"
        username = f"api-user-{suffix}"
        group_name = f"api-group-{suffix}"
        settings = Settings(
            _env_file=None,
            app_env="test",
            admin_username="api-admin",
            admin_password="api-password",
            admin_session_secret=f"api-session-secret-{suffix}",
        )
        database = Database(settings)
        app = create_app(settings, database=database)
        transport = httpx.ASGITransport(app=app)

        knowledge_base_id: str | None = None
        user_id: str | None = None
        group_id: str | None = None
        try:
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
            ) as client:
                login = await client.post(
                    "/api/v1/auth/login",
                    json={"username": "api-admin", "password": "api-password"},
                )
                assert login.status_code == 200
                csrf = login.json()["data"]["csrf_token"]
                write_headers = {"X-CSRF-Token": csrf}

                create_kb = await client.post(
                    "/api/v1/admin/knowledge-bases",
                    headers=write_headers,
                    json={"name": kb_name, "root_name": "共享知识库"},
                )
                assert create_kb.status_code == 201
                knowledge_base_id = create_kb.json()["data"]["knowledge_base"]["id"]
                root_id = create_kb.json()["data"]["root_folder"]["id"]

                async def create_folder(parent_id: str, name: str) -> str:
                    response = await client.post(
                        f"/api/v1/admin/knowledge-bases/{knowledge_base_id}/folders",
                        headers=write_headers,
                        json={"parent_id": parent_id, "name": name},
                    )
                    assert response.status_code == 201
                    return response.json()["data"]["folder_id"]

                research_id = await create_folder(root_id, "研发")
                project_id = await create_folder(research_id, "项目A")
                finance_id = await create_folder(root_id, "财务")

                create_user = await client.post(
                    "/api/v1/admin/users",
                    headers=write_headers,
                    json={"username": username, "display_name": "API 演示用户"},
                )
                assert create_user.status_code == 201
                user_id = create_user.json()["data"]["id"]

                create_group = await client.post(
                    "/api/v1/admin/groups",
                    headers=write_headers,
                    json={"name": group_name, "description": "研发部"},
                )
                assert create_group.status_code == 201
                group_id = create_group.json()["data"]["id"]

                membership = await client.post(
                    f"/api/v1/admin/groups/{group_id}/members",
                    headers=write_headers,
                    json={"user_id": user_id},
                )
                assert membership.status_code == 200
                assert membership.json()["data"]["changed"] is True

                root_grant = await client.post(
                    f"/api/v1/admin/knowledge-bases/{knowledge_base_id}/grants",
                    headers=write_headers,
                    json={
                        "principal_type": "USER",
                        "principal_id": user_id,
                        "folder_id": root_id,
                    },
                )
                assert root_grant.status_code == 403
                assert root_grant.json()["error"]["code"] == "ROOT_FOLDER_GRANT_FORBIDDEN"

                group_grant = await client.post(
                    f"/api/v1/admin/knowledge-bases/{knowledge_base_id}/grants",
                    headers=write_headers,
                    json={
                        "principal_type": "GROUP",
                        "principal_id": group_id,
                        "folder_id": research_id,
                    },
                )
                assert group_grant.status_code == 200
                assert group_grant.json()["data"] == {
                    "changed": True,
                    "permission_version": 5,
                }

                preview = await client.get(
                    f"/api/v1/admin/knowledge-bases/{knowledge_base_id}/authorization/{user_id}"
                )
                assert preview.status_code == 200
                assert set(preview.json()["data"]["allowed_folder_ids"]) == {
                    research_id,
                    project_id,
                }
                assert finance_id not in preview.json()["data"]["allowed_folder_ids"]
                assert root_id not in preview.json()["data"]["allowed_folder_ids"]

                direct_grant = await client.post(
                    f"/api/v1/admin/knowledge-bases/{knowledge_base_id}/grants",
                    headers=write_headers,
                    json={
                        "principal_type": "USER",
                        "principal_id": user_id,
                        "folder_id": finance_id,
                    },
                )
                assert direct_grant.json()["data"]["permission_version"] == 6

                grants = await client.get(
                    f"/api/v1/admin/knowledge-bases/{knowledge_base_id}/grants"
                )
                assert grants.status_code == 200
                assert len(grants.json()["data"]) == 2

                revoke_group = await client.delete(
                    f"/api/v1/admin/knowledge-bases/{knowledge_base_id}/grants/GROUP/{group_id}/folders/{research_id}",
                    headers=write_headers,
                )
                assert revoke_group.json()["data"]["permission_version"] == 7
                after_revoke = await client.get(
                    f"/api/v1/admin/knowledge-bases/{knowledge_base_id}/authorization/{user_id}"
                )
                assert after_revoke.json()["data"]["allowed_folder_ids"] == [finance_id]

                disable_user = await client.patch(
                    f"/api/v1/admin/users/{user_id}/status",
                    headers=write_headers,
                    json={"status": "DISABLED"},
                )
                assert disable_user.status_code == 200
                disabled_preview = await client.get(
                    f"/api/v1/admin/knowledge-bases/{knowledge_base_id}/authorization/{user_id}"
                )
                assert disabled_preview.status_code == 409
                assert disabled_preview.json()["error"]["code"] == "USER_INACTIVE"

                folders = await client.get(
                    f"/api/v1/admin/knowledge-bases/{knowledge_base_id}/folders"
                )
                assert folders.status_code == 200
                assert {item["name"] for item in folders.json()["data"]} == {
                    "共享知识库",
                    "研发",
                    "项目A",
                    "财务",
                }

                delete_user_response = await client.delete(
                    f"/api/v1/admin/users/{user_id}",
                    headers=write_headers,
                )
                assert delete_user_response.status_code == 200
                assert delete_user_response.json()["data"]["deleted"] is True
                assert delete_user_response.json()["data"][
                    "affected_knowledge_base_ids"
                ] == [knowledge_base_id]

                delete_group_response = await client.delete(
                    f"/api/v1/admin/groups/{group_id}",
                    headers=write_headers,
                )
                assert delete_group_response.status_code == 200
                assert delete_group_response.json()["data"]["deleted"] is True

                delete_kb_response = await client.delete(
                    f"/api/v1/admin/knowledge-bases/{knowledge_base_id}",
                    headers=write_headers,
                )
                assert delete_kb_response.status_code == 200
                assert delete_kb_response.json()["data"] == {
                    "id": knowledge_base_id,
                    "deleted": True,
                    "deleted_folder_count": 4,
                }
                assert all(
                    item["id"] != knowledge_base_id
                    for item in (
                        await client.get("/api/v1/admin/knowledge-bases")
                    ).json()["data"]
                )
                assert all(
                    item["id"] != user_id
                    for item in (await client.get("/api/v1/admin/users")).json()[
                        "data"
                    ]
                )
                assert all(
                    item["id"] != group_id
                    for item in (await client.get("/api/v1/admin/groups")).json()[
                        "data"
                    ]
                )
        finally:
            async with database.session_factory() as cleanup:
                if knowledge_base_id:
                    folder_ids = (
                        await cleanup.scalars(
                            select(FolderClosure.descendant_id)
                            .where(
                                FolderClosure.knowledge_base_id == knowledge_base_id
                            )
                            .group_by(FolderClosure.descendant_id)
                            .order_by(func.max(FolderClosure.depth).desc())
                        )
                    ).all()
                    await cleanup.execute(
                        delete(FolderUserGrant).where(
                            FolderUserGrant.knowledge_base_id == knowledge_base_id
                        )
                    )
                    await cleanup.execute(
                        delete(FolderGroupGrant).where(
                            FolderGroupGrant.knowledge_base_id == knowledge_base_id
                        )
                    )
                    await cleanup.execute(
                        update(KnowledgeBase)
                        .where(KnowledgeBase.id == knowledge_base_id)
                        .values(root_folder_id=None)
                    )
                    await cleanup.execute(
                        delete(FolderClosure).where(
                            FolderClosure.knowledge_base_id == knowledge_base_id
                        )
                    )
                    # Delete non-root folders before the root to satisfy the
                    # self-referential parent foreign key.
                    for folder_id in folder_ids:
                        await cleanup.execute(
                            delete(Folder).where(Folder.id == folder_id)
                        )
                    await cleanup.execute(
                        delete(KnowledgeBase).where(KnowledgeBase.id == knowledge_base_id)
                    )
                if group_id:
                    await cleanup.execute(
                        delete(GroupMember).where(GroupMember.group_id == group_id)
                    )
                    await cleanup.execute(delete(UserGroup).where(UserGroup.id == group_id))
                if user_id:
                    await cleanup.execute(
                        delete(GroupMember).where(GroupMember.user_id == user_id)
                    )
                    await cleanup.execute(
                        delete(KnowledgeUser).where(KnowledgeUser.id == user_id)
                    )
                else:
                    user_id_from_name = await cleanup.scalar(
                        select(KnowledgeUser.id).where(KnowledgeUser.username == username)
                    )
                    if user_id_from_name:
                        await cleanup.execute(
                            delete(KnowledgeUser).where(
                                KnowledgeUser.id == user_id_from_name
                            )
                        )
                await cleanup.commit()
            await database.dispose()

    asyncio.run(scenario())
