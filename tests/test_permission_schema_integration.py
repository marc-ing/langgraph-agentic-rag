import asyncio
import os
from uuid import uuid4

import pytest
from sqlalchemy import and_, select, union
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings
from app.core.database import Database
from app.modules.identity.models import GroupMember, GroupStatus, KnowledgeUser, UserGroup, UserStatus
from app.modules.knowledge.models import Folder, FolderClosure, FolderStatus, KnowledgeBase
from app.modules.permission.models import FolderGroupGrant, FolderUserGrant


pytestmark = pytest.mark.integration


def require_database() -> None:
    if os.getenv("RAG_RUN_DB_TESTS") != "1":
        pytest.skip("set RAG_RUN_DB_TESTS=1 to run MySQL integration tests")


def new_id() -> str:
    return str(uuid4())


async def allowed_scope_ids(session, knowledge_base_id: str, user_id: str) -> set[str]:
    direct_grants = (
        select(FolderUserGrant.folder_id.label("folder_id"))
        .join(KnowledgeUser, KnowledgeUser.id == FolderUserGrant.user_id)
        .where(
            FolderUserGrant.knowledge_base_id == knowledge_base_id,
            FolderUserGrant.user_id == user_id,
            KnowledgeUser.status == UserStatus.ACTIVE,
        )
    )
    group_grants = (
        select(FolderGroupGrant.folder_id.label("folder_id"))
        .join(GroupMember, GroupMember.group_id == FolderGroupGrant.group_id)
        .join(UserGroup, UserGroup.id == FolderGroupGrant.group_id)
        .where(
            FolderGroupGrant.knowledge_base_id == knowledge_base_id,
            GroupMember.user_id == user_id,
            UserGroup.status == GroupStatus.ACTIVE,
        )
    )
    grant_folders = union(direct_grants, group_grants).subquery()

    query = (
        select(FolderClosure.descendant_id)
        .join(
            grant_folders,
            grant_folders.c.folder_id == FolderClosure.ancestor_id,
        )
        .join(
            Folder,
            and_(
                Folder.knowledge_base_id == FolderClosure.knowledge_base_id,
                Folder.id == FolderClosure.descendant_id,
            ),
        )
        .where(
            FolderClosure.knowledge_base_id == knowledge_base_id,
            Folder.status == FolderStatus.ACTIVE,
        )
    )
    return set((await session.scalars(query)).all())


def test_user_and_group_grants_expand_through_folder_closure():
    require_database()

    async def scenario() -> None:
        database = Database(Settings())
        async with database.session_factory() as session:
            kb_id = new_id()
            root_id = new_id()
            research_id = new_id()
            project_id = new_id()
            finance_id = new_id()
            user_id = new_id()
            group_id = new_id()

            session.add_all(
                [
                    KnowledgeBase(id=kb_id, name=f"KB-{kb_id}"),
                    KnowledgeUser(
                        id=user_id,
                        username=f"user-{user_id}",
                        display_name="研发用户",
                    ),
                    UserGroup(id=group_id, name=f"group-{group_id}"),
                ]
            )
            await session.flush()

            session.add_all(
                [
                    Folder(
                        id=root_id,
                        knowledge_base_id=kb_id,
                        parent_id=None,
                        name="共享知识库",
                        is_root=True,
                    ),
                    Folder(
                        id=research_id,
                        knowledge_base_id=kb_id,
                        parent_id=root_id,
                        name="研发",
                    ),
                    Folder(
                        id=project_id,
                        knowledge_base_id=kb_id,
                        parent_id=research_id,
                        name="项目A",
                    ),
                    Folder(
                        id=finance_id,
                        knowledge_base_id=kb_id,
                        parent_id=root_id,
                        name="财务",
                    ),
                ]
            )
            await session.flush()

            knowledge_base = await session.get(KnowledgeBase, kb_id)
            assert knowledge_base is not None
            knowledge_base.root_folder_id = root_id

            session.add_all(
                [
                    FolderClosure(knowledge_base_id=kb_id, ancestor_id=root_id, descendant_id=root_id, depth=0),
                    FolderClosure(knowledge_base_id=kb_id, ancestor_id=root_id, descendant_id=research_id, depth=1),
                    FolderClosure(knowledge_base_id=kb_id, ancestor_id=root_id, descendant_id=project_id, depth=2),
                    FolderClosure(knowledge_base_id=kb_id, ancestor_id=root_id, descendant_id=finance_id, depth=1),
                    FolderClosure(knowledge_base_id=kb_id, ancestor_id=research_id, descendant_id=research_id, depth=0),
                    FolderClosure(knowledge_base_id=kb_id, ancestor_id=research_id, descendant_id=project_id, depth=1),
                    FolderClosure(knowledge_base_id=kb_id, ancestor_id=project_id, descendant_id=project_id, depth=0),
                    FolderClosure(knowledge_base_id=kb_id, ancestor_id=finance_id, descendant_id=finance_id, depth=0),
                    GroupMember(group_id=group_id, user_id=user_id),
                    FolderGroupGrant(
                        knowledge_base_id=kb_id,
                        folder_id=research_id,
                        group_id=group_id,
                        granted_by="admin",
                    ),
                    FolderUserGrant(
                        knowledge_base_id=kb_id,
                        folder_id=finance_id,
                        user_id=user_id,
                        granted_by="admin",
                    ),
                ]
            )
            await session.flush()

            assert await allowed_scope_ids(session, kb_id, user_id) == {
                research_id,
                project_id,
                finance_id,
            }
            await session.rollback()

        await database.dispose()

    asyncio.run(scenario())


def test_cross_knowledge_base_grant_is_rejected():
    require_database()

    async def scenario() -> None:
        database = Database(Settings())
        async with database.session_factory() as session:
            first_kb_id = new_id()
            second_kb_id = new_id()
            root_id = new_id()
            user_id = new_id()

            session.add_all(
                [
                    KnowledgeBase(id=first_kb_id, name=f"KB-{first_kb_id}"),
                    KnowledgeBase(id=second_kb_id, name=f"KB-{second_kb_id}"),
                    KnowledgeUser(
                        id=user_id,
                        username=f"user-{user_id}",
                        display_name="隔离测试用户",
                    ),
                ]
            )
            await session.flush()
            session.add(
                Folder(
                    id=root_id,
                    knowledge_base_id=first_kb_id,
                    parent_id=None,
                    name="Root",
                    is_root=True,
                )
            )
            await session.flush()
            session.add(
                FolderUserGrant(
                    knowledge_base_id=second_kb_id,
                    folder_id=root_id,
                    user_id=user_id,
                    granted_by="admin",
                )
            )

            with pytest.raises(IntegrityError):
                await session.flush()
            await session.rollback()

        await database.dispose()

    asyncio.run(scenario())

