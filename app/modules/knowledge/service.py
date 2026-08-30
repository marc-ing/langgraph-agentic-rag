from dataclasses import dataclass

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import DomainError
from app.modules.knowledge.models import (
    Folder,
    FolderClosure,
    FolderStatus,
    KnowledgeBase,
    KnowledgeBaseStatus,
)
from app.modules.permission.versioning import (
    VersionSnapshot,
    bump_knowledge_versions,
    get_knowledge_versions,
)


MAX_FOLDER_DEPTH = 5


class KnowledgeBaseNameConflictError(DomainError):
    code = "KNOWLEDGE_BASE_NAME_CONFLICT"


class KnowledgeBaseInactiveError(DomainError):
    code = "KNOWLEDGE_BASE_INACTIVE"


class FolderNotFoundError(DomainError):
    code = "FOLDER_NOT_FOUND"


class FolderInactiveError(DomainError):
    code = "FOLDER_INACTIVE"


class FolderNameConflictError(DomainError):
    code = "FOLDER_NAME_CONFLICT"


class FolderDepthExceededError(DomainError):
    code = "FOLDER_DEPTH_EXCEEDED"


class RootFolderImmutableError(DomainError):
    code = "ROOT_FOLDER_IMMUTABLE"


class FolderMoveCycleError(DomainError):
    code = "FOLDER_MOVE_CYCLE"


class FolderTreeInvariantError(DomainError):
    code = "FOLDER_TREE_INVARIANT_ERROR"


class FolderNotEmptyError(DomainError):
    code = "FOLDER_NOT_EMPTY"


@dataclass(frozen=True)
class KnowledgeBaseCreation:
    knowledge_base: KnowledgeBase
    root_folder: Folder


@dataclass(frozen=True)
class FolderMutation:
    folder: Folder
    versions: VersionSnapshot
    changed: bool = True


@dataclass(frozen=True)
class FolderDeletion:
    folder_id: str
    folder_ids: tuple[str, ...]
    deleted_folder_count: int
    deleted_document_count: int
    versions: VersionSnapshot


@dataclass(frozen=True)
class KnowledgeBaseDeletion:
    knowledge_base_id: str
    deleted_folder_count: int


