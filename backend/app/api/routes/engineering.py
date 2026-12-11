from uuid import UUID
from fastapi import APIRouter, Depends, Response, Query
from app.api.routes.feishu import require_operator
from app.api.routes.project_questions import operator_actor
from app.api.routes.project_analyses import handle
from app.schemas.engineering import (
    SkillInput,
    DocumentInput,
    ExecutionInput,
    ReviewInput,
    PublishInput,
)
from app.services import engineering as service

router = APIRouter(
    prefix="/api/v1/engineering",
    tags=["研发效能与 Skill"],
    dependencies=[Depends(require_operator)],
)


@router.get("/skills")
def skills(response: Response):
    return handle(service.list_skills, response)


@router.post("/skills", status_code=201)
def save_skill(payload: SkillInput, response: Response, actor=Depends(operator_actor)):
    return handle(lambda: service.save_skill(payload, actor), response)


@router.post("/skills/{identifier}/publish")
def publish(identifier: UUID, payload: PublishInput, response: Response):
    return handle(lambda: service.publish_skill(identifier, payload), response)


@router.get("/knowledge")
def knowledge(response: Response, chat_id: str = Query(max_length=200)):
    return handle(lambda: service.list_documents(chat_id), response)


@router.get("/knowledge/{identifier}")
def document(
    identifier: UUID, response: Response, version: int | None = Query(None, ge=1)
):
    return handle(lambda: service.get_document(identifier, version), response)


@router.put("/knowledge/{identifier}")
def save_document(
    identifier: UUID,
    payload: DocumentInput,
    response: Response,
    actor=Depends(operator_actor),
):
    return handle(lambda: service.save_document(identifier, payload, actor), response)


@router.get("/executions")
def executions(response: Response, actor=Depends(operator_actor)):
    return handle(lambda: service.list_executions(actor), response)


@router.post("/executions", status_code=202)
def execute(payload: ExecutionInput, response: Response, actor=Depends(operator_actor)):
    return handle(lambda: service.start_execution(payload, actor), response)


@router.get("/executions/{identifier}")
def execution(identifier: UUID, response: Response, actor=Depends(operator_actor)):
    return handle(lambda: service.get_execution(identifier, actor), response)


@router.post("/executions/{identifier}/reviews")
def review(
    identifier: UUID,
    payload: ReviewInput,
    response: Response,
    actor=Depends(operator_actor),
):
    return handle(
        lambda: service.review_execution(identifier, payload, actor), response
    )


@router.get("/metrics")
def metrics(response: Response, actor=Depends(operator_actor)):
    return handle(lambda: service.metrics(actor), response)
