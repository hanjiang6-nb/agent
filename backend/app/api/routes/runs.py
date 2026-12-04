from uuid import UUID

from fastapi import APIRouter, HTTPException

from app.repositories.runs import create_run, get_run
from app.schemas.task import TaskInput


router = APIRouter(
    prefix="/api/v1/runs",
    tags=["任务"],
)


@router.post("/validate")
def validate_task(payload: TaskInput):
    return {
        "message": "参数校验通过",
        "data": payload.model_dump(),
    }


@router.post("", status_code=201)
def create_task(payload: TaskInput):
    return create_run(
        goal=payload.goal,
        title=payload.title,
    )


@router.get("/{run_id}")
def get_task(run_id: UUID):
    task = get_run(run_id)

    if task is None:
        raise HTTPException(
            status_code=404,
            detail="任务不存在",
        )

    return task