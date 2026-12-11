"""业务分析只开放给本地管理者，通用任务 API 不暴露其上下文。"""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.exc import SQLAlchemyError
import httpx
from app.integrations.feishu.client import FeishuAPIError

from app.api.routes.feishu import require_operator
from app.repositories.project_analyses import (
    list_analyses,
    request_analysis,
    retry_analysis,
)
from app.services.project_board import BoardProblem
from app.repositories.analysis_reviews import (
    ReviewInput,
    FeedbackInput,
    submit_review,
    append_feedback,
    retry_writeback,
)
from app.repositories.investigations import list_investigations
from app.repositories.conversations import (
    TopicFeedbackInput,
    reconsider_topic,
    list_conversations,
    retry_association,
)
from app.services.task_bridge import ConflictResolution, resolve_conflict
from app.services.task_lifecycle import DecisionInput, decide, list_workflows
from app.services.project_attention import notifications_enabled
from app.services.bot_receivers import ReceiverInput, register_receiver, list_receivers

router = APIRouter(
    prefix="/api/v1/feishu/project",
    tags=["项目分析"],
    dependencies=[Depends(require_operator)],
)


@router.get("/responsibilities")
def responsibilities(response: Response):
    from app.repositories.responsibilities import list_responsibilities

    return handle(lambda: {"items": list_responsibilities()}, response)


@router.get("/bot-receivers")
def bot_receivers(response: Response):
    return handle(lambda: {"items": list_receivers()}, response)


@router.put("/chats/{chat_id}/bot-receivers/{open_id}")
def bot_receiver(
    chat_id: str, open_id: str, payload: ReceiverInput, response: Response
):
    return handle(lambda: register_receiver(chat_id, open_id, payload), response)


@router.get("/task-workflows")
def task_workflows(response: Response):
    return handle(lambda: {"items": list_workflows()}, response)


@router.post("/oral-tasks/{task_id}/decisions")
def task_decision(task_id: UUID, payload: DecisionInput, response: Response):
    return handle(lambda: decide(task_id, payload), response)


@router.get("/conversations")
def conversations(response: Response):
    return handle(lambda: {"items": list_conversations()}, response)


@router.post("/oral-tasks/{task_id}/resolve-conflict")
def resolve_task_conflict(
    task_id: UUID, payload: ConflictResolution, response: Response
):
    return handle(lambda: resolve_conflict(task_id, payload), response)


@router.post("/conversations/{chat_id}/topics/{topic_id}/feedback", status_code=202)
def topic_feedback(
    chat_id: str, topic_id: UUID, payload: TopicFeedbackInput, response: Response
):
    return handle(lambda: reconsider_topic(chat_id, topic_id, payload), response)


@router.post("/conversations/{chat_id}/retry", status_code=202)
def retry_conversation(chat_id: str, response: Response):
    return handle(lambda: retry_association(chat_id), response)


def handle(operation, response):
    response.headers["Cache-Control"] = "no-store"
    try:
        return operation()
    except BoardProblem as exc:
        raise HTTPException(
            exc.status, {"code": exc.code, "message": exc.message}
        ) from None
    except SQLAlchemyError:
        raise HTTPException(503, "分析数据库暂不可用") from None
    except (httpx.HTTPError, FeishuAPIError):
        raise HTTPException(502, "飞书身份或消息查询暂不可用") from None
    except ValueError:
        raise HTTPException(503, "项目分析配置无效") from None


@router.get("/analyses")
def analyses(response: Response):
    return handle(
        lambda: {"items": list_analyses(), "notifications_enabled": notifications_enabled()}, response
    )


@router.get("/investigations")
def investigations(response: Response):
    return handle(lambda: {"items": list_investigations()}, response)


@router.post("/tasks/{record_id}/analysis", status_code=202)
def analyze(record_id: str, response: Response):
    return handle(lambda: request_analysis(record_id), response)


@router.post("/analyses/{run_id}/retry", status_code=202)
def retry(run_id: UUID, response: Response):
    return handle(lambda: retry_analysis(run_id), response)


@router.post("/analyses/{run_id}/review")
def review(run_id: UUID, payload: ReviewInput, response: Response):
    return handle(lambda: submit_review(run_id, payload), response)


@router.post("/analyses/{run_id}/feedback")
def feedback(run_id: UUID, payload: FeedbackInput, response: Response):
    return handle(lambda: append_feedback(run_id, payload), response)


@router.post("/analyses/{run_id}/writeback/retry", status_code=202)
def writeback_retry(run_id: UUID, response: Response):
    return handle(lambda: retry_writeback(run_id), response)
