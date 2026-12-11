from typing import Literal
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, field_validator


class StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class SkillInput(StrictInput):
    slug: str = Field(pattern=r"^[a-z][a-z0-9-]{2,79}$")
    name: str = Field(min_length=2, max_length=120)
    description: str = Field(min_length=5, max_length=500)
    prompt: str = Field(min_length=20, max_length=10000)
    sections: list[str] = Field(min_length=2, max_length=8)
    expected_revision: int = Field(ge=0)

    @field_validator("sections")
    @classmethod
    def unique_sections(cls, value):
        value = [s.strip() for s in value]
        if len(set(value)) != len(value) or any(not 1 <= len(s) <= 80 for s in value):
            raise ValueError("章节名称不能为空、重复或超过 80 字")
        return value


class DocumentInput(StrictInput):
    chat_id: str = Field(min_length=1, max_length=200)
    title: str = Field(min_length=2, max_length=200)
    content: str = Field(min_length=20, max_length=80000)
    expected_revision: int = Field(ge=0)
    state: Literal["active", "archived"] = "active"


class ExecutionInput(StrictInput):
    request_id: UUID
    skill_id: UUID
    version: int = Field(ge=1)
    chat_id: str = Field(min_length=1, max_length=200)
    goal: str = Field(min_length=5, max_length=4000)
    retry_of: UUID | None = None


class ReviewInput(StrictInput):
    expected_revision: int = Field(ge=0)
    verdict: Literal["accepted", "rejected"]
    feedback: str = Field(min_length=5, max_length=3000)


class PublishInput(StrictInput):
    expected_revision: int = Field(ge=1)
    version: int = Field(ge=1)
    expected_published_version: int | None = Field(default=None, ge=1)
