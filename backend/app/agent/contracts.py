from typing import Literal

from pydantic import BaseModel, Field


class FunctionRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    arguments: str = Field(max_length=10000)


class ToolCall(BaseModel):
    id: str = Field(min_length=1)
    type: Literal["function"]
    function: FunctionRequest


class ToolBatch(BaseModel):
    calls: list[ToolCall] = Field(min_length=1, max_length=4)
