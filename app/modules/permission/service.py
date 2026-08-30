from dataclasses import dataclass

from sqlalchemy import and_, select, union
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import DomainError
from app.modules.identity.models import (
    GroupMember,
    GroupStatus,
    KnowledgeUser,
    UserGroup,
    UserStatus,
)
from app.modules.identity.service import (
    GroupInactiveError,
    GroupNotFoundError,
    UserInactiveError,
    UserNotFoundError,
)
from app.modules.knowledge.models import (
    Folder,
    FolderClosure,
    FolderStatus,
    KnowledgeBase,
    KnowledgeBaseStatus,
)
from app.modules.knowledge.service import (
    FolderInactiveError,
    FolderNotFoundError,
    KnowledgeBaseInactiveError,
)
from app.modules.permission.models import FolderGroupGrant, FolderUserGrant
from app.modules.permission.versioning import (
    KnowledgeBaseNotFoundError,
    VersionSnapshot,
    bump_knowledge_versions,
    get_knowledge_versions,
)


class RootFolderGrantForbiddenError(DomainError):
    code = "ROOT_FOLDER_GRANT_FORBIDDEN"


@dataclass(frozen=True)
class GrantMutation:
    principal_type: str
    principal_id: str
    folder_id: str
    changed: bool
    versions: VersionSnapshot


@dataclass(frozen=True)
class AuthorizationContext:
    knowledge_base_id: str
    user_id: str
    active_group_ids: tuple[str, ...]
    allowed_folder_ids: tuple[str, ...]
    permission_version: int

    def can_read(self, folder_id: str) -> bool:
        return folder_id in self.allowed_folder_ids


