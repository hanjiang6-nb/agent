import os
import secrets

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.exc import SQLAlchemyError

from app.integrations.feishu.settings import FeishuSettings
from app.repositories.feishu import connection_status, list_messages
from app.services.feishu_directory import display_directory


bearer = HTTPBearer(auto_error=False)


def require_operator(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)):
    expected = os.getenv("EMPLOYEE_OPERATOR_TOKEN", "")
    if not expected:
        raise HTTPException(503, "本地管理密钥尚未配置")
    if credentials is None or not secrets.compare_digest(credentials.credentials.encode(), expected.encode()):
        raise HTTPException(401, "请输入正确的本地管理密钥", headers={"WWW-Authenticate": "Bearer"})


router = APIRouter(prefix="/api/v1/feishu", tags=["飞书接入"], dependencies=[Depends(require_operator)])


@router.get("/directory")
def directory(response: Response):
    response.headers["Cache-Control"] = "no-store"
    return display_directory()


@router.get("/status")
def status(response: Response):
    response.headers["Cache-Control"] = "no-store"
    try:
        return connection_status(FeishuSettings.from_env())
    except SQLAlchemyError:
        raise HTTPException(503, "接入状态存储暂不可用") from None


@router.get("/messages")
def messages(response: Response, limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0, le=10000),
             chat_id: str | None = Query(None, max_length=200)):
    response.headers["Cache-Control"] = "no-store"
    settings = FeishuSettings.from_env()
    if chat_id is not None and chat_id not in settings.allowed_chat_ids:
        raise HTTPException(403, "该群不在允许读取的范围内")
    try:
        return list_messages(settings, limit=limit, offset=offset, chat_id=chat_id)
    except SQLAlchemyError:
        raise HTTPException(503, "消息存储暂不可用") from None
