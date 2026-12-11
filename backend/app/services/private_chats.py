"""Explicit private-project routing, member verification and inbox coordination."""

from datetime import datetime, timezone, timedelta
from dataclasses import dataclass
from typing import NamedTuple
import re
from uuid import UUID, uuid5, NAMESPACE_URL
from sqlalchemy import select, func, or_
from sqlalchemy.dialects.postgresql import insert
from app.db.session import SessionLocal
from app.models.private_chat import PrivateChannel
from app.models.feishu import FeishuMessage
from app.models.dialogue import QuestionSession, QuestionTurn
from app.models.run import Run
from app.models.sync_operation import SyncOperation
from app.integrations.feishu.client import FeishuClient, FeishuAPIError
from app.repositories.project_analyses import config_scope
from app.services.project_board import BoardProblem


def member_name(client, project_chat, user_id):
    token = None
    seen = set()
    while True:
        params = {"member_id_type": "open_id", "page_size": 100}
        if token:
            params["page_token"] = token
        data = client.get(f"im/v1/chats/{project_chat}/members", params)
        found = next(
            (m for m in data.get("items", []) if m.get("member_id") == user_id), None
        )
        if found:
            return found.get("name") or user_id
        if not data.get("has_more"):
            break
        token = data.get("page_token")
        if not token or token in seen:
            raise FeishuAPIError("invalid_pagination")
        seen.add(token)
    raise BoardProblem(403, "PRIVATE_PROJECT_DENIED", "接收人不在该项目群的成员清单中")


def require_channel(
    session, settings, scope, user_id, *, project=None, chat=None, active=True
):
    row = session.get(PrivateChannel, (scope, user_id))
    if (
        not row
        or row.app_id != settings.app_id
        or row.project_chat_id not in settings.allowed_chat_ids
        or (project and row.project_chat_id != project)
        or (chat and row.chat_id != chat)
        or row.state not in ({"active"} if active else {"pending", "active"})
    ):
        raise BoardProblem(
            403, "PRIVATE_PROJECT_DENIED", "私聊接收身份或项目授权不匹配"
        )
    if not row.verified_at or row.verified_at < datetime.now(timezone.utc) - timedelta(
        seconds=90
    ):
        raise BoardProblem(409, "PRIVATE_ACCESS_STALE", "等待重新核验项目成员身份")
    return row


def require_private_session(session, settings, row):
    return require_channel(
        session,
        settings,
        row.scope,
        row.actor.removeprefix("feishu:"),
        project=row.chat_id,
        chat=row.delivery_chat_id,
    )


def queue_private_message(
    project_chat, user_id, text, request_id, *, session_factory=SessionLocal
):
    from app.services.task_bridge import add_operation

    settings, scope = config_scope()
    if project_chat not in settings.allowed_chat_ids:
        raise BoardProblem(403, "SOURCE_DENIED", "项目群未授权")
    client = FeishuClient(settings)
    try:
        name = member_name(client, project_chat, user_id)
    finally:
        client.close()
    key = "private-message:" + str(request_id)
    with session_factory.begin() as session:
        session.execute(
            insert(PrivateChannel)
            .values(
                scope=scope,
                user_id=user_id,
                app_id=settings.app_id,
                project_chat_id=project_chat,
                name=name,
                state="pending",
                verified_at=func.now(),
            )
            .on_conflict_do_nothing()
        )
        row = session.get(PrivateChannel, (scope, user_id), with_for_update=True)
        if row.project_chat_id != project_chat or row.state not in (
            "pending",
            "active",
        ):
            raise BoardProblem(
                409,
                "PRIVATE_BINDING_CONFLICT",
                "该私聊已绑定其他项目或已停用，请先处理授权",
            )
        row.verified_at = func.now()
        payload = {"text": text, "private_user_id": user_id}
        old = session.get(SyncOperation, key)
        if old and (
            old.scope != scope or old.chat_id != project_chat or old.payload != payload
        ):
            raise BoardProblem(
                409, "IDEMPOTENCY_CONFLICT", "同一请求号不能改变收件人或内容"
            )
        if not old:
            add_operation(
                session,
                key=key,
                scope=scope,
                chat=project_chat,
                kind="notify_chat",
                payload=payload,
            )
        return {
            "operation_key": key,
            "name": name,
            "state": old.state if old else "ready",
            "chat_id": row.chat_id,
        }