def _required(value: str, field_name: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise DomainError(f"{field_name} cannot be empty")
    return normalized


async def _lock_active_knowledge_base(
    session: AsyncSession,
    knowledge_base_id: str,
) -> KnowledgeBase:
    knowledge_base = await session.scalar(
        select(KnowledgeBase)
        .where(KnowledgeBase.id == knowledge_base_id)
        .with_for_update()
    )
    if knowledge_base is None:
        raise KnowledgeBaseNotFoundError()
    if knowledge_base.status != KnowledgeBaseStatus.ACTIVE.value:
        raise KnowledgeBaseInactiveError()
    return knowledge_base


async def _grantable_folder(
    session: AsyncSession,
    knowledge_base_id: str,
    folder_id: str,
) -> Folder:
    folder = await session.scalar(
        select(Folder)
        .where(
            Folder.knowledge_base_id == knowledge_base_id,
            Folder.id == folder_id,
        )
        .with_for_update()
    )
    if folder is None:
        raise FolderNotFoundError()
    if folder.status != FolderStatus.ACTIVE.value:
        raise FolderInactiveError()
    if folder.is_root:
        raise RootFolderGrantForbiddenError(
            "The root folder cannot be granted because it would expose the entire knowledge base"
        )
    return folder


async def _active_user(session: AsyncSession, user_id: str) -> KnowledgeUser:
    user = await session.scalar(
        select(KnowledgeUser).where(KnowledgeUser.id == user_id).with_for_update()
    )
    if user is None:
        raise UserNotFoundError()
    if user.status != UserStatus.ACTIVE.value:
        raise UserInactiveError()
    return user


async def _existing_user(session: AsyncSession, user_id: str) -> KnowledgeUser:
    user = await session.scalar(
        select(KnowledgeUser).where(KnowledgeUser.id == user_id).with_for_update()
    )
    if user is None:
        raise UserNotFoundError()
    return user


async def _active_group(session: AsyncSession, group_id: str) -> UserGroup:
    group = await session.scalar(
        select(UserGroup).where(UserGroup.id == group_id).with_for_update()
    )
    if group is None:
        raise GroupNotFoundError()
    if group.status != GroupStatus.ACTIVE.value:
        raise GroupInactiveError()
    return group


async def _existing_group(session: AsyncSession, group_id: str) -> UserGroup:
    group = await session.scalar(
        select(UserGroup).where(UserGroup.id == group_id).with_for_update()
    )
    if group is None:
        raise GroupNotFoundError()
    return group


async def grant_user_folder(
    session: AsyncSession,
    *,
    knowledge_base_id: str,
    folder_id: str,
    user_id: str,
    granted_by: str,
) -> GrantMutation:
    # Lock order is principal -> knowledge base -> folder across ACL mutations.
    # Keeping one order prevents a status change and a grant from deadlocking.
    await _active_user(session, user_id)
    await _lock_active_knowledge_base(session, knowledge_base_id)
    await _grantable_folder(session, knowledge_base_id, folder_id)
    normalized_actor = _required(granted_by, "granted by")
    existing = await session.get(
        FolderUserGrant,
        {
            "knowledge_base_id": knowledge_base_id,
            "folder_id": folder_id,
            "user_id": user_id,
        },
    )
    if existing is not None:
        versions = await get_knowledge_versions(session, knowledge_base_id)
        return GrantMutation("USER", user_id, folder_id, False, versions)

    session.add(
        FolderUserGrant(
            knowledge_base_id=knowledge_base_id,
            folder_id=folder_id,
            user_id=user_id,
            granted_by=normalized_actor,
        )
    )
    await session.flush()
    versions = await bump_knowledge_versions(
        session,
        knowledge_base_id,
        permission=True,
    )
    return GrantMutation("USER", user_id, folder_id, True, versions)


async def revoke_user_folder(
    session: AsyncSession,
    *,
    knowledge_base_id: str,
    folder_id: str,
    user_id: str,
) -> GrantMutation:
    # Revocation remains available for disabled principals.
    await _existing_user(session, user_id)
    await _lock_active_knowledge_base(session, knowledge_base_id)
    await _grantable_folder(session, knowledge_base_id, folder_id)
    existing = await session.get(
        FolderUserGrant,
        {
            "knowledge_base_id": knowledge_base_id,
            "folder_id": folder_id,
            "user_id": user_id,
        },
    )
    if existing is None:
        versions = await get_knowledge_versions(session, knowledge_base_id)
        return GrantMutation("USER", user_id, folder_id, False, versions)

    await session.delete(existing)
    await session.flush()
    versions = await bump_knowledge_versions(
        session,
        knowledge_base_id,
        permission=True,
    )
    return GrantMutation("USER", user_id, folder_id, True, versions)


async def grant_group_folder(
    session: AsyncSession,
    *,
    knowledge_base_id: str,
    folder_id: str,
    group_id: str,
    granted_by: str,
) -> GrantMutation:
    await _active_group(session, group_id)
    await _lock_active_knowledge_base(session, knowledge_base_id)
    await _grantable_folder(session, knowledge_base_id, folder_id)
    normalized_actor = _required(granted_by, "granted by")
    existing = await session.get(
        FolderGroupGrant,
        {
            "knowledge_base_id": knowledge_base_id,
            "folder_id": folder_id,
            "group_id": group_id,
        },
    )
    if existing is not None:
        versions = await get_knowledge_versions(session, knowledge_base_id)
        return GrantMutation("GROUP", group_id, folder_id, False, versions)

    session.add(
        FolderGroupGrant(
            knowledge_base_id=knowledge_base_id,
            folder_id=folder_id,
            group_id=group_id,
            granted_by=normalized_actor,
        )
    )
    await session.flush()
    versions = await bump_knowledge_versions(
        session,
        knowledge_base_id,
        permission=True,
    )
    return GrantMutation("GROUP", group_id, folder_id, True, versions)


async def revoke_group_folder(
    session: AsyncSession,
    *,
    knowledge_base_id: str,
    folder_id: str,
    group_id: str,
) -> GrantMutation:
    await _existing_group(session, group_id)
    await _lock_active_knowledge_base(session, knowledge_base_id)
    await _grantable_folder(session, knowledge_base_id, folder_id)
    existing = await session.get(
        FolderGroupGrant,
        {
            "knowledge_base_id": knowledge_base_id,
            "folder_id": folder_id,
            "group_id": group_id,
        },
    )
    if existing is None:
        versions = await get_knowledge_versions(session, knowledge_base_id)
        return GrantMutation("GROUP", group_id, folder_id, False, versions)

    await session.delete(existing)
    await session.flush()
    versions = await bump_knowledge_versions(
        session,
        knowledge_base_id,
        permission=True,
    )
    return GrantMutation("GROUP", group_id, folder_id, True, versions)


async def build_authorization_context(
    session: AsyncSession,
    *,
    knowledge_base_id: str,
    user_id: str,
) -> AuthorizationContext:
    knowledge_base = await session.scalar(
        select(KnowledgeBase).where(KnowledgeBase.id == knowledge_base_id)
    )
    if knowledge_base is None:
        raise KnowledgeBaseNotFoundError()
    if knowledge_base.status != KnowledgeBaseStatus.ACTIVE.value:
        raise KnowledgeBaseInactiveError()

    user = await session.get(KnowledgeUser, user_id)
    if user is None:
        raise UserNotFoundError()
    if user.status != UserStatus.ACTIVE.value:
        raise UserInactiveError()

    active_group_ids = tuple(
        (
            await session.scalars(
                select(GroupMember.group_id)
                .join(UserGroup, UserGroup.id == GroupMember.group_id)
                .where(
                    GroupMember.user_id == user_id,
                    UserGroup.status == GroupStatus.ACTIVE.value,
                )
                .order_by(GroupMember.group_id)
            )
        ).all()
    )

    direct_grants = select(FolderUserGrant.folder_id.label("folder_id")).where(
        FolderUserGrant.knowledge_base_id == knowledge_base_id,
        FolderUserGrant.user_id == user_id,
    )
    group_grants = (
        select(FolderGroupGrant.folder_id.label("folder_id"))
        .join(GroupMember, GroupMember.group_id == FolderGroupGrant.group_id)
        .join(UserGroup, UserGroup.id == FolderGroupGrant.group_id)
        .where(
            FolderGroupGrant.knowledge_base_id == knowledge_base_id,
            GroupMember.user_id == user_id,
            UserGroup.status == GroupStatus.ACTIVE.value,
        )
    )
    granted_folders = union(direct_grants, group_grants).subquery()
    allowed_statement = (
        select(FolderClosure.descendant_id)
        .join(
            granted_folders,
            granted_folders.c.folder_id == FolderClosure.ancestor_id,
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
            Folder.status == FolderStatus.ACTIVE.value,
            Folder.is_root.is_(False),
        )
        .distinct()
        .order_by(FolderClosure.descendant_id)
    )
    allowed_folder_ids = tuple((await session.scalars(allowed_statement)).all())
    versions = await get_knowledge_versions(session, knowledge_base_id)
    return AuthorizationContext(
        knowledge_base_id=knowledge_base_id,
        user_id=user_id,
        active_group_ids=active_group_ids,
        allowed_folder_ids=allowed_folder_ids,
        permission_version=versions.permission_version,
    )
