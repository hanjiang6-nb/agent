"""仅本地管理者可读写的项目看板入口。"""
from contextlib import contextmanager
from typing import Literal
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy.exc import SQLAlchemyError

from app.api.routes.feishu import require_operator
from app.api.routes.project_questions import operator_actor
from app.api.routes.project_analyses import handle
from app.integrations.feishu.bitable import BoardSettings, ProjectBoard
from app.integrations.feishu.client import FeishuAPIError, FeishuClient
from app.integrations.feishu.settings import FeishuSettings
from app.services.project_board import BoardProblem, RiskInput, write_risk
from app.services.project_attention import notifications_enabled
from app.services.task_nudges import request_task_nudge
from app.repositories.task_sync import read_snapshot, scope_for

router = APIRouter(prefix="/api/v1/feishu/project", tags=["项目风险协作"],
                   dependencies=[Depends(require_operator)])


@contextmanager
def connection():
    client = None
    try:
        config = BoardSettings.from_env()
        settings = FeishuSettings.from_env()
        client = FeishuClient(settings)
        yield ProjectBoard(client, config), settings
    except BoardProblem as exc:
        raise HTTPException(exc.status, {"code": exc.code, "message": exc.message}) from None
    except FeishuAPIError as exc:
        raise HTTPException(502, {"code": exc.code, "message": "飞书接口拒绝请求，请检查应用权限及表格授权"}) from None
    except httpx.HTTPError:
        raise HTTPException(502, "飞书网络请求失败，请稍后重试读取") from None
    except SQLAlchemyError:
        raise HTTPException(503, "本地项目数据库暂不可用，请稍后重试") from None
    except ValueError:
        raise HTTPException(503, "多维表格配置无效或尚未完成") from None
    finally:
        if client:
            client.close()


@router.get("")
def overview(response: Response):
    response.headers["Cache-Control"] = "no-store"
    with connection() as (board, settings):
        snapshot = read_snapshot(scope_for(settings.app_id, board.settings))
        # 风险表尚未接入后台同步。远端不可用时仍展示本地任务，明确风险未知而非空表。
        risk_error = None
        try:
            risks = board.records(board.settings.risks_table)
        except (FeishuAPIError, httpx.HTTPError) as exc:
            risks = None
            risk_error = exc.code if isinstance(exc, FeishuAPIError) else type(exc).__name__
        return {**snapshot, "risks": risks, "risk_error": risk_error,
                "tasks_url": board.url(board.settings.tasks_table),
                "risks_url": board.url(board.settings.risks_table),
                "mode": "manual_review", "automatic_analysis": True, "notifications_enabled": notifications_enabled()}


@router.get("/tasks")
def local_tasks(response: Response):
    """纯数据库读取；API 调用绝不触发采集。"""
    response.headers["Cache-Control"] = "no-store"
    try:
        return read_snapshot(scope_for(FeishuSettings.from_env().app_id, BoardSettings.from_env()))
    except SQLAlchemyError:
        raise HTTPException(503, "本地任务数据库暂不可用") from None
    except ValueError:
        raise HTTPException(503, "多维表格配置无效或尚未完成") from None


@router.post("/risks")
def create_risk(payload: RiskInput, response: Response):
    response.headers["Cache-Control"] = "no-store"
    with connection() as (board, settings):
        return write_risk(board, settings, payload)


class NudgeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    target_role: Literal["owner", "development", "testing"] = "owner"


@router.post("/chats/{chat_id}/tasks/{record_id}/nudges")
def nudge_task(chat_id: str, record_id: str, payload: NudgeInput, response: Response, actor=Depends(operator_actor)):
    return handle(lambda: request_task_nudge(chat_id=chat_id, record_id=record_id, actor=actor,
                                             request_id=payload.request_id, target_role=payload.target_role), response)
