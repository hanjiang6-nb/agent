from datetime import datetime, timezone

from sqlalchemy import func, or_, and_, select, update
from sqlalchemy.dialects.postgresql import insert

from app.db.session import SessionLocal
from app.models.feishu import (
    FeishuConnection,
    FeishuMessage,
    FeishuReceipt,
    FeishuSyncCursor,
)


def _factory(factory):
    return factory if factory is not None else SessionLocal


def _ensure_connection(session, app_id):
    session.execute(
        insert(FeishuConnection).values(app_id=app_id).on_conflict_do_nothing()
    )


def update_connection(app_id, *, state=None, heartbeat=False, session_factory=None):
    with _factory(session_factory).begin() as session:
        _ensure_connection(session, app_id)
        values = {}
        if state is not None:
            values.update(sync_state=state, state_changed_at=func.now())
        if heartbeat:
            values["process_heartbeat_at"] = func.now()
        if values:
            session.execute(
                update(FeishuConnection)
                .where(FeishuConnection.app_id == app_id)
                .values(**values)
            )


def record_rejection(app_id, *, session_factory=None):
    with _factory(session_factory).begin() as session:
        _ensure_connection(session, app_id)
        session.execute(
            update(FeishuConnection)
            .where(FeishuConnection.app_id == app_id)
            .values(
                rejected_count=FeishuConnection.rejected_count + 1,
                last_observed_at=func.now(),
            )
        )


def persist_message(payload, digest, text, *, session_factory=None):
    app_id = payload["app_id"]
    with _factory(session_factory).begin() as session:
        session.execute(select(func.set_config("statement_timeout", "3000", True)))
        _ensure_connection(session, app_id)
        inserted = session.scalar(
            insert(FeishuReceipt)
            .values(
                app_id=app_id,
                observation_id=digest,
                chat_id=payload["chat_id"],
                message_id=payload["message_id"],
                payload_hash=digest,
                payload=payload,
            )
            .on_conflict_do_nothing()
            .returning(FeishuReceipt.observation_id)
        )
        if inserted is None:
            outcome = "duplicate_observation"
        else:
            values = {key: value for key, value in payload.items() if key != "source"}
            values.update(text=text, last_observation_id=digest)
            stmt = insert(FeishuMessage).values(**values)
            saved = session.scalar(
                stmt.on_conflict_do_update(
                    index_elements=[FeishuMessage.app_id, FeishuMessage.message_id],
                    set_={
                        key: getattr(stmt.excluded, key)
                        for key in values
                        if key not in ("app_id", "message_id")
                    },
                    where=or_(
                        FeishuMessage.update_time_ms < stmt.excluded.update_time_ms,
                        and_(
                            FeishuMessage.update_time_ms
                            == stmt.excluded.update_time_ms,
                            stmt.excluded.deleted.is_(True),
                            FeishuMessage.deleted.is_(False),
                        ),
                        # 升级后可补齐同版本的结构化回复关系，不覆盖更高版本/已撤回消息。
                        and_(
                            FeishuMessage.update_time_ms
                            == stmt.excluded.update_time_ms,
                            FeishuMessage.deleted.is_(False),
                            stmt.excluded.deleted.is_(False),
                            or_(
                                and_(
                                    FeishuMessage.parent_id.is_(None),
                                    stmt.excluded.parent_id.is_not(None),
                                ),
                                and_(
                                    FeishuMessage.root_id.is_(None),
                                    stmt.excluded.root_id.is_not(None),
                                ),
                                and_(
                                    FeishuMessage.mentions == [],
                                    stmt.excluded.mentions != [],
                                ),
                            ),
                        ),
                    ),
                ).returning(FeishuMessage.message_id)
            )
            outcome = "saved" if saved else "duplicate_message"
        counters = {"last_observed_at": func.now()}
        if outcome == "saved":
            counters.update(
                accepted_count=FeishuConnection.accepted_count + 1,
                last_saved_at=func.now(),
            )
        else:
            counters["duplicate_count"] = FeishuConnection.duplicate_count + 1
        session.execute(
            update(FeishuConnection)
            .where(FeishuConnection.app_id == app_id)
            .values(**counters)
        )
        return outcome


def get_cursor(app_id, chat_id, *, session_factory=None):
    with _factory(session_factory)() as session:
        row = session.get(FeishuSyncCursor, (app_id, chat_id))
        return row.completed_through if row else None


def advance_cursor(app_id, chat_id, end_time, *, session_factory=None):
    with _factory(session_factory).begin() as session:
        stmt = insert(FeishuSyncCursor).values(
            app_id=app_id, chat_id=chat_id, completed_through=end_time
        )
        session.execute(
            stmt.on_conflict_do_update(
                index_elements=[FeishuSyncCursor.app_id, FeishuSyncCursor.chat_id],
                set_={
                    "completed_through": func.greatest(
                        FeishuSyncCursor.completed_through,
                        stmt.excluded.completed_through,
                    ),
                    "last_success_at": func.now(),
                },
            )
        )


def list_messages(settings, *, limit=50, offset=0, chat_id=None, session_factory=None):
    allowed = settings.allowed_chat_ids
    if chat_id is not None:
        allowed = allowed.intersection({chat_id})
    conditions = [
        FeishuMessage.app_id == settings.app_id,
        FeishuMessage.chat_id.in_(allowed),
    ]
    with _factory(session_factory)() as session:
        total = session.scalar(
            select(func.count()).select_from(FeishuMessage).where(*conditions)
        )
        messages = session.scalars(
            select(FeishuMessage)
            .where(*conditions)
            .order_by(
                FeishuMessage.create_time_ms.desc(), FeishuMessage.message_id.desc()
            )
            .limit(limit)
            .offset(offset)
        ).all()
        fields = (
            "message_id",
            "chat_id",
            "sender_id",
            "sender_type",
            "message_type",
            "text",
            "deleted",
            "create_time_ms",
            "update_time_ms",
            "received_at",
            "last_observation_id",
            "parent_id",
            "root_id",
            "mentions",
        )
        return {
            "items": [{key: getattr(m, key) for key in fields} for m in messages],
            "total": total,
            "limit": limit,
            "offset": offset,
        }


def connection_status(settings, *, session_factory=None):
    with _factory(session_factory)() as session:
        row = session.get(FeishuConnection, settings.app_id)
        fields = (
            "sync_state",
            "process_heartbeat_at",
            "state_changed_at",
            "last_observed_at",
            "last_saved_at",
            "accepted_count",
            "duplicate_count",
            "rejected_count",
        )
        state = (
            {key: getattr(row, key) for key in fields}
            if row
            else {"sync_state": "not_started"}
        )
        heartbeat = state.get("process_heartbeat_at")
        state["process_alive"] = bool(
            heartbeat and (datetime.now(timezone.utc) - heartbeat).total_seconds() < 50
        )
        cursors = session.scalars(
            select(FeishuSyncCursor).where(
                FeishuSyncCursor.app_id == settings.app_id,
                FeishuSyncCursor.chat_id.in_(settings.allowed_chat_ids),
            )
        ).all()
        state.update(
            credentials_configured=bool(settings.app_id and settings.app_secret),
            allowed_chat_ids=sorted(settings.allowed_chat_ids),
            mode="history_poll",
            history_complete=False,
            poll_interval_seconds=15,
            initial_lookback_seconds=3600,
            overlap_seconds=120,
            cursors=[
                {
                    "chat_id": c.chat_id,
                    "completed_through": c.completed_through,
                    "last_success_at": c.last_success_at,
                }
                for c in cursors
            ],
        )
        return state
