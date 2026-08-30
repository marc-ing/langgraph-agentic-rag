import asyncio
import os
from collections.abc import Awaitable, Callable

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.database import Database
from app.modules.identity.models import GroupStatus, UserStatus
from app.modules.identity.service import (
    GroupInactiveError,
    UserInactiveError,
    add_group_member,
    create_group,
    create_user,
    delete_group,
    delete_user,
    remove_group_member,
    set_group_status,
    set_user_status,
)
from app.modules.knowledge.models import FolderClosure, KnowledgeBase
from app.modules.knowledge.service import (
    FolderDepthExceededError,
    FolderMoveCycleError,
    FolderNameConflictError,
    RootFolderImmutableError,
    create_folder,
    create_knowledge_base,
    delete_knowledge_base,
    move_folder,
)
from app.modules.permission.models import FolderUserGrant
from app.modules.permission.service import (
    RootFolderGrantForbiddenError,
    build_authorization_context,
    grant_group_folder,
    grant_user_folder,
    revoke_group_folder,
    revoke_user_folder,
)
from app.modules.permission.versioning import get_knowledge_versions


pytestmark = pytest.mark.integration
Scenario = Callable[[AsyncSession], Awaitable[None]]


def run_database_scenario(scenario: Scenario) -> None:
    if os.getenv("RAG_RUN_DB_TESTS") != "1":
        pytest.skip("set RAG_RUN_DB_TESTS=1 to run MySQL integration tests")

    async def run() -> None:
        database = Database(Settings())
        try:
            async with database.session_factory() as session:
                try:
                    await scenario(session)
                finally:
                    await session.rollback()
        finally:
            await database.dispose()

    asyncio.run(run())


async def make_knowledge_base(session: AsyncSession, suffix: str):
    return await create_knowledge_base(
        session,
        name=f"service-test-{suffix}-{id(session)}",
        root_name="共享知识库",
    )


def test_create_folder_builds_complete_closure_and_versions():
    async def scenario(session: AsyncSession) -> None:
        creation = await make_knowledge_base(session, "closure")
        kb = creation.knowledge_base
        root = creation.root_folder

        research = await create_folder(
            session,
            knowledge_base_id=kb.id,
            parent_id=root.id,
            name="研发",
        )
        project = await create_folder(
            session,
            knowledge_base_id=kb.id,
            parent_id=research.folder.id,
            name="项目A",
        )

        assert research.versions.permission_version == 2
        assert research.versions.content_version == 2
        assert project.versions.permission_version == 3
        assert project.versions.content_version == 3
        rows = set(
            (
                await session.execute(
                    select(
                        FolderClosure.ancestor_id,
                        FolderClosure.descendant_id,
                        FolderClosure.depth,
                    ).where(FolderClosure.knowledge_base_id == kb.id)
                )
            ).all()
        )
        assert rows == {
            (root.id, root.id, 0),
            (root.id, research.folder.id, 1),
            (root.id, project.folder.id, 2),
            (research.folder.id, research.folder.id, 0),
            (research.folder.id, project.folder.id, 1),
            (project.folder.id, project.folder.id, 0),
        }

    run_database_scenario(scenario)


def test_folder_name_and_depth_rules_do_not_bump_versions_on_rejection():
    async def scenario(session: AsyncSession) -> None:
        creation = await make_knowledge_base(session, "folder-rules")
        kb = creation.knowledge_base
        parent_id = creation.root_folder.id
        first = await create_folder(
            session,
            knowledge_base_id=kb.id,
            parent_id=parent_id,
            name="level-1",
        )
        with pytest.raises(FolderNameConflictError):
            await create_folder(
                session,
                knowledge_base_id=kb.id,
                parent_id=parent_id,
                name="level-1",
            )

        parent_id = first.folder.id
        for depth in range(2, 6):
            result = await create_folder(
                session,
                knowledge_base_id=kb.id,
                parent_id=parent_id,
                name=f"level-{depth}",
            )
            parent_id = result.folder.id

        before = await get_knowledge_versions(session, kb.id)
        with pytest.raises(FolderDepthExceededError):
            await create_folder(
                session,
                knowledge_base_id=kb.id,
                parent_id=parent_id,
                name="level-6",
            )
        after = await get_knowledge_versions(session, kb.id)
        assert before == after
        assert after.permission_version == 6
        assert after.content_version == 6

    run_database_scenario(scenario)


