from dataclasses import dataclass

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import DomainError
from app.modules.knowledge.models import KnowledgeBase


class KnowledgeBaseNotFoundError(DomainError):
    code = "KNOWLEDGE_BASE_NOT_FOUND"


@dataclass(frozen=True)
class VersionSnapshot:
    permission_version: int
    content_version: int


async def bump_knowledge_versions(
    session: AsyncSession,
    knowledge_base_id: str,
    *,
    permission: bool = False,
    content: bool = False,
) -> VersionSnapshot:
    if not permission and not content:
        return await get_knowledge_versions(session, knowledge_base_id)

    values = {"row_version": KnowledgeBase.row_version + 1}
    if permission:
        values["permission_version"] = KnowledgeBase.permission_version + 1
    if content:
        values["content_version"] = KnowledgeBase.content_version + 1

    result = await session.execute(
        update(KnowledgeBase)
        .where(KnowledgeBase.id == knowledge_base_id)
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        raise KnowledgeBaseNotFoundError()
    return await get_knowledge_versions(session, knowledge_base_id)


async def get_knowledge_versions(
    session: AsyncSession,
    knowledge_base_id: str,
) -> VersionSnapshot:
    row = (
        await session.execute(
            select(
                KnowledgeBase.permission_version,
                KnowledgeBase.content_version,
            ).where(KnowledgeBase.id == knowledge_base_id)
        )
    ).one_or_none()
    if row is None:
        raise KnowledgeBaseNotFoundError()
    return VersionSnapshot(
        permission_version=row.permission_version,
        content_version=row.content_version,
    )