def refresh_private_access(client, settings, *, session_factory=SessionLocal):
    with session_factory() as session:
        rows = [
            (r.scope, r.user_id, r.project_chat_id)
            for r in session.scalars(
                select(PrivateChannel).where(
                    PrivateChannel.app_id == settings.app_id,
                    PrivateChannel.state.in_(["pending", "active"]),
                )
            )
        ]
    for scope, user, project in rows:
        try:
            if project not in settings.allowed_chat_ids:
                raise BoardProblem(403, "SOURCE_DENIED", "项目已停用")
            member_name(client, project, user)
        except BoardProblem:
            with session_factory.begin() as session:
                row = session.get(PrivateChannel, (scope, user))
                row.state = "revoked"
                row.verified_at = None
            continue
        with session_factory.begin() as session:
            row = session.get(PrivateChannel, (scope, user))
            row.verified_at = func.now()


def private_sources(settings, *, session_factory=SessionLocal):
    with session_factory() as session:
        return [
            r.chat_id
            for r in session.scalars(
                select(PrivateChannel).where(
                    PrivateChannel.app_id == settings.app_id,
                    PrivateChannel.state == "active",
                    PrivateChannel.project_chat_id.in_(settings.allowed_chat_ids),
                    PrivateChannel.verified_at >= func.now() - timedelta(seconds=90),
                )
            )
        ]


def private_ingest_allowed(session, settings, chat, sender_id=None, sender_type=None):
    row = session.scalar(
        select(PrivateChannel).where(
            PrivateChannel.app_id == settings.app_id,
            PrivateChannel.chat_id == chat,
            PrivateChannel.state == "active",
            PrivateChannel.project_chat_id.in_(settings.allowed_chat_ids),
            PrivateChannel.verified_at >= func.now() - timedelta(seconds=90),
        )
    )
    if not row:
        return False
    return (
        sender_id is None
        or (sender_type == "user" and sender_id == row.user_id)
        or (sender_type == "app" and sender_id == settings.app_id)
    )


def private_delivery_target(client, settings, op, *, session_factory=SessionLocal):
    user = op["payload"]["private_user_id"]
    member_name(client, op["chat_id"], user)  # fresh check immediately before sending
    with session_factory.begin() as session:
        row = session.get(PrivateChannel, (op["scope"], user))
        if row:
            row.verified_at = func.now()
            session.flush()
        row = require_channel(
            session, settings, op["scope"], user, project=op["chat_id"], active=False
        )
        return row.chat_id


def bind_delivery(client, settings, op, data, *, session_factory=SessionLocal):
    chat = data.get("chat_id")
    if not chat:
        raise FeishuAPIError("private_chat_id_missing")
    info = client.get("im/v1/chats/" + chat, {})
    if info.get("chat_mode") != "p2p":
        raise BoardProblem(409, "PRIVATE_TARGET_INVALID", "发送目标不是私聊")
    with session_factory.begin() as session:
        row = require_channel(
            session,
            settings,
            op["scope"],
            op["payload"]["private_user_id"],
            project=op["chat_id"],
            active=False,
        )
        if row.chat_id and row.chat_id != chat:
            raise BoardProblem(409, "PRIVATE_TARGET_CHANGED", "私聊目标发生变化")
        row.chat_id = chat
        # Mark active only after caller has verified message sender, content and destination.
    return chat


def activate_delivery(settings, op, *, session_factory=SessionLocal):
    with session_factory.begin() as session:
        row = require_channel(
            session,
            settings,
            op["scope"],
            op["payload"]["private_user_id"],
            project=op["chat_id"],
            active=False,
        )
        row.state = "active"


@dataclass(frozen=True)
class PrivateRoute:
    target: tuple[UUID | None, str | None, int | None]
    focus: "PrivateFocus | None" = None


class PrivateFocus(NamedTuple):
    alert_id: str
    version: int
    source_id: str
    observation: str


