"""Import every model so Alembic can discover the complete metadata graph."""

from app.modules.document.models import Document, DocumentVersion, IngestionJob
from app.modules.demo.models import AuditLog, Citation, DemoSession
from app.modules.events.models import ChangeEvent, ChangeEventCursor
from app.modules.identity.models import GroupMember, KnowledgeUser, UserGroup
from app.modules.knowledge.models import Folder, FolderClosure, KnowledgeBase
from app.modules.permission.models import FolderGroupGrant, FolderUserGrant
from app.modules.provider_config.models import ModelProviderSettings


__all__ = [
    "Document",
    "DocumentVersion",
    "DemoSession",
    "Citation",
    "AuditLog",
    "ChangeEvent",
    "ChangeEventCursor",
    "Folder",
    "FolderClosure",
    "FolderGroupGrant",
    "FolderUserGrant",
    "GroupMember",
    "IngestionJob",
    "KnowledgeBase",
    "KnowledgeUser",
    "ModelProviderSettings",
    "UserGroup",
]