def _required_name(value: str, field_name: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise DomainError(f"{field_name} cannot be empty")
    return normalized


async def create_knowledge_base(
    session: AsyncSession,
    *,
    name: str,
    root_name: str = "共享知识库",
) -> KnowledgeBaseCreation:
    normalized_name = _required_name(name, "knowledge base name")
    normalized_root_name = _required_name(root_name, "root folder name")

    existing_id = await session.scalar(
        select(KnowledgeBase.id).where(KnowledgeBase.name == normalized_name)
    )
    if existing_id is not None:
        raise KnowledgeBaseNameConflictError()

    knowledge_base = KnowledgeBase(name=normalized_name)
    session.add(knowledge_base)
    await session.flush()

    root_folder = Folder(
        knowledge_base_id=knowledge_base.id,
        parent_id=None,
        name=normalized_root_name,
        is_root=True,
    )
    session.add(root_folder)
    await session.flush()

    session.add(
        FolderClosure(
            knowledge_base_id=knowledge_base.id,
            ancestor_id=root_folder.id,
            descendant_id=root_folder.id,
            depth=0,
        )
    )
    knowledge_base.root_folder_id = root_folder.id
    await session.flush()
    return KnowledgeBaseCreation(
        knowledge_base=knowledge_base,
        root_folder=root_folder,
    )


async def delete_knowledge_base(
    session: AsyncSession,
    *,
    knowledge_base_id: str,
) -> KnowledgeBaseDeletion:
    """Delete a knowledge base and its relational metadata atomically.

    Folder deletion cascades document metadata, versions, and ingestion jobs.
    Before file upload is exposed, the storage service must also coordinate
    deletion of the corresponding MinIO objects.
    """
    knowledge_base = await session.scalar(
        select(KnowledgeBase)
        .where(KnowledgeBase.id == knowledge_base_id)
        .with_for_update()
    )
    if knowledge_base is None:
        from app.modules.permission.versioning import KnowledgeBaseNotFoundError

        raise KnowledgeBaseNotFoundError()

    folder_ids = tuple(
        (
            await session.scalars(
                select(FolderClosure.descendant_id)
                .where(FolderClosure.knowledge_base_id == knowledge_base_id)
                .group_by(FolderClosure.descendant_id)
                .order_by(func.max(FolderClosure.depth).desc())
            )
        ).all()
    )
    if knowledge_base.root_folder_id is not None and not folder_ids:
        raise FolderTreeInvariantError("Knowledge base root has no closure rows")

    # Break the root back-reference, remove closure rows, then delete deepest
    # folders first to satisfy the self-referential parent foreign key.
    from app.modules.document.models import Document

    await session.execute(
        update(Document)
        .where(Document.knowledge_base_id == knowledge_base_id)
        .values(active_version_id=None)
    )
    knowledge_base.root_folder_id = None
    await session.flush()
    await session.execute(
        delete(FolderClosure).where(
            FolderClosure.knowledge_base_id == knowledge_base_id,
        )
    )
    for folder_id in folder_ids:
        await session.execute(delete(Folder).where(Folder.id == folder_id))
    await session.delete(knowledge_base)
    await session.flush()
    return KnowledgeBaseDeletion(
        knowledge_base_id=knowledge_base_id,
        deleted_folder_count=len(folder_ids),
    )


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
        from app.modules.permission.versioning import KnowledgeBaseNotFoundError

        raise KnowledgeBaseNotFoundError()
    if knowledge_base.status != KnowledgeBaseStatus.ACTIVE.value:
        raise KnowledgeBaseInactiveError()
    if knowledge_base.root_folder_id is None:
        raise FolderTreeInvariantError("Knowledge base has no root folder")
    return knowledge_base


async def _active_folder(
    session: AsyncSession,
    knowledge_base_id: str,
    folder_id: str,
    *,
    lock: bool = False,
) -> Folder:
    statement = select(Folder).where(
        Folder.knowledge_base_id == knowledge_base_id,
        Folder.id == folder_id,
    )
    if lock:
        statement = statement.with_for_update()
    folder = await session.scalar(statement)
    if folder is None:
        raise FolderNotFoundError()
    if folder.status != FolderStatus.ACTIVE.value:
        raise FolderInactiveError()
    return folder


async def _folder_depth(
    session: AsyncSession,
    knowledge_base_id: str,
    root_folder_id: str,
    folder_id: str,
) -> int:
    depth = await session.scalar(
        select(FolderClosure.depth).where(
            FolderClosure.knowledge_base_id == knowledge_base_id,
            FolderClosure.ancestor_id == root_folder_id,
            FolderClosure.descendant_id == folder_id,
        )
    )
    if depth is None:
        raise FolderTreeInvariantError("Folder is disconnected from the root")
    return depth


async def create_folder(
    session: AsyncSession,
    *,
    knowledge_base_id: str,
    parent_id: str,
    name: str,
) -> FolderMutation:
    normalized_name = _required_name(name, "folder name")
    knowledge_base = await _lock_active_knowledge_base(session, knowledge_base_id)
    parent = await _active_folder(
        session,
        knowledge_base_id,
        parent_id,
        lock=True,
    )

    parent_depth = await _folder_depth(
        session,
        knowledge_base_id,
        knowledge_base.root_folder_id,
        parent.id,
    )
    if parent_depth + 1 > MAX_FOLDER_DEPTH:
        raise FolderDepthExceededError()

    duplicate_id = await session.scalar(
        select(Folder.id).where(
            Folder.knowledge_base_id == knowledge_base_id,
            Folder.parent_id == parent.id,
            Folder.name == normalized_name,
            Folder.status == FolderStatus.ACTIVE.value,
        )
    )
    if duplicate_id is not None:
        raise FolderNameConflictError()

    ancestors = (
        await session.execute(
            select(FolderClosure.ancestor_id, FolderClosure.depth).where(
                FolderClosure.knowledge_base_id == knowledge_base_id,
                FolderClosure.descendant_id == parent.id,
            )
        )
    ).all()
    if not ancestors:
        raise FolderTreeInvariantError("Parent folder has no closure rows")

    folder = Folder(
        knowledge_base_id=knowledge_base_id,
        parent_id=parent.id,
        name=normalized_name,
        is_root=False,
    )
    session.add(folder)
    await session.flush()

    closure_rows = [
        FolderClosure(
            knowledge_base_id=knowledge_base_id,
            ancestor_id=ancestor_id,
            descendant_id=folder.id,
            depth=depth + 1,
        )
        for ancestor_id, depth in ancestors
    ]
    closure_rows.append(
        FolderClosure(
            knowledge_base_id=knowledge_base_id,
            ancestor_id=folder.id,
            descendant_id=folder.id,
            depth=0,
        )
    )
    session.add_all(closure_rows)
    await session.flush()

    versions = await bump_knowledge_versions(
        session,
        knowledge_base_id,
        permission=True,
        content=True,
    )
    return FolderMutation(folder=folder, versions=versions)


async def rename_folder(
    session: AsyncSession,
    *,
    knowledge_base_id: str,
    folder_id: str,
    name: str,
) -> FolderMutation:
    normalized_name = _required_name(name, "folder name")
    if len(normalized_name) > 255:
        raise DomainError("folder name is too long")
    await _lock_active_knowledge_base(session, knowledge_base_id)
    folder = await _active_folder(
        session,
        knowledge_base_id,
        folder_id,
        lock=True,
    )
    if folder.is_root:
        raise RootFolderImmutableError()
    if folder.name == normalized_name:
        return FolderMutation(
            folder=folder,
            versions=await get_knowledge_versions(session, knowledge_base_id),
            changed=False,
        )
    duplicate_id = await session.scalar(
        select(Folder.id).where(
            Folder.knowledge_base_id == knowledge_base_id,
            Folder.parent_id == folder.parent_id,
            Folder.name == normalized_name,
            Folder.status == FolderStatus.ACTIVE.value,
            Folder.id != folder.id,
        )
    )
    if duplicate_id is not None:
        raise FolderNameConflictError()
    folder.name = normalized_name
    folder.row_version += 1
    versions = await bump_knowledge_versions(
        session,
        knowledge_base_id,
        content=True,
    )
    return FolderMutation(folder=folder, versions=versions)


async def folder_deletion_scope(
    session: AsyncSession,
    *,
    knowledge_base_id: str,
    folder_id: str,
    recursive: bool,
    lock: bool = False,
) -> tuple[tuple[str, ...], int]:
    knowledge_base = await _lock_active_knowledge_base(session, knowledge_base_id)
    folder = await _active_folder(
        session,
        knowledge_base_id,
        folder_id,
        lock=lock,
    )
    if folder.is_root or folder.id == knowledge_base.root_folder_id:
        raise RootFolderImmutableError()
    rows = (
        await session.execute(
            select(FolderClosure.descendant_id, FolderClosure.depth)
            .where(
                FolderClosure.knowledge_base_id == knowledge_base_id,
                FolderClosure.ancestor_id == folder_id,
            )
            .order_by(FolderClosure.depth.desc(), FolderClosure.descendant_id)
        )
    ).all()
    if not rows:
        raise FolderTreeInvariantError("Folder has no closure rows")
    folder_ids = tuple(descendant_id for descendant_id, _ in rows)
    from app.modules.document.models import Document

    document_count = int(
        await session.scalar(
            select(func.count())
            .select_from(Document)
            .where(
                Document.knowledge_base_id == knowledge_base_id,
                Document.folder_id.in_(folder_ids),
            )
        )
        or 0
    )
    if not recursive and (len(folder_ids) > 1 or document_count > 0):
        raise FolderNotEmptyError()
    return folder_ids, document_count


async def delete_folder(
    session: AsyncSession,
    *,
    knowledge_base_id: str,
    folder_id: str,
    recursive: bool = False,
) -> FolderDeletion:
    folder_ids, document_count = await folder_deletion_scope(
        session,
        knowledge_base_id=knowledge_base_id,
        folder_id=folder_id,
        recursive=recursive,
        lock=True,
    )
    from app.modules.document.models import Document

    await session.execute(
        update(Document)
        .where(
            Document.knowledge_base_id == knowledge_base_id,
            Document.folder_id.in_(folder_ids),
        )
        .values(active_version_id=None)
    )
    await session.execute(
        delete(FolderClosure).where(
            FolderClosure.knowledge_base_id == knowledge_base_id,
            FolderClosure.descendant_id.in_(folder_ids),
        )
    )
    for descendant_id in folder_ids:
        await session.execute(
            delete(Folder).where(
                Folder.knowledge_base_id == knowledge_base_id,
                Folder.id == descendant_id,
            )
        )
    versions = await bump_knowledge_versions(
        session,
        knowledge_base_id,
        permission=True,
        content=True,
    )
    return FolderDeletion(
        folder_id=folder_id,
        folder_ids=folder_ids,
        deleted_folder_count=len(folder_ids),
        deleted_document_count=document_count,
        versions=versions,
    )


async def move_folder(
    session: AsyncSession,
    *,
    knowledge_base_id: str,
    folder_id: str,
    target_parent_id: str,
) -> FolderMutation:
    knowledge_base = await _lock_active_knowledge_base(session, knowledge_base_id)
    folder = await _active_folder(
        session,
        knowledge_base_id,
        folder_id,
        lock=True,
    )
    target_parent = await _active_folder(
        session,
        knowledge_base_id,
        target_parent_id,
        lock=True,
    )

    if folder.is_root or folder.id == knowledge_base.root_folder_id:
        raise RootFolderImmutableError()
    if folder.parent_id == target_parent.id:
        versions = await get_knowledge_versions(session, knowledge_base_id)
        return FolderMutation(folder=folder, versions=versions, changed=False)

    creates_cycle = await session.scalar(
        select(func.count())
        .select_from(FolderClosure)
        .where(
            FolderClosure.knowledge_base_id == knowledge_base_id,
            FolderClosure.ancestor_id == folder.id,
            FolderClosure.descendant_id == target_parent.id,
        )
    )
    if creates_cycle:
        raise FolderMoveCycleError()

    target_depth = await _folder_depth(
        session,
        knowledge_base_id,
        knowledge_base.root_folder_id,
        target_parent.id,
    )
    subtree_height = await session.scalar(
        select(func.max(FolderClosure.depth)).where(
            FolderClosure.knowledge_base_id == knowledge_base_id,
            FolderClosure.ancestor_id == folder.id,
        )
    )
    if subtree_height is None:
        raise FolderTreeInvariantError("Folder subtree has no closure rows")
    if target_depth + 1 + subtree_height > MAX_FOLDER_DEPTH:
        raise FolderDepthExceededError()

    new_ancestors = (
        await session.execute(
            select(FolderClosure.ancestor_id, FolderClosure.depth).where(
                FolderClosure.knowledge_base_id == knowledge_base_id,
                FolderClosure.descendant_id == target_parent.id,
            )
        )
    ).all()
    subtree = (
        await session.execute(
            select(FolderClosure.descendant_id, FolderClosure.depth).where(
                FolderClosure.knowledge_base_id == knowledge_base_id,
                FolderClosure.ancestor_id == folder.id,
            )
        )
    ).all()
    if not new_ancestors or not subtree:
        raise FolderTreeInvariantError("Cannot calculate move closure rows")

    subtree_ids = [descendant_id for descendant_id, _ in subtree]
    await session.execute(
        delete(FolderClosure).where(
            FolderClosure.knowledge_base_id == knowledge_base_id,
            FolderClosure.descendant_id.in_(subtree_ids),
            ~FolderClosure.ancestor_id.in_(subtree_ids),
        )
    )
    await session.flush()

    session.add_all(
        [
            FolderClosure(
                knowledge_base_id=knowledge_base_id,
                ancestor_id=ancestor_id,
                descendant_id=descendant_id,
                depth=ancestor_depth + 1 + descendant_depth,
            )
            for ancestor_id, ancestor_depth in new_ancestors
            for descendant_id, descendant_depth in subtree
        ]
    )
    folder.parent_id = target_parent.id
    folder.row_version += 1
    await session.flush()

    versions = await bump_knowledge_versions(
        session,
        knowledge_base_id,
        permission=True,
        content=True,
    )
    return FolderMutation(folder=folder, versions=versions)