def test_move_folder_rewrites_closure_and_is_idempotent():
    async def scenario(session: AsyncSession) -> None:
        creation = await make_knowledge_base(session, "move")
        kb = creation.knowledge_base
        root = creation.root_folder
        research = await create_folder(
            session, knowledge_base_id=kb.id, parent_id=root.id, name="研发"
        )
        project = await create_folder(
            session,
            knowledge_base_id=kb.id,
            parent_id=research.folder.id,
            name="项目A",
        )
        finance = await create_folder(
            session, knowledge_base_id=kb.id, parent_id=root.id, name="财务"
        )

        moved = await move_folder(
            session,
            knowledge_base_id=kb.id,
            folder_id=project.folder.id,
            target_parent_id=finance.folder.id,
        )
        assert moved.changed is True
        assert moved.versions.permission_version == 5
        assert moved.versions.content_version == 5

        closure = set(
            (
                await session.execute(
                    select(
                        FolderClosure.ancestor_id,
                        FolderClosure.descendant_id,
                        FolderClosure.depth,
                    ).where(
                        FolderClosure.knowledge_base_id == kb.id,
                        FolderClosure.descendant_id == project.folder.id,
                    )
                )
            ).all()
        )
        assert closure == {
            (root.id, project.folder.id, 2),
            (finance.folder.id, project.folder.id, 1),
            (project.folder.id, project.folder.id, 0),
        }
        assert (research.folder.id, project.folder.id, 1) not in closure

        no_op = await move_folder(
            session,
            knowledge_base_id=kb.id,
            folder_id=project.folder.id,
            target_parent_id=finance.folder.id,
        )
        assert no_op.changed is False
        assert no_op.versions == moved.versions

    run_database_scenario(scenario)


def test_move_rejects_root_and_cycles_without_changing_versions():
    async def scenario(session: AsyncSession) -> None:
        creation = await make_knowledge_base(session, "move-rules")
        kb = creation.knowledge_base
        root = creation.root_folder
        parent = await create_folder(
            session, knowledge_base_id=kb.id, parent_id=root.id, name="parent"
        )
        child = await create_folder(
            session,
            knowledge_base_id=kb.id,
            parent_id=parent.folder.id,
            name="child",
        )
        before = await get_knowledge_versions(session, kb.id)

        with pytest.raises(RootFolderImmutableError):
            await move_folder(
                session,
                knowledge_base_id=kb.id,
                folder_id=root.id,
                target_parent_id=child.folder.id,
            )
        with pytest.raises(FolderMoveCycleError):
            await move_folder(
                session,
                knowledge_base_id=kb.id,
                folder_id=parent.folder.id,
                target_parent_id=child.folder.id,
            )
        assert await get_knowledge_versions(session, kb.id) == before

    run_database_scenario(scenario)