def prior_focus(session, previous, selection, turn):
    """Ground a turn in the sender's words, never in an assistant's proposed assignment."""
    from app.agent.private_question import (
        TaskAwarePrivateIntent,
        grounded_task_request,
        named_reminder,
    )

    if selection.deleted or selection.text != turn.question:
        return None
    run = session.get(Run, turn.run_id)
    interpretation = (run.result or {}).get("question_interpretation") if run else None
    if not interpretation:
        if previous.alert_id and (selection.parent_id or selection.root_id):
            return PrivateFocus(
                previous.alert_id,
                previous.alert_evidence_version,
                selection.message_id,
                selection.last_observation_id,
            )
        return None
    frozen = run.input_data
    if (
        run.kind,
        run.status,
        run.goal,
        frozen.get("session_id"),
        frozen.get("actor"),
        frozen.get("scope"),
        frozen.get("chat_id"),
    ) != (
        "project_question",
        "succeeded",
        turn.question,
        str(previous.id),
        previous.actor,
        previous.scope,
        previous.chat_id,
    ):
        return None
    if (
        frozen.get("private_question_protocol") == 1
        and interpretation["kind"] == "project_question"
    ):
        # Apply the same independently verifiable field/subject rule to a retained
        # first-generation decision; the original audit and answer are immutable.
        original = TaskAwarePrivateIntent.model_validate(
            {**interpretation, "task_fact": None}
        )
        interpretation = grounded_task_request(
            original, turn.question, frozen
        ).model_dump()
    kind = interpretation["kind"]
    if kind != "reminder_question":
        return None
    reminders = frozen.get("recent_reminders", [])
    named = named_reminder(
        interpretation.get("subject_quote"), turn.question, reminders
    )
    chosen = interpretation.get("reminder_id")
    carried = frozen.get("previously_selected_reminder") or {}
    anchor = selection
    if not named or named["alert_id"] != chosen:
        if carried.get("alert_id") != chosen:
            return None
        if carried.get("source_message_id"):
            anchor = session.get(
                FeishuMessage, (selection.app_id, carried["source_message_id"])
            )
            if (
                not anchor
                or anchor.deleted
                or anchor.sender_type != "user"
                or (anchor.chat_id, anchor.sender_id)
                != (selection.chat_id, selection.sender_id)
                or anchor.last_observation_id != carried.get("source_observation")
            ):
                return None
    return next(
        (
            PrivateFocus(
                chosen,
                r["origin_revision"],
                anchor.message_id,
                anchor.last_observation_id,
            )
            for r in reminders
            if r["alert_id"] == chosen
        ),
        None,
    )


def private_question_target(session, scope, binding, message):
    return private_question_route(session, scope, binding, message).target


def answer_delivered_before(session, settings, row, source, incoming_ms, run_id):
    """Check the delivery of this answer to the conversation visible to this reader."""
    op = session.get(SyncOperation, "question-answer:" + str(run_id))
    if (
        not op
        or op.state != "succeeded"
        or not op.message_id
        or op.scope != row.scope
        or op.chat_id != row.chat_id
        or op.payload.get("private_user_id") != (source.sender_id if row.channel == "feishu_private" else None)
        or op.payload.get("reply_message_id") != source.message_id
    ):
        return False
    receipt = session.get(FeishuMessage, (settings.app_id, op.message_id))
    if not receipt:
        return int(op.updated_at.timestamp() * 1000) <= incoming_ms
    return (
        not receipt.deleted
        and receipt.chat_id == (row.delivery_chat_id or row.chat_id)
        and receipt.sender_type == "app"
        and receipt.sender_id == settings.app_id
        and receipt.parent_id == source.message_id
        and receipt.create_time_ms <= incoming_ms
    )


def private_history_as_of(session, settings, row, history, incoming):
    """Use only the recipient's still-visible questions and replies already delivered at that time."""
    visible = []
    for turn in history:
        source = session.get(
            FeishuMessage, (settings.app_id, turn["source_message_id"])
        )
        if (
            not source
            or source.deleted
            or source.chat_id != row.delivery_chat_id
            or source.sender_type != "user"
            or row.actor != "feishu:" + source.sender_id
            or source.text != turn["question"]
            or (source.create_time_ms, source.message_id)
            >= (incoming.create_time_ms, incoming.message_id)
        ):
            continue
        visible.append(turn)
        if answer_delivered_before(session, settings, row, source, incoming.create_time_ms, turn["run_id"]):
            turn["delivery_state"] = "succeeded"
        else:
            turn["delivery_state"] = "not_sent"
            turn["answer"] = None
    return visible


