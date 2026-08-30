from dataclasses import dataclass

from sqlalchemy import select, union
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import DomainError
from app.modules.identity.models import (
    GroupMember,
    GroupStatus,
    KnowledgeUser,
    UserGroup,
    UserStatus,
)
from app.modules.permission.models import FolderGroupGrant, FolderUserGrant
from app.modules.permission.versioning import VersionSnapshot, bump_knowledge_versions


class UsernameConflictError(DomainError):
    code = "USERNAME_CONFLICT"


class UserNotFoundError(DomainError):
    code = "USER_NOT_FOUND"


class UserInactiveError(DomainError):
    code = "USER_INACTIVE"


class GroupNameConflictError(DomainError):
    code = "GROUP_NAME_CONFLICT"


class GroupNotFoundError(DomainError):
    code = "GROUP_NOT_FOUND"


class GroupInactiveError(DomainError):
    code = "GROUP_INACTIVE"


@dataclass(frozen=True)
class KnowledgeVersionChange:
    knowledge_base_id: str
    versions: VersionSnapshot


@dataclass(frozen=True)
class MembershipMutation:
    group_id: str
    user_id: str
    changed: bool
    affected_knowledge_bases: tuple[KnowledgeVersionChange, ...]


@dataclass(frozen=True)
class StatusMutation:
    entity_id: str
    status: str
    changed: bool
    affected_knowledge_bases: tuple[KnowledgeVersionChange, ...]


@dataclass(frozen=True)
class IdentityDeletion:
    entity_id: str
    affected_knowledge_bases: tuple[KnowledgeVersionChange, ...]