def test_user_and_group_grants_build_allowed_scope_and_revoke_immediately():
    async def scenario(session: AsyncSession) -> None:
        creation = await make_knowledge_base(session, "allowed-scope")
        kb = creation.knowledge_base
        root = creation.root_folder
        research = await create_folder(
            session, knowledge_base_id=kb.id, parent_id=root.id, name="研发"
        )
        project = await create_folder(
            session,
            knowledge_base_id=kb.id,
            parent_id=research.folder.id,
            name="项目A",
        )
        finance = await create_folder(
            session, knowledge_base_id=kb.id, parent_id=root.id, name="财务"
        )
        user = await create_user(
            session, username=f"user-{kb.id}", display_name="演示用户"
        )
        group = await create_group(session, name=f"group-{kb.id}")

        group_grant = await grant_group_folder(
            session,
            knowledge_base_id=kb.id,
            folder_id=research.folder.id,
            group_id=group.id,
            granted_by="admin",
        )
        duplicate_group_grant = await grant_group_folder(
            session,
            knowledge_base_id=kb.id,
            folder_id=research.folder.id,
            group_id=group.id,
            granted_by="admin",
        )
        assert duplicate_group_grant.changed is False
        assert duplicate_group_grant.versions.permission_version == 5
        user_grant = await grant_user_folder(
            session,
            knowledge_base_id=kb.id,
            folder_id=finance.folder.id,
            user_id=user.id,
            granted_by="admin",
        )
        assert group_grant.changed and user_grant.changed
        assert group_grant.versions.permission_version == 5
        assert user_grant.versions.permission_version == 6

        direct_only = await build_authorization_context(
            session, knowledge_base_id=kb.id, user_id=user.id
        )
        assert set(direct_only.allowed_folder_ids) == {finance.folder.id}
        assert direct_only.permission_version == 6

        membership = await add_group_member(
            session, group_id=group.id, user_id=user.id
        )
        assert membership.changed is True
        assert membership.affected_knowledge_bases[0].versions.permission_version == 7
        combined = await build_authorization_context(
            session, knowledge_base_id=kb.id, user_id=user.id
        )
        assert set(combined.allowed_folder_ids) == {
            research.folder.id,
            project.folder.id,
            finance.folder.id,
        }
        assert root.id not in combined.allowed_folder_ids

        duplicate = await add_group_member(
            session, group_id=group.id, user_id=user.id
        )
        assert duplicate.changed is False
        assert (
            await get_knowledge_versions(session, kb.id)
        ).permission_version == 7

        with pytest.raises(RootFolderGrantForbiddenError):
            await grant_user_folder(
                session,
                knowledge_base_id=kb.id,
                folder_id=root.id,
                user_id=user.id,
                granted_by="admin",
            )

        revoked = await revoke_user_folder(
            session,
            knowledge_base_id=kb.id,
            folder_id=finance.folder.id,
            user_id=user.id,
        )
        assert revoked.changed is True
        assert revoked.versions.permission_version == 8
        duplicate_revoke = await revoke_user_folder(
            session,
            knowledge_base_id=kb.id,
            folder_id=finance.folder.id,
            user_id=user.id,
        )
        assert duplicate_revoke.changed is False
        assert duplicate_revoke.versions.permission_version == 8
        inherited_only = await build_authorization_context(
            session, knowledge_base_id=kb.id, user_id=user.id
        )
        assert set(inherited_only.allowed_folder_ids) == {
            research.folder.id,
            project.folder.id,
        }

        removed = await remove_group_member(
            session, group_id=group.id, user_id=user.id
        )
        assert removed.changed is True
        assert removed.affected_knowledge_bases[0].versions.permission_version == 9
        denied = await build_authorization_context(
            session, knowledge_base_id=kb.id, user_id=user.id
        )
        assert denied.allowed_folder_ids == ()

        group_revoked = await revoke_group_folder(
            session,
            knowledge_base_id=kb.id,
            folder_id=research.folder.id,
            group_id=group.id,
        )
        assert group_revoked.changed is True
        assert group_revoked.versions.permission_version == 10
        duplicate_group_revoke = await revoke_group_folder(
            session,
            knowledge_base_id=kb.id,
            folder_id=research.folder.id,
            group_id=group.id,
        )
        assert duplicate_group_revoke.changed is False
        assert duplicate_group_revoke.versions.permission_version == 10

    run_database_scenario(scenario)