def private_question_route(session, scope, binding, message):
    """Explicit references select a subject. Only later deliveries can interrupt that choice."""
    from app.services.question_attention import visible_private_receipts

    if (
        binding.scope != scope
        or binding.state != "active"
        or message.app_id != binding.app_id
        or message.chat_id != binding.chat_id
        or message.sender_type != "user"
        or message.sender_id != binding.user_id
        or message.deleted
    ):
        raise BoardProblem(
            403, "PRIVATE_PROJECT_DENIED", "提问来源与私聊接收身份不一致"
        )

    base = (
        scope
        + "/private/"
        + binding.chat_id
        + "/"
        + binding.user_id
        + "/"
        + binding.project_chat_id
    )
    own_sessions = (
        select(QuestionSession, FeishuMessage, QuestionTurn)
        .join(QuestionTurn, QuestionTurn.session_id == QuestionSession.id)
        .join(
            FeishuMessage,
            (FeishuMessage.message_id == QuestionTurn.source_message_id)
            & (FeishuMessage.app_id == binding.app_id),
        )
        .where(
            QuestionSession.scope == scope,
            QuestionSession.chat_id == binding.project_chat_id,
            QuestionSession.delivery_chat_id == binding.chat_id,
            QuestionSession.channel == "feishu_private",
            QuestionSession.actor == "feishu:" + binding.user_id,
            FeishuMessage.chat_id == binding.chat_id,
            FeishuMessage.sender_type == "user",
            FeishuMessage.sender_id == binding.user_id,
            or_(
                FeishuMessage.create_time_ms < message.create_time_ms,
                (FeishuMessage.create_time_ms == message.create_time_ms)
                & (FeishuMessage.message_id < message.message_id),
            ),
        )
    )
    at_ms = message.create_time_ms
    receipts, event_ms = visible_private_receipts(
        scope,
        binding.project_chat_id,
        binding.user_id,
        binding.app_id,
        binding.chat_id,
        at_ms,
    )
    references = list(
        dict.fromkeys(r for r in (message.parent_id, message.root_id) if r)
    )
    for reference in references:
        source = session.get(FeishuMessage, (binding.app_id, reference))
        if source and (
            source.deleted
            or source.chat_id != binding.chat_id
            or source.create_time_ms > at_ms
        ):
            continue
        delivered = session.scalar(
            select(SyncOperation)
            .where(
                SyncOperation.scope == scope,
                SyncOperation.chat_id == binding.project_chat_id,
                SyncOperation.kind == "notify_chat",
                SyncOperation.state == "succeeded",
                SyncOperation.message_id == reference,
                SyncOperation.payload["private_user_id"].as_string() == binding.user_id,
            )
            .limit(1)
        )
        if (
            delivered
            and delivered.key.startswith("attention:")
            and delivered.payload.get("attention_id")
        ):
            if session.scalar(receipts.where(SyncOperation.key == delivered.key)):
                return PrivateRoute(
                    (
                        None,
                        delivered.payload["attention_id"],
                        delivered.payload["attention_version"],
                    )
                )
            continue
        conditions = [QuestionTurn.source_message_id == reference]
        if delivered and delivered.payload.get("question_run_id"):
            conditions.append(
                QuestionTurn.run_id == UUID(delivered.payload["question_run_id"])
            )
        matched = session.execute(own_sessions.where(or_(*conditions)).limit(1)).first()
        if (
            matched
            and not matched[1].deleted
            and matched[1].text == matched[2].question
        ):
            previous = matched[0]
            return PrivateRoute(
                (previous.id, previous.alert_id, previous.alert_evidence_version),
                prior_focus(session, *matched),
            )
    if references:
        return PrivateRoute(
            (uuid5(NAMESPACE_URL, base + "/thread/" + references[-1]), None, None)
        )
    ordinary = PrivateRoute((uuid5(NAMESPACE_URL, base), None, None))
    if re.match(
        r"\s*(?:换(?:一个|个)?(?:话题|问题)|(?:先)?不(?:说|聊|谈)(?:这个|这件事)|另外(?:一个问题|想问|[，,：:]))",
        message.text or "",
    ):
        return ordinary
    last = session.execute(
        own_sessions.order_by(
            FeishuMessage.create_time_ms.desc(), FeishuMessage.message_id.desc()
        ).limit(1)
    ).first()
    if not last:
        return ordinary
    previous, selection, previous_turn = last
    focus = prior_focus(session, previous, selection, previous_turn)
    since = at_ms - int(timedelta(days=7).total_seconds() * 1000)
    if not focus or selection.create_time_ms < since:
        return ordinary
    same_subject = (
        SyncOperation.payload["attention_id"].as_string() == focus.alert_id
    ) & (SyncOperation.payload["attention_version"].as_string() == str(focus.version))
    chosen = session.scalar(
        receipts.where(
            same_subject, event_ms.between(since, selection.create_time_ms)
        ).limit(1)
    )
    if chosen and not session.scalar(
        receipts.where(~same_subject, event_ms >= selection.create_time_ms).limit(1)
    ):
        return PrivateRoute(
            (previous.id, previous.alert_id, previous.alert_evidence_version), focus
        )
    return ordinary


