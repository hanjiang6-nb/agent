from uuid import UUID

from sqlalchemy.orm import Session, sessionmaker

from app.db.session import SessionLocal
from app.models.run import Run


def create_run(
    goal: str,
    title: str = "",
    *,
    session_factory: sessionmaker[Session] = SessionLocal,
) -> dict:
    with session_factory.begin() as session:
        run = Run(goal=goal, title=title)
        session.add(run)
        session.flush()
        # 在会话内读取数据库生成的默认值，提交成功后才返回给调用者。
        data = run.to_dict()
    return data


def get_run(
    run_id: UUID,
    *,
    session_factory: sessionmaker[Session] = SessionLocal,
) -> dict | None:
    with session_factory() as session:
        run = session.get(Run, run_id)
        # 旧教学接口未鉴权，绝不能返回包含工作数据的内部分析任务。
        return run.to_dict() if run is not None and run.kind == "general" else None
