from fastapi import APIRouter

from app.api.routes.agent import router as agent_router
from app.api.routes.health import router as health_router
from app.api.routes.runs import router as runs_router
from app.api.routes.feishu import router as feishu_router
from app.api.routes.project_board import router as project_board_router
from app.api.routes.project_analyses import router as project_analyses_router
from app.api.routes.project_questions import router as project_questions_router
from app.api.routes.private_chats import router as private_chats_router
from app.api.routes.project_attention import router as project_attention_router
from app.api.routes.engineering import router as engineering_router

router = APIRouter()
router.include_router(health_router)
router.include_router(agent_router)
router.include_router(runs_router)
router.include_router(feishu_router)
router.include_router(project_board_router)
router.include_router(project_analyses_router)
router.include_router(project_questions_router)
router.include_router(private_chats_router)
router.include_router(project_attention_router)
router.include_router(engineering_router)
