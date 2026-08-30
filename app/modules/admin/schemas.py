from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.modules.evaluation.service import EvaluationCase


class ApiResponse(BaseModel):
    data: Any
    request_id: str


class KnowledgeBaseCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    root_name: str = Field(default="共享知识库", min_length=1, max_length=255)


class FolderCreate(BaseModel):
    parent_id: str = Field(min_length=36, max_length=36)
    name: str = Field(min_length=1, max_length=255)


class FolderMove(BaseModel):
    target_parent_id: str = Field(min_length=36, max_length=36)


class FolderRename(BaseModel):
    name: str = Field(min_length=1, max_length=255)


class DocumentRename(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    expected_row_version: int | None = Field(default=None, ge=1)


class DocumentMove(BaseModel):
    target_folder_id: str = Field(min_length=36, max_length=36)
    expected_row_version: int | None = Field(default=None, ge=1)


class UserCreate(BaseModel):
    username: str = Field(min_length=1, max_length=100)
    display_name: str = Field(min_length=1, max_length=100)


class UserStatusUpdate(BaseModel):
    status: Literal["ACTIVE", "DISABLED"]


class GroupCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)


class GroupStatusUpdate(BaseModel):
    status: Literal["ACTIVE", "DISABLED"]


class GroupMemberChange(BaseModel):
    user_id: str = Field(min_length=36, max_length=36)


class GrantChange(BaseModel):
    principal_type: Literal["USER", "GROUP"]
    principal_id: str = Field(min_length=36, max_length=36)
    folder_id: str = Field(min_length=36, max_length=36)


class RetrievalQuery(BaseModel):
    query: str = Field(min_length=1, max_length=4_000)
    limit: int = Field(default=8, ge=1, le=20)


class ChangeEventCreate(BaseModel):
    source: str = Field(min_length=1, max_length=100)
    event_id: str = Field(min_length=1, max_length=128)
    entity_type: Literal["DOCUMENT", "FOLDER", "ACL"]
    entity_key: str = Field(min_length=1, max_length=128)
    event_type: Literal["ADD", "UPDATE", "MOVE", "DELETE", "ACL_UPDATE"]
    sequence_number: int = Field(ge=0)
    occurred_at: datetime | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


class EvaluationRunRequest(BaseModel):
    knowledge_base_id: str = Field(min_length=36, max_length=36)
    user_id: str = Field(min_length=36, max_length=36)
    cases: list[EvaluationCase] = Field(min_length=1, max_length=500)
