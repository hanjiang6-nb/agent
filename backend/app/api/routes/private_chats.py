from uuid import UUID
from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from app.api.routes.feishu import require_operator
from app.api.routes.project_analyses import handle
from app.db.session import SessionLocal
from app.models.private_chat import PrivateChannel
from app.repositories.project_analyses import config_scope
from app.services.private_chats import queue_private_message

router = APIRouter(
    prefix="/api/v1/feishu/project",
    tags=["私聊"],
    dependencies=[Depends(require_operator)],
)


class PrivateMessageInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    project_chat_id: str = Field(min_length=1, max_length=200)
    user_open_id: str = Field(pattern=r"^ou_[a-zA-Z0-9]+$", max_length=200)
    text: str = Field(min_length=1, max_length=6000)
    request_id: UUID


@router.post("/private-messages", status_code=202)
def send(payload: PrivateMessageInput, response: Response):
    return handle(
        lambda: queue_private_message(
            payload.project_chat_id,
            payload.user_open_id,
            payload.text,
            payload.request_id,
        ),
        response,
    )


@router.get("/private-channels")
def channels(response: Response):
    def read():
        settings, scope = config_scope()
        with SessionLocal() as session:
            return [
                {
                    "name": r.name,
                    "user_open_id": r.user_id,
                    "project_chat_id": r.project_chat_id,
                    "chat_id": r.chat_id,
                    "state": r.state,
                    "verified_at": r.verified_at,
                }
                for r in session.scalars(
                    select(PrivateChannel).where(
                        PrivateChannel.scope == scope,
                        PrivateChannel.project_chat_id.in_(settings.allowed_chat_ids),
                    )
                )
            ]

    return handle(read, response)
