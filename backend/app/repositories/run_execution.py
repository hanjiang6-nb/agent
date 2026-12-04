import json
from datetime import timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.db.session import SessionLocal
from app.models.run import Run

from app.repositories.run_lease import (
    LEASE_SECONDS,
    active_lease_conditions,
    lock_run,
)

def claim_next_run(
    worker_id: str,
    *,
    session_factory: sessionmaker[Session] = SessionLocal,
) -> dict | None:
    if not worker_id.strip() or len(worker_id) > 100:
        raise ValueError("worker_id 必须非空且不超过 100 个字符")

    with session_factory.begin() as session:
        statement = (
            select(Run)
            .where(Run.status == "pending")
            .order_by(Run.created_at, Run.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        run = session.scalars(statement).first()
        if run is None:
            return None

        run.status = "running"
        run.worker_id = worker_id
        run.execution_version += 1
        run.started_at = func.clock_timestamp()
        run.finished_at = None

        run.heartbeat_at = func.clock_timestamp()
        run.lease_expires_at = (
            func.clock_timestamp()
            + timedelta(seconds=LEASE_SECONDS)
        )

        run.updated_at = func.clock_timestamp()
        session.flush()
        data = run.to_dict(include_execution=True)
    # 领取事务到这里已经提交；模型和工具调用必须在事务之外进行。
    return data


def finish_run(
    run_id: UUID,
    worker_id: str,
    execution_version: int,
    status: Literal["succeeded", "failed", "needs_attention"],
    result: dict | None = None,
    error: str | None = None,
    *,
    session_factory: sessionmaker[Session] = SessionLocal,
) -> bool:
    if status not in {"succeeded", "failed", "needs_attention"}:
        raise ValueError("不支持的结束状态")
    if status == "succeeded":
        if not isinstance(result, dict) or error is not None:
            raise ValueError("成功任务必须有字典结果，且不能包含错误")
    elif not isinstance(error, str) or not error.strip():
        raise ValueError("失败或待确认任务必须说明原因")
    if result is not None:
        if not isinstance(result, dict):
            raise ValueError("任务结果必须是字典")
        json.dumps(result, ensure_ascii=False, allow_nan=False)

    # 条件检查与更新是一条 UPDATE；不能先查版本再无条件覆盖。
    statement = (
        update(Run)
        .where(
            *active_lease_conditions(
                run_id,
                worker_id,
                execution_version,
            )
        )
        .values(
            status=status,
            result=result,
            error=error,
            finished_at=func.clock_timestamp(),
            updated_at=func.clock_timestamp(),
            lease_expires_at=None,
        )
        .returning(Run.id)
        .execution_options(synchronize_session=False)
    )
    with session_factory.begin() as session:
        if not lock_run(session, run_id):
            return False
        updated_id = session.execute(statement).scalar_one_or_none()
    return updated_id is not None
