from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from app.agent.runtime import AgentRuntime
from app.api.dependencies import get_agent_runtime
from app.core.errors import AgentError, ModelError
from app.schemas.task import TaskInput


router = APIRouter(prefix="/api/v1/agent", tags=["Agent"])


@router.post("/chat")
async def chat(
    payload: TaskInput,
    runtime: Annotated[AgentRuntime, Depends(get_agent_runtime)],
):
    try:
        return await runtime.run(payload.goal)
    except (AgentError, ModelError) as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