def _required(value: str, field_name: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise DomainError(f"{field_name} cannot be empty")
    return normalized


async def create_user(
    session: AsyncSession,
    *,
    username: str,
    display_name: str,
) -> KnowledgeUser:
    normalized_username = _required(username, "username")
    normalized_display_name = _required(display_name, "display name")
    existing_id = await session.scalar(
        select(KnowledgeUser.id).where(
            KnowledgeUser.username == normalized_username,
        )
    )
    if existing_id is not None:
        raise UsernameConflictError()

    user = KnowledgeUser(
        username=normalized_username,
        display_name=normalized_display_name,
    )
    session.add(user)
    await session.flush()
    return user


async def create_group(
    session: AsyncSession,
    *,
    name: str,
    description: str | None = None,
) -> UserGroup:
    normalized_name = _required(name, "group name")
    normalized_description = description.strip() if description else None
    existing_id = await session.scalar(
        select(UserGroup.id).where(UserGroup.name == normalized_name)
    )
    if existing_id is not None:
        raise GroupNameConflictError()

    group = UserGroup(
        name=normalized_name,
        description=normalized_description or None,
    )
    session.add(group)
    await session.flush()
    return group


async def delete_user(
    session: AsyncSession,
    *,
    user_id: str,
) -> IdentityDeletion:
    user = await session.scalar(
        select(KnowledgeUser).where(KnowledgeUser.id == user_id).with_for_update()
    )
    if user is None:
        raise UserNotFoundError()
    knowledge_base_ids = await _user_knowledge_base_ids(session, user_id)
    await session.delete(user)
    await session.flush()
    changes = await _bump_permission_versions(session, knowledge_base_ids)
    return IdentityDeletion(
        entity_id=user_id,
        affected_knowledge_bases=changes,
    )


async def delete_group(
    session: AsyncSession,
    *,
    group_id: str,
) -> IdentityDeletion:
    group = await session.scalar(
        select(UserGroup).where(UserGroup.id == group_id).with_for_update()
    )
    if group is None:
        raise GroupNotFoundError()
    knowledge_base_ids = await _group_knowledge_base_ids(session, group_id)
    await session.delete(group)
    await session.flush()
    changes = await _bump_permission_versions(session, knowledge_base_ids)
    return IdentityDeletion(
        entity_id=group_id,
        affected_knowledge_bases=changes,
    )


async def _active_user(
    session: AsyncSession,
    user_id: str,
    *,
    lock: bool = False,
) -> KnowledgeUser:
    statement = select(KnowledgeUser).where(KnowledgeUser.id == user_id)
    if lock:
        statement = statement.with_for_update()
    user = await session.scalar(statement)
    if user is None:
        raise UserNotFoundError()
    if user.status != UserStatus.ACTIVE.value:
        raise UserInactiveError()
    return user


async def _active_group(
    session: AsyncSession,
    group_id: str,
    *,
    lock: bool = False,
) -> UserGroup:
    statement = select(UserGroup).where(UserGroup.id == group_id)
    if lock:
        statement = statement.with_for_update()
    group = await session.scalar(statement)
    if group is None:
        raise GroupNotFoundError()
    if group.status != GroupStatus.ACTIVE.value:
        raise GroupInactiveError()
    return group


async def _group_knowledge_base_ids(
    session: AsyncSession,
    group_id: str,
) -> tuple[str, ...]:
    ids = await session.scalars(
        select(FolderGroupGrant.knowledge_base_id)
        .where(FolderGroupGrant.group_id == group_id)
        .distinct()
        .order_by(FolderGroupGrant.knowledge_base_id)
    )
    return tuple(ids.all())


async def _user_knowledge_base_ids(
    session: AsyncSession,
    user_id: str,
) -> tuple[str, ...]:
    direct = select(FolderUserGrant.knowledge_base_id.label("knowledge_base_id")).where(
        FolderUserGrant.user_id == user_id,
    )
    through_groups = (
        select(FolderGroupGrant.knowledge_base_id.label("knowledge_base_id"))
        .join(GroupMember, GroupMember.group_id == FolderGroupGrant.group_id)
        .where(GroupMember.user_id == user_id)
    )
    statement = select(union(direct, through_groups).subquery().c.knowledge_base_id).order_by(
        "knowledge_base_id"
    )
    return tuple((await session.scalars(statement)).all())


async def _bump_permission_versions(
    session: AsyncSession,
    knowledge_base_ids: tuple[str, ...],
) -> tuple[KnowledgeVersionChange, ...]:
    changes: list[KnowledgeVersionChange] = []
    for knowledge_base_id in knowledge_base_ids:
        versions = await bump_knowledge_versions(
            session,
            knowledge_base_id,
            permission=True,
        )
        changes.append(
            KnowledgeVersionChange(
                knowledge_base_id=knowledge_base_id,
                versions=versions,
            )
        )
    return tuple(changes)


async def add_group_member(
    session: AsyncSession,
    *,
    group_id: str,
    user_id: str,
) -> MembershipMutation:
    await _active_group(session, group_id, lock=True)
    await _active_user(session, user_id, lock=True)
    existing = await session.get(
        GroupMember,
        {"group_id": group_id, "user_id": user_id},
    )
    if existing is not None:
        return MembershipMutation(
            group_id=group_id,
            user_id=user_id,
            changed=False,
            affected_knowledge_bases=(),
        )

    session.add(GroupMember(group_id=group_id, user_id=user_id))
    await session.flush()
    knowledge_base_ids = await _group_knowledge_base_ids(session, group_id)
    changes = await _bump_permission_versions(session, knowledge_base_ids)
    return MembershipMutation(
        group_id=group_id,
        user_id=user_id,
        changed=True,
        affected_knowledge_bases=changes,
    )


async def remove_group_member(
    session: AsyncSession,
    *,
    group_id: str,
    user_id: str,
) -> MembershipMutation:
    group = await session.scalar(
        select(UserGroup).where(UserGroup.id == group_id).with_for_update()
    )
    if group is None:
        raise GroupNotFoundError()
    user = await session.scalar(
        select(KnowledgeUser).where(KnowledgeUser.id == user_id).with_for_update()
    )
    if user is None:
        raise UserNotFoundError()

    existing = await session.get(
        GroupMember,
        {"group_id": group_id, "user_id": user_id},
    )
    if existing is None:
        return MembershipMutation(
            group_id=group_id,
            user_id=user_id,
            changed=False,
            affected_knowledge_bases=(),
        )

    knowledge_base_ids = await _group_knowledge_base_ids(session, group_id)
    await session.delete(existing)
    await session.flush()
    changes = await _bump_permission_versions(session, knowledge_base_ids)
    return MembershipMutation(
        group_id=group_id,
        user_id=user_id,
        changed=True,
        affected_knowledge_bases=changes,
    )


async def set_user_status(
    session: AsyncSession,
    *,
    user_id: str,
    status: UserStatus,
) -> StatusMutation:
    user = await session.scalar(
        select(KnowledgeUser).where(KnowledgeUser.id == user_id).with_for_update()
    )
    if user is None:
        raise UserNotFoundError()
    if user.status == status.value:
        return StatusMutation(
            entity_id=user_id,
            status=status.value,
            changed=False,
            affected_knowledge_bases=(),
        )

    knowledge_base_ids = await _user_knowledge_base_ids(session, user_id)
    user.status = status.value
    user.row_version += 1
    await session.flush()
    changes = await _bump_permission_versions(session, knowledge_base_ids)
    return StatusMutation(
        entity_id=user_id,
        status=status.value,
        changed=True,
        affected_knowledge_bases=changes,
    )


async def set_group_status(
    session: AsyncSession,
    *,
    group_id: str,
    status: GroupStatus,
) -> StatusMutation:
    group = await session.scalar(
        select(UserGroup).where(UserGroup.id == group_id).with_for_update()
    )
    if group is None:
        raise GroupNotFoundError()
    if group.status == status.value:
        return StatusMutation(
            entity_id=group_id,
            status=status.value,
            changed=False,
            affected_knowledge_bases=(),
        )

    knowledge_base_ids = await _group_knowledge_base_ids(session, group_id)
    group.status = status.value
    group.row_version += 1
    await session.flush()
    changes = await _bump_permission_versions(session, knowledge_base_ids)
    return StatusMutation(
        entity_id=group_id,
        status=status.value,
        changed=True,
        affected_knowledge_bases=changes,
    )
