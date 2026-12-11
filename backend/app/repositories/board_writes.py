from uuid import uuid4

from sqlalchemy import update, func
from sqlalchemy.dialects.postgresql import insert

from app.db.session import SessionLocal
from app.models.board_write import BoardWrite


def reserve(target, key, payload_hash, fields, evidence, *, state="sending"):
    with SessionLocal.begin() as session:
        inserted = session.scalar(insert(BoardWrite).values(
            target=target, key=key, payload_hash=payload_hash, fields=fields,
            evidence=evidence, client_token=str(uuid4()), state=state,
        ).on_conflict_do_nothing().returning(BoardWrite.key))
        row = session.get(BoardWrite, (target, key))
        return bool(inserted), {name: getattr(row, name) for name in (
            "payload_hash", "fields", "client_token", "state", "record_id")}


def claim_send(target, key):
    """先持久化发送意图再访问外部；仅一个执行者可从 ready 进入 sending。"""
    with SessionLocal.begin() as session:
        return session.scalar(update(BoardWrite).where(BoardWrite.target == target,
            BoardWrite.key == key, BoardWrite.state == "ready").values(
                state="sending", updated_at=func.now()).returning(BoardWrite.key)) is not None


def mark(target, key, *, state, record_id=None, error_code=None):
    with SessionLocal.begin() as session:
        # 已确认成功后，迟到的网络错误不能覆盖成功状态。
        session.execute(update(BoardWrite).where(
            BoardWrite.target == target, BoardWrite.key == key,
            BoardWrite.state != "succeeded",
        ).values(state=state, record_id=record_id, error_code=error_code, updated_at=func.now()))