def coordinate_private_questions(*, session_factory=SessionLocal):
    from app.services.project_questions import create_session, enqueue_question

    settings, scope = config_scope()
    with session_factory() as session:
        candidates = []
        for row in session.scalars(
            select(PrivateChannel).where(
                PrivateChannel.scope == scope, PrivateChannel.state == "active"
            )
        ):
            try:
                require_channel(session, settings, scope, row.user_id)
            except BoardProblem:
                continue
            messages = session.scalars(
                select(FeishuMessage)
                .where(
                    FeishuMessage.app_id == settings.app_id,
                    FeishuMessage.chat_id == row.chat_id,
                    FeishuMessage.sender_id == row.user_id,
                    FeishuMessage.sender_type == "user",
                    FeishuMessage.message_type == "text",
                    FeishuMessage.deleted.is_(False),
                    FeishuMessage.create_time_ms
                    >= int(row.enabled_at.timestamp() * 1000),
                    ~select(QuestionTurn.source_message_id)
                    .join(
                        QuestionSession, QuestionSession.id == QuestionTurn.session_id
                    )
                    .where(
                        QuestionTurn.source_message_id == FeishuMessage.message_id,
                        QuestionSession.scope == scope,
                        QuestionSession.delivery_chat_id == row.chat_id,
                        QuestionSession.actor == "feishu:" + row.user_id,
                    )
                    .exists(),
                )
                .order_by(FeishuMessage.create_time_ms, FeishuMessage.message_id)
                .limit(50)
            )
            for m in messages:
                if m.text and len(m.text) <= 4000:
                    candidates.append(
                        (
                            row.project_chat_id,
                            row.chat_id,
                            row.user_id,
                            m.message_id,
                            m.text,
                        )
                    )
    for project, chat, user, message_id, text in candidates:
        actor = "feishu:" + user
        try:
            with session_factory() as session:
                binding = require_channel(
                    session, settings, scope, user, project=project, chat=chat
                )
                message = session.get(FeishuMessage, (settings.app_id, message_id))
                if not message or message.deleted:
                    continue
                identifier, alert_id, version = private_question_target(
                    session, scope, binding, message
                )
            item = create_session(
                project,
                actor,
                channel="feishu_private",
                identifier=identifier,
                delivery_chat_id=chat,
                alert_id=alert_id,
                evidence_version=version,
                session_factory=session_factory,
            )
            enqueue_question(
                item["id"],
                actor,
                uuid5(NAMESPACE_URL, message_id),
                text,
                item["revision"],
                source_message_id=message_id,
                session_factory=session_factory,
            )
        except BoardProblem as exc:
            if exc.status >= 500:
                raise
            # Pending answers, stale collectors and revoked grants are retried next scan.
