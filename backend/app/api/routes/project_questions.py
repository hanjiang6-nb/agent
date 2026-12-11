from hashlib import sha256
from uuid import UUID
from fastapi import APIRouter, Depends, Response
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, ConfigDict, Field
from app.api.routes.feishu import bearer, require_operator
from app.api.routes.project_analyses import handle
from app.services import project_questions as service
from app.services.business_context import build_business_context
from app.db.session import SessionLocal

router = APIRouter(
    prefix="/api/v1/feishu/project",
    tags=["项目上下文问答"],
    dependencies=[Depends(require_operator)],
)


def operator_actor(credentials: HTTPAuthorizationCredentials = Depends(bearer)):
    # 当前工作台是一个管理身份；客户端不能通过传 user_id 冒充其他用户。
    return "operator:" + sha256(credentials.credentials.encode()).hexdigest()


class SessionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    chat_id: str = Field(min_length=1, max_length=200)
    client_request_id: UUID | None = None
    alert_id: str | None = Field(default=None, min_length=1, max_length=240)
    evidence_version: int | None = Field(default=None, ge=1)


class QuestionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    request_id: UUID
    question: str = Field(min_length=1, max_length=4000)
    expected_revision: int = Field(ge=0)


@router.get("/chats/{chat_id}/context")
def context(chat_id: str, response: Response):
    def read():
        _, scope = service.authorized_chat(chat_id)
        with SessionLocal() as session:
            from app.models.conversation import ConversationState
            from app.services.conversation_context import capture_conversation
            from app.services.project_board import BoardProblem

            settings, _ = service.authorized_chat(chat_id)
            result = build_business_context(session, scope, chat_id)
            state = session.get(ConversationState, (scope, chat_id))
            result["source_status"] = "waiting"
            if state:
                from app.models.run import Run
                from app.execution.retry_policy import retry_view
                from sqlalchemy import select

                latest = session.scalar(
                    select(Run)
                    .where(
                        Run.kind == "conversation_link",
                        Run.input_data["scope"].as_string() == scope,
                        Run.input_data["chat_id"].as_string() == chat_id,
                    )
                    .order_by(Run.created_at.desc())
                    .limit(1)
                )
                result["retry"] = retry_view(latest) if latest else None
                try:
                    capture_conversation(session, state, settings)
                    result["source_status"] = (
                        "processing"
                        if state.active_run_id
                        else (state.error_code or "current")
                    )
                except BoardProblem as exc:
                    result["source_status"] = exc.code
            return result

    return handle(read, response)


@router.get("/questions")
def sessions(chat_id: str, response: Response, actor=Depends(operator_actor)):
    return handle(lambda: service.list_sessions(actor, chat_id), response)


@router.post("/questions", status_code=201)
def create(payload: SessionInput, response: Response, actor=Depends(operator_actor)):
    return handle(
        lambda: service.create_session(
            payload.chat_id,
            actor,
            client_request_id=payload.client_request_id,
            alert_id=payload.alert_id,
            evidence_version=payload.evidence_version,
        ),
        response,
    )


@router.get("/questions/{identifier}")
def read(identifier: UUID, response: Response, actor=Depends(operator_actor)):
    return handle(lambda: service.get_session(identifier, actor), response)


@router.post("/questions/{identifier}/turns", status_code=202)
def ask(
    identifier: UUID,
    payload: QuestionInput,
    response: Response,
    actor=Depends(operator_actor),
):
    return handle(
        lambda: service.enqueue_question(
            identifier,
            actor,
            payload.request_id,
            payload.question,
            payload.expected_revision,
        ),
        response,
    )


@router.post("/questions/{identifier}/turns/{request_id}/retry", status_code=202)
def retry(
    identifier: UUID,
    request_id: UUID,
    response: Response,
    actor=Depends(operator_actor),
):
    return handle(
        lambda: service.retry_question(identifier, actor, request_id), response
    )