def test_disabled_users_and_groups_fail_closed_and_bump_permission_version():
    async def scenario(session: AsyncSession) -> None:
        creation = await make_knowledge_base(session, "disabled")
        kb = creation.knowledge_base
        folder = await create_folder(
            session,
            knowledge_base_id=kb.id,
            parent_id=creation.root_folder.id,
            name="部门资料",
        )
        user = await create_user(
            session, username=f"disabled-user-{kb.id}", display_name="用户"
        )
        group = await create_group(session, name=f"disabled-group-{kb.id}")
        await add_group_member(session, group_id=group.id, user_id=user.id)
        await grant_group_folder(
            session,
            knowledge_base_id=kb.id,
            folder_id=folder.folder.id,
            group_id=group.id,
            granted_by="admin",
        )
        assert (
            await build_authorization_context(
                session, knowledge_base_id=kb.id, user_id=user.id
            )
        ).can_read(folder.folder.id)

        group_disabled = await set_group_status(
            session, group_id=group.id, status=GroupStatus.DISABLED
        )
        assert group_disabled.affected_knowledge_bases[0].versions.permission_version == 4
        no_group_access = await build_authorization_context(
            session, knowledge_base_id=kb.id, user_id=user.id
        )
        assert no_group_access.allowed_folder_ids == ()
        with pytest.raises(GroupInactiveError):
            await grant_group_folder(
                session,
                knowledge_base_id=kb.id,
                folder_id=folder.folder.id,
                group_id=group.id,
                granted_by="admin",
            )

        user_disabled = await set_user_status(
            session, user_id=user.id, status=UserStatus.DISABLED
        )
        assert user_disabled.affected_knowledge_bases[0].versions.permission_version == 5
        with pytest.raises(UserInactiveError):
            await build_authorization_context(
                session, knowledge_base_id=kb.id, user_id=user.id
            )
        with pytest.raises(UserInactiveError):
            await grant_user_folder(
                session,
                knowledge_base_id=kb.id,
                folder_id=folder.folder.id,
                user_id=user.id,
                granted_by="admin",
            )

    run_database_scenario(scenario)


def test_folder_move_recalculates_inherited_allowed_scope_immediately():
    async def scenario(session: AsyncSession) -> None:
        creation = await make_knowledge_base(session, "move-permission")
        kb = creation.knowledge_base
        root = creation.root_folder
        research = await create_folder(
            session, knowledge_base_id=kb.id, parent_id=root.id, name="研发"
        )
        project = await create_folder(
            session,
            knowledge_base_id=kb.id,
            parent_id=research.folder.id,
            name="项目A",
        )
        finance = await create_folder(
            session, knowledge_base_id=kb.id, parent_id=root.id, name="财务"
        )
        user = await create_user(
            session, username=f"move-user-{kb.id}", display_name="研发用户"
        )
        granted = await grant_user_folder(
            session,
            knowledge_base_id=kb.id,
            folder_id=research.folder.id,
            user_id=user.id,
            granted_by="admin",
        )
        before_move = await build_authorization_context(
            session, knowledge_base_id=kb.id, user_id=user.id
        )
        assert set(before_move.allowed_folder_ids) == {
            research.folder.id,
            project.folder.id,
        }

        moved = await move_folder(
            session,
            knowledge_base_id=kb.id,
            folder_id=project.folder.id,
            target_parent_id=finance.folder.id,
        )
        assert moved.versions.permission_version == granted.versions.permission_version + 1
        after_move = await build_authorization_context(
            session, knowledge_base_id=kb.id, user_id=user.id
        )
        assert set(after_move.allowed_folder_ids) == {research.folder.id}
        assert project.folder.id not in after_move.allowed_folder_ids
        assert after_move.permission_version == moved.versions.permission_version

    run_database_scenario(scenario)


def test_grant_and_permission_version_roll_back_together():
    async def scenario(session: AsyncSession) -> None:
        creation = await make_knowledge_base(session, "rollback")
        kb = creation.knowledge_base
        folder = await create_folder(
            session,
            knowledge_base_id=kb.id,
            parent_id=creation.root_folder.id,
            name="需要授权",
        )
        user = await create_user(
            session, username=f"rollback-user-{kb.id}", display_name="用户"
        )
        baseline = await get_knowledge_versions(session, kb.id)

        savepoint = await session.begin_nested()
        mutation = await grant_user_folder(
            session,
            knowledge_base_id=kb.id,
            folder_id=folder.folder.id,
            user_id=user.id,
            granted_by="admin",
        )
        assert mutation.versions.permission_version == baseline.permission_version + 1
        await savepoint.rollback()

        grant = await session.get(
            FolderUserGrant,
            {
                "knowledge_base_id": kb.id,
                "folder_id": folder.folder.id,
                "user_id": user.id,
            },
        )
        assert grant is None
        assert await get_knowledge_versions(session, kb.id) == baseline

    run_database_scenario(scenario)


