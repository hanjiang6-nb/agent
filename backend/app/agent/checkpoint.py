from collections.abc import Awaitable, Callable
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


CheckpointPhase = Literal[
    "model_ready",
    "tool_pending",
    "tool_observed",
    "completed",
]


class AgentCheckpoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # 检查点数据格式的版本。
    schema_version: Literal[1] = 1

    # 同一任务的检查点依次编号：1、2、3……
    sequence: int = Field(ge=1)

    # 当前执行阶段和轮次。
    phase: CheckpointPhase
    round_number: int = Field(ge=1)
    max_model_rounds: int = Field(ge=1)

    # 当前这一批工具处理到哪个位置。
    next_tool_index: int = Field(default=0, ge=0)

    # 模型上下文和已产生的执行记录。
    messages: list[dict]
    steps: list[dict]
    tool_trace: list[dict]

    # 当前模型提出的工具调用列表。
    pending_calls: list[dict] = Field(default_factory=list)


CheckpointWriter = Callable[
    [AgentCheckpoint],
    Awaitable[None],
]
