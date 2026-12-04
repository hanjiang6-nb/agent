from pydantic import BaseModel, ConfigDict, Field


class TaskInput(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
    )

    goal: str = Field(
        min_length=1,
        max_length=4000,
        description="希望 Agent 完成的目标",
    )

    title: str = Field(
        default="",
        max_length=120,
        description="可选的任务名称",
    )