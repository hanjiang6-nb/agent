import logging

from fastapi import APIRouter, HTTPException
from sqlalchemy.exc import SQLAlchemyError

from app.db.connection import get_database_info


logger = logging.getLogger(__name__)

router = APIRouter(tags=["健康检查"])


@router.get("/healthz")
def healthz():
    return {"status": "alive"}


@router.get("/readyz")
def readyz():
    try:
        database_info = get_database_info()
    except SQLAlchemyError as exc:
        logger.warning(
            "Database readiness check failed: %s",
            type(exc).__name__,
        )

        raise HTTPException(
            status_code=503,
            detail="数据库暂时不可用",
        ) from None

    return {
        "status": "ready",
        "database": database_info,
    }
