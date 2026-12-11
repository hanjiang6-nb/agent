import json
from uuid import UUID

from sqlalchemy import func, update
from sqlalchemy.orm import Session, sessionmaker

from app.agent.checkpoint import AgentCheckpoint
from app.db.session import SessionLocal
from app.models.run import Run
from app.repositories.run_lease import (
    active_lease_conditions,
    lock_run,
)


def save_checkpoint(
    run_id: UUID,
    worker_id: str,
    execution_version: int,
    checkpoint: AgentCheckpoint,
    *,
    session_factory: sessionmaker[Session] = SessionLocal,
) -> bool:
    # 将 Pydantic 对象转换为可保存的字典。
    payload = checkpoint.model_dump(mode="json")

    # 检查是否为标准 JSON 数据，拒绝 NaN 等非法数值。
    json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
    )

    # 没有检查点时，把当前序号视为 0。
    current_sequence = func.coalesce(
        Run.checkpoint["sequence"].as_integer(),
        0,
    )

    statement = (
        update(Run)
        .where(
            *active_lease_conditions(
                run_id,
                worker_id,
                execution_version,
            ),
            current_sequence == checkpoint.sequence - 1,
        )
        .values(
            checkpoint=payload,
            updated_at=func.clock_timestamp(),
        )
        .returning(Run.id)
        .execution_options(synchronize_session=False)
    )

    with session_factory.begin() as session:
        # 在同一个事务内先取得行锁。
        if not lock_run(session, run_id):
            return False

        # 获得锁后，再执行当前时间和执行身份的校验。
        updated_id = session.execute(
            statement
        ).scalar_one_or_none()

    # 离开事务块且提交成功后，才返回成功。
    return updated_id is not None