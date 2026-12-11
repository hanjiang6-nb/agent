"""与会话一起提交职责记忆，沿用同群协调行锁和输入快照版本校验。"""

from copy import deepcopy
from datetime import datetime, timezone
from sqlalchemy import select
from app.db.session import SessionLocal
from app.models.responsibility import Responsibility, ResponsibilityVersion
from app.models.sync_operation import SyncOperation
from app.repositories.analysis_reviews import digest


def publish_responsibilities(session, run):
    graph = run.result.get("employee_graph")
    if not graph:
        return
    context = run.input_data
    old = {
        r.id: r
        for r in session.scalars(
            select(Responsibility)
            .where(
                Responsibility.scope == context["scope"],
                Responsibility.chat_id == context["chat_id"],
            )
            .with_for_update()
        )
    }
    incoming = {d["id"]: d for d in graph["duties"]}
    changed = set(context["window"]["changed_message_ids"]) if "window" in context else None
    for key in old.keys() | incoming.keys():
        row = old.get(key)
        active = key in incoming
        data = deepcopy(incoming[key] if active else row.data)
        if changed is not None and data["evidence"]["message_id"] not in changed:
            # 未参与本页的原话不触发职责换版。权限、名单发生真实变化时仍须撤掉旧可执行状态。
            if not row or not active or all(
                row.data.get(field) == data.get(field)
                for field in ("authorized", "person", "status")
            ):
                continue
        fingerprint = digest({"active": active, "data": data})
        if row is None:
            row = Responsibility(
                id=key,
                scope=context["scope"],
                chat_id=context["chat_id"],
                revision=0,
                active=active,
                data=data,
                content_hash="",
                run_id=run.id,
            )
            session.add(row)
        if row.content_hash != fingerprint:
            row.revision += 1
            row.data, row.active, row.content_hash = data, active, fingerprint
            row.updated_at = datetime.now(timezone.utc)
            session.flush()
            session.add(
                ResponsibilityVersion(
                    id=key,
                    revision=row.revision,
                    data=data,
                    active=active,
                    run_id=run.id,
                )
            )
        row.run_id = run.id


def list_responsibilities(*, session_factory=SessionLocal):
    from app.repositories.project_analyses import config_scope
    from app.repositories.conversations import current_associations
    from app.services.project_board import BoardProblem

    settings, scope = config_scope()
    with session_factory() as session:
        rows = session.scalars(
            select(Responsibility)
            .where(
                Responsibility.scope == scope,
                Responsibility.chat_id.in_(settings.allowed_chat_ids),
                Responsibility.active.is_(True),
            )
            .order_by(Responsibility.updated_at, Responsibility.id)
        ).all()
        problems = {}
        for chat in settings.allowed_chat_ids:
            try:
                current_associations(session, scope, chat, settings)
            except BoardProblem as exc:
                problems[chat] = exc.message
        values = []
        for row in rows:
            from app.services.bot_dispatch import role_key

            notice = session.get(SyncOperation, role_key(row))
            later = [
                r
                for r in rows
                if r.chat_id == row.chat_id
                and r.data["work_type"] == row.data["work_type"]
                and r.data["source_time"] > row.data["source_time"]
            ]
            values.append(
                {
                    **deepcopy(row.data),
                    "revision": row.revision,
                    "current": not bool(later) and row.data["action"] == "assign",
                    "source_problem": problems.get(row.chat_id),
                    "delivery": (
                        {
                            "status": (
                                "sent_awaiting_receipt"
                                if notice.state == "succeeded"
                                else notice.state
                            ),
                            "message_id": notice.message_id,
                            "error_code": notice.error_code,
                            "recipient_accepted": False,
                        }
                        if notice
                        else None
                    ),
                }
            )
        return values
