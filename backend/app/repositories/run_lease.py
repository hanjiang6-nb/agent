from datetime import timedelta
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.db.session import SessionLocal
from app.models.run import Run


LEASE_SECONDS = 60
HEARTBEAT_INTERVAL_SECONDS = 15
HEARTBEAT_TIMEOUT_SECONDS = 5


def lock_run(session: Session, run_id: UUID) -> bool:
    """先取得行锁，使后续 UPDATE 的时间检查发生在等待锁之后。"""
    statement = select(Run.id).where(Run.id == run_id).with_for_update()
    return session.execute(statement).scalar_one_or_none() is not None


def active_lease_conditions(
    run_id: UUID,
    worker_id: str,
    execution_version: int,
) -> tuple:
    """提交结果和续租共用同一套身份、版本、有效期规则。"""
    return (
        Run.id == run_id,
        Run.status == "running",
        Run.worker_id == worker_id,
        Run.execution_version == execution_version,
        Run.lease_expires_at > func.clock_timestamp(),
    )


def renew_lease(
    run_id: UUID,
    worker_id: str,
    execution_version: int,
    *,
    session_factory: sessionmaker[Session] = SessionLocal,
) -> bool:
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
            heartbeat_at=func.clock_timestamp(),
            lease_expires_at=(
                func.clock_timestamp()
                + timedelta(seconds=LEASE_SECONDS)
            ),
            updated_at=func.clock_timestamp(),
        )
        .returning(Run.id)
        .execution_options(synchronize_session=False)
    )

    with session_factory.begin() as session:
        if not lock_run(session, run_id):
            return False
        updated_id = session.execute(statement).scalar_one_or_none()

    return updated_id is not None