def test_deleting_user_and_group_cascades_acl_and_bumps_permission_version():
    async def scenario(session: AsyncSession) -> None:
        creation = await make_knowledge_base(session, "identity-delete")
        kb = creation.knowledge_base
        research = await create_folder(
            session,
            knowledge_base_id=kb.id,
            parent_id=creation.root_folder.id,
            name="研发",
        )
        finance = await create_folder(
            session,
            knowledge_base_id=kb.id,
            parent_id=creation.root_folder.id,
            name="财务",
        )
        first_user = await create_user(
            session,
            username=f"delete-first-{kb.id}",
            display_name="待删除用户",
        )
        second_user = await create_user(
            session,
            username=f"delete-second-{kb.id}",
            display_name="保留用户",
        )
        group = await create_group(session, name=f"delete-group-{kb.id}")
        await add_group_member(session, group_id=group.id, user_id=first_user.id)
        await add_group_member(session, group_id=group.id, user_id=second_user.id)
        await grant_group_folder(
            session,
            knowledge_base_id=kb.id,
            folder_id=research.folder.id,
            group_id=group.id,
            granted_by="admin",
        )
        await grant_user_folder(
            session,
            knowledge_base_id=kb.id,
            folder_id=finance.folder.id,
            user_id=first_user.id,
            granted_by="admin",
        )

        deleted_user = await delete_user(session, user_id=first_user.id)
        assert deleted_user.affected_knowledge_bases[0].knowledge_base_id == kb.id
        assert deleted_user.affected_knowledge_bases[0].versions.permission_version == 6
        assert await session.get(type(first_user), first_user.id) is None
        assert (
            await session.get(
                FolderUserGrant,
                {
                    "knowledge_base_id": kb.id,
                    "folder_id": finance.folder.id,
                    "user_id": first_user.id,
                },
            )
        ) is None

        deleted_group = await delete_group(session, group_id=group.id)
        assert deleted_group.affected_knowledge_bases[0].versions.permission_version == 7
        assert await session.get(type(group), group.id) is None
        remaining_context = await build_authorization_context(
            session,
            knowledge_base_id=kb.id,
            user_id=second_user.id,
        )
        assert remaining_context.allowed_folder_ids == ()

    run_database_scenario(scenario)


def test_deleting_knowledge_base_removes_tree_and_grants_atomically():
    async def scenario(session: AsyncSession) -> None:
        creation = await make_knowledge_base(session, "kb-delete")
        kb = creation.knowledge_base
        parent = await create_folder(
            session,
            knowledge_base_id=kb.id,
            parent_id=creation.root_folder.id,
            name="parent",
        )
        child = await create_folder(
            session,
            knowledge_base_id=kb.id,
            parent_id=parent.folder.id,
            name="child",
        )
        user = await create_user(
            session,
            username=f"kb-delete-user-{kb.id}",
            display_name="用户",
        )
        await grant_user_folder(
            session,
            knowledge_base_id=kb.id,
            folder_id=parent.folder.id,
            user_id=user.id,
            granted_by="admin",
        )

        result = await delete_knowledge_base(session, knowledge_base_id=kb.id)
        assert result.deleted_folder_count == 3
        assert await session.get(KnowledgeBase, kb.id) is None
        assert (
            await session.scalars(
                select(FolderClosure).where(
                    FolderClosure.knowledge_base_id == kb.id
                )
            )
        ).all() == []
        assert (
            await session.scalars(
                select(FolderUserGrant).where(
                    FolderUserGrant.knowledge_base_id == kb.id
                )
            )
        ).all() == []
        assert await session.get(type(user), user.id) is not None
        assert child.folder.id != parent.folder.id

    run_database_scenario(scenario)
