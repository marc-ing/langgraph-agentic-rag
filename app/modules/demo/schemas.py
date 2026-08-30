from pydantic import BaseModel, Field


class DemoSessionCreate(BaseModel):
    knowledge_base_id: str = Field(min_length=36, max_length=36)
    user_id: str = Field(min_length=36, max_length=36)


class DemoMessageCreate(BaseModel):
    question: str = Field(min_length=1, max_length=4_000)
