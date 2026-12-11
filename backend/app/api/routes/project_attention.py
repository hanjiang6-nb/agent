from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field
from app.api.routes.feishu import require_operator
from app.api.routes.project_analyses import handle
from app.services.project_attention import set_subscription, subscription_view

router = APIRouter(
    prefix="/api/v1/feishu/project",
    tags=["主动关注"],
    dependencies=[Depends(require_operator)],
)


class SubscriptionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    project_chat_id: str = Field(min_length=1, max_length=200)
    user_open_id: str = Field(pattern=r"^ou_[a-zA-Z0-9]+$", max_length=200)
    enabled: bool


@router.get("/attention")
def attention(response: Response):
    return handle(subscription_view, response)


@router.put("/attention/subscriptions")
def subscription(body: SubscriptionInput, response: Response):
    return handle(
        lambda: set_subscription(body.project_chat_id, body.user_open_id, body.enabled),
        response,
    )
