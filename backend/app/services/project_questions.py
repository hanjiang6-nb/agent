"""先事务排队，Worker 执行；会话行锁防止同一用户的两轮抢先读取历史。"""

from copy import deepcopy
from uuid import UUID, uuid4, uuid5, NAMESPACE_URL
from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from app.db.session import SessionLocal
from app.models.dialogue import QuestionSession, QuestionTurn, BusinessDialogue
from app.models.run import Run
from app.models.conversation import ConversationObservation, ConversationState
from app.models.feishu import FeishuMessage
from app.models.sync_operation import SyncOperation
from app.repositories.project_analyses import config_scope
from app.services.conversation_context import capture_conversation
from app.services.business_context import build_business_context
from app.services.project_board import BoardProblem
from app.services.question_presentation import present_answer, reply_text
from app.services.message_evidence import load_messages
from app.services.question_attention import (
    focused_context,
    include_alerts,
    read_alert,
    recent_deliveries,
    session_alert,
)
from app.repositories.analysis_reviews import digest
from app.execution.retry_policy import retry_view


def authorized_chat(chat):
    settings, scope = config_scope()
    if chat not in settings.allowed_chat_ids:
        raise BoardProblem(403, "SOURCE_DENIED", "该项目群未授权")
    return settings, scope


def require_session(session, identifier, actor, *, lock=False):
    row = session.get(QuestionSession, identifier, with_for_update=lock)
    if not row or row.actor != actor:
        raise BoardProblem(404, "SESSION_NOT_FOUND", "问答会话不存在")
    settings, scope = authorized_chat(row.chat_id)
    if row.scope != scope:
        raise BoardProblem(404, "SESSION_NOT_FOUND", "问答会话不属于当前项目")
    if row.channel == "feishu_private":
        from app.services.private_chats import require_private_session

        require_private_session(session, settings, row)
    return row


def create_session(
    chat,
    actor,
    *,
    channel="web",
    identifier=None,
    client_request_id=None,
    delivery_chat_id=None,
    alert_id=None,
    evidence_version=None,
    session_factory=SessionLocal,
):
    settings, scope = authorized_chat(chat)
    with session_factory.begin() as session:
        alert = None
        if evidence_version is not None and not alert_id:
            raise BoardProblem(422, "ATTENTION_REQUIRED", "请指定证据版本对应的提醒")
        if alert_id:
            if channel == "feishu_private":
                from app.services.private_chats import require_channel

                sender = actor.removeprefix("feishu:")
                require_channel(
                    session,
                    settings,
                    scope,
                    sender,
                    project=chat,
                    chat=delivery_chat_id,
                )
            alert = read_alert(
                session,
                scope,
                chat,
                alert_id,
                evidence_version,
                allow_inactive=channel == "feishu_private",
                private_recipient=(
                    actor.removeprefix("feishu:")
                    if channel == "feishu_private"
                    else None
                ),
            )
            if channel != "feishu_private" and alert["state"] == "updated":
                raise BoardProblem(
                    409, "ATTENTION_CHANGED", "该提醒的证据已更新，请刷新后再打开"
                )
            evidence_version = alert["origin_revision"]
            identifier = identifier or uuid5(
                NAMESPACE_URL,
                digest(
                    [
                        scope,
                        chat,
                        channel,
                        actor,
                        delivery_chat_id,
                        alert_id,
                        evidence_version,
                    ]
                ),
            )
        if client_request_id and channel == "web" and not alert_id:
            identifier = uuid5(
                NAMESPACE_URL, digest([scope, chat, channel, actor, "new", str(client_request_id)])
            )
        identifier = identifier or uuid4()
        session.execute(
            insert(QuestionSession)
            .values(
                id=identifier,
                scope=scope,
                chat_id=chat,
                actor=actor,
                channel=channel,
                delivery_chat_id=delivery_chat_id,
                alert_id=alert_id,
                alert_evidence_version=evidence_version,
                revision=0,
            )
            .on_conflict_do_nothing()
        )
        row = require_session(session, identifier, actor)
        if (
            row.channel != channel
            or row.chat_id != chat
            or row.delivery_chat_id != delivery_chat_id
            or row.alert_id != alert_id
            or row.alert_evidence_version != evidence_version
        ):
            raise BoardProblem(
                409, "SESSION_TARGET_CONFLICT", "会话渠道或接收目标不匹配"
            )
        return {
            "id": str(row.id),
            "chat_id": row.chat_id,
            "revision": row.revision,
            "alert_context": alert,
        }


def question_context(
    session, row, *, question="", source_message_id=None, history=(), cited=()
):
    settings, _ = authorized_chat(row.chat_id)
    incoming = None
    if source_message_id:
        incoming = session.get(FeishuMessage, (settings.app_id, source_message_id))
    if row.channel == "feishu_private":
        from app.services.private_chats import require_private_session

        binding = require_private_session(session, settings, row)
    # A direct quote deliberately narrows the question. A later, unthreaded DM may
    # naturally switch subjects, while retaining the same recipient's previous turns.
    unthreaded_dm = (
        row.channel == "feishu_private"
        and incoming
        and incoming.chat_id == row.delivery_chat_id
        and not incoming.root_id
        and not incoming.parent_id
    )
    if row.alert_id and not unthreaded_dm:
        return focused_context(session, row)
    state = session.get(ConversationState, (row.scope, row.chat_id))
    if not state:
        raise BoardProblem(409, "CONTEXT_PENDING", "等待群消息首次整理")
    context = capture_conversation(session, state, settings)
    business = context["business_context"]
    prior_keys = set(cited)
    for previous in history[-2:]:
        prior_keys.update((previous.get("answer") or {}).get("source_ids", []))
    truncated = context["coverage"].get("task_candidates_truncated", False)
    if truncated:
        from app.services.task_candidates import select_task_candidates

        tasks, _ = select_task_candidates(
            session,
            row.scope,
            row.chat_id,
            texts=[question, *(turn["question"] for turn in history[-2:])],
            linked_ids=[
                k.removeprefix("table:") for k in prior_keys if k.startswith("table:")
            ],
        )
        context["tasks"] = [
            {"record_id": t.record_id, "fields": t.fields, "version": t.version}
            for t in tasks
        ]
    sources = {
        "message:" + m["message_id"]: m for m in context["messages"] if not m["deleted"]
    }
    if context.get("window"):
        from app.services.question_evidence import verified_business_memory

        business = verified_business_memory(session, state, settings.app_id, business)
        ids = {
            k.removeprefix("message:") for k in prior_keys if k.startswith("message:")
        }
        if incoming and incoming.chat_id == row.chat_id:
            ids.update(
                k
                for k in (incoming.message_id, incoming.parent_id, incoming.root_id)
                if k
            )
        messages = load_messages(session, settings.app_id, row.chat_id, ids)
        sources.update(
            {"message:" + key: m for key, m in messages.items() if not m["deleted"]}
        )
        context["coverage"]["message_pages"] = True
    sources.update({"table:" + t["record_id"]: t for t in context["tasks"]})
    sources.update({"task:" + t["id"]: t for t in business["tasks"]})
    sources.update({"duty:" + r["id"]: r for r in business["responsibilities"]})
    sources.update(
        {"assistant:" + n["message_id"]: n for n in business["assistant_dialogue"]}
    )
    result = {
        "scope": row.scope,
        "chat_id": row.chat_id,
        "source_hash": context["source_hash"],
        "business_hash": business["snapshot_hash"],
        "business_context": business,
        "sources": sources,
        "coverage": context["coverage"],
    }
    if context.get("window") or truncated:
        result["source_hash"] = digest(sources)
    if row.channel == "web":
        from app.services.question_overview import include_workbench_overview

        include_workbench_overview(session, row, result)
    if row.channel == "feishu_private":
        sender = row.actor.removeprefix("feishu:")
        candidates = []
        deliveries = recent_deliveries(
            session,
            row.scope,
            row.chat_id,
            sender,
            app_id=settings.app_id,
            private_chat=row.delivery_chat_id,
            at_ms=incoming.create_time_ms if incoming else None,
        )
        selected = None
        if incoming and (unthreaded_dm or not row.alert_id):
            from app.services.private_chats import private_question_route

            route = private_question_route(session, row.scope, binding, incoming)
            if route.target[0] == row.id and route.focus:
                selected, version = route.focus.alert_id, route.focus.version
                deliveries = [
                    {"attention_id": selected, "attention_version": version},
                    *(d for d in deliveries if d["attention_id"] != selected),
                ]
            else:
                selected = None
        for item in deliveries:
            try:
                candidate = read_alert(
                    session,
                    row.scope,
                    row.chat_id,
                    item["attention_id"],
                    item["attention_version"],
                    allow_inactive=True,
                    private_recipient=sender,
                )
            except BoardProblem as exc:
                if exc.status not in (404, 409):
                    raise
                continue
            candidates.append(candidate)
            if (
                selected == candidate["alert_id"]
                and candidate["state"] != "unavailable"
            ):
                result["previously_selected_reminder"] = {
                    "alert_id": selected,
                    "title": candidate["title"],
                    "origin_revision": candidate["origin_revision"],
                    "source_message_id": route.focus.source_id,
                    "source_observation": route.focus.observation,
                }
        return include_alerts(
            result,
            candidates=[item for item in candidates if item["state"] != "unavailable"],
        )
    return result


def context_for_turn(session, row, turn, run):
    answer = (run.result or {}).get("project_answer") or {}
    history = deepcopy(run.input_data.get("history", []))
    if row.channel == "feishu_private" and turn.source_message_id:
        from app.services.private_chats import private_history_as_of

        settings, _ = authorized_chat(row.chat_id)
        incoming = session.get(FeishuMessage, (settings.app_id, turn.source_message_id))
        history = (
            private_history_as_of(session, settings, row, history, incoming)
            if incoming
            else []
        )
    context = question_context(
        session,
        row,
        question=turn.question,
        source_message_id=turn.source_message_id,
        history=history,
        cited=answer.get("source_ids", []),
    )
    context.update(
        history=history,
        pending_follow_up=(
            (history[-1].get("answer") or {}).get("follow_up") if history else None
        ),
    )
    for key in ("actor", "session_id", "history_truncated", "reminder_request"):
        if key in run.input_data:
            context[key] = run.input_data[key]
    return context


def context_matches(run, current):
    from app.services.question_overview import overview_current

    frozen = run.input_data
    prior = frozen.get("previously_selected_reminder") or {}
    intent = (run.result or {}).get("question_interpretation") or {}
    if (
        prior.get("source_message_id")
        and intent.get("kind") == "reminder_question"
        and intent.get("reminder_id") == prior["alert_id"]
        and not intent.get("subject_quote")
        and current.get("previously_selected_reminder") != prior
    ):
        return False
    if not overview_current(frozen, current, (run.result or {}).get("project_answer")):
        return False
    if (
        frozen["source_hash"] == current["source_hash"]
        and frozen["business_hash"] == current["business_hash"]
    ):
        return True
    coverage = frozen.get("coverage") or {}
    if not (coverage.get("message_pages") or coverage.get("task_candidates_truncated")):
        return False
    answer = (run.result or {}).get("project_answer") or {}
    cited = answer.get("source_ids", [])
    # The model's bounded answer is attributed only to the sources it actually cited.
    # A new page or dialogue revision does not change those sources.
    if not cited:
        if not answer.get("follow_up"):
            return False

        def subjects(context):
            return {
                key: value
                for key, value in context["sources"].items()
                if key.startswith(("task:", "table:", "duty:", "attention:"))
            }

        return subjects(frozen) == subjects(current)
    return all(
        key in current["sources"]
        and frozen["sources"].get(key) == current["sources"][key]
        for key in cited
    )


def turn_view(session, turn, *, conversation=None):
    run = session.get(Run, turn.run_id)
    view = {
        "request_id": str(turn.request_id),
        "sequence": turn.sequence,
        "question": turn.question,
        "run_id": str(run.id),
        "status": run.status,
        "error": run.error,
        "retry": retry_view(run),
        "answer": present_answer(
            (run.result or {}).get("project_answer"), run.input_data.get("sources", {})
        ),
        "source_hash": (run.input_data or {}).get("source_hash"),
        "source_message_id": turn.source_message_id,
    }
    reminder = (run.result or {}).get("task_reminder")
    if reminder and conversation is not None:
        from app.services.task_nudges import lookup_task_nudge

        live = lookup_task_nudge(
            session, scope=conversation.scope, chat_id=conversation.chat_id,
            actor=conversation.actor, request_id=turn.request_id, session_id=conversation.id,
        ) if reminder.get("operation_key") else None
        receipt = live or reminder
        view["task_reminder"] = {
            key: receipt[key] for key in ("status", "message", "task_title") if key in receipt
        }
    return view


def reminder_authority(session, row, request_id, source):
    if row.channel == "web":
        return {"request_id": str(request_id), "source_observation": None}
    if row.channel == "feishu":
        channel = session.get(BusinessDialogue, (row.scope, row.chat_id))
    elif row.channel == "feishu_private":
        from app.models.private_chat import PrivateChannel

        channel = session.get(PrivateChannel, (row.scope, row.actor.removeprefix("feishu:")))
    else:
        return None
    if not channel or not source or source.create_time_ms / 1000 < channel.nudge_enabled_at.timestamp():
        return None
    return {"request_id": str(request_id), "source_observation": source.last_observation_id}


def enqueue_question(
    identifier,
    actor,
    request_id,
    question,
    expected_revision,
    *,
    source_message_id=None,
    source_observation=None,
    session_factory=SessionLocal,
):
    with session_factory.begin() as session:
        row = require_session(session, identifier, actor, lock=True)
        old = session.get(QuestionTurn, (row.id, request_id))
        if old:
            if old.question != question or old.source_message_id != source_message_id:
                raise BoardProblem(
                    409, "IDEMPOTENCY_CONFLICT", "同一请求编号不能提交不同的问题"
                )
            return turn_view(session, old, conversation=row)
        if expected_revision != row.revision:
            raise BoardProblem(409, "SESSION_CHANGED", "对话已有新一轮，请刷新后继续")
        turns = session.scalars(
            select(QuestionTurn)
            .where(QuestionTurn.session_id == row.id)
            .order_by(QuestionTurn.sequence.desc())
            .limit(13)
        ).all()
        history = [turn_view(session, t) for t in reversed(turns[:12])]
        if any(
            t["status"] in ("pending", "running") or t["retry"]["after"]
            for t in history
        ):
            raise BoardProblem(409, "TURN_PENDING", "上一轮还在回答，请等待后再追问")
        if row.channel == "feishu":
            for previous in history:
                delivery = session.get(
                    SyncOperation, "question-answer:" + previous["run_id"]
                )
                previous["delivery_state"] = delivery.state if delivery else "not_sent"
                if not delivery or delivery.state != "succeeded":
                    previous["answer"] = None
        source = None
        if row.channel in ("feishu", "feishu_private"):
            settings, _ = authorized_chat(row.chat_id)
            source = session.get(FeishuMessage, (settings.app_id, source_message_id))
            if (
                not source
                or source.deleted
                or source.chat_id != (row.delivery_chat_id or row.chat_id)
                or source.sender_type != "user"
                or row.actor != "feishu:" + source.sender_id
                or source.text != question
                or (
                    source_observation is not None
                    and source.last_observation_id != source_observation
                )
            ):
                raise BoardProblem(
                    409, "QUESTION_SOURCE_CHANGED", "飞书提问来源或身份不匹配"
                )
            if row.channel == "feishu_private":
                from app.services.private_chats import private_history_as_of

                history = private_history_as_of(session, settings, row, history, source)
        context = question_context(
            session,
            row,
            question=question,
            source_message_id=source_message_id,
            history=history,
        )
        if row.alert_id:
            current_ids = set(context["sources"])
            for previous in history:
                answer = previous.get("answer") or {}
                if any(
                    key.startswith("attention:") and key not in current_ids
                    for key in answer.get("source_ids", [])
                ):
                    previous["answer"] = None
        if context.get("coverage", {}).get("message_pages") or context.get(
            "coverage", {}
        ).get("task_candidates_truncated"):
            for previous in history:
                evidence = (previous.get("answer") or {}).get("source_ids", [])
                if evidence:
                    previous_run = session.get(Run, UUID(previous["run_id"]))
                    frozen_sources = previous_run.input_data["sources"]
                    if any(
                        key not in context["sources"]
                        or frozen_sources.get(key) != context["sources"][key]
                        for key in evidence
                    ):
                        previous["answer"] = None
        context.update(
            {
                "history": history,
                "history_truncated": len(turns) > 12,
                "pending_follow_up": (
                    (history[-1].get("answer") or {}).get("follow_up")
                    if history
                    else None
                ),
                "actor": row.actor,
                "session_id": str(row.id),
            }
        )
        if grant := reminder_authority(session, row, request_id, source):
            context["reminder_request"] = grant
        row.revision += 1
        run = Run(
            id=uuid4(),
            kind="project_question",
            title="项目上下文问答",
            goal=question,
            input_data=context,
        )
        session.add(run)
        turn = QuestionTurn(
            session_id=row.id,
            request_id=request_id,
            sequence=row.revision,
            question=question,
            run_id=run.id,
            source_message_id=source_message_id,
        )
        session.add(turn)
        session.flush()
        return turn_view(session, turn)


def get_session(identifier, actor, *, session_factory=SessionLocal):
    with session_factory() as session:
        row = require_session(session, identifier, actor)
        turns = session.scalars(
            select(QuestionTurn)
            .where(QuestionTurn.session_id == row.id)
            .order_by(QuestionTurn.sequence.desc())
            .limit(50)
        ).all()
        result = {
            "id": str(row.id),
            "chat_id": row.chat_id,
            "revision": row.revision,
            "turns": [turn_view(session, t, conversation=row) for t in reversed(turns)],
            "alert_context": session_alert(session, row),
        }
        try:
            current = question_context(session, row)
            for turn, view in zip(reversed(turns), result["turns"]):
                run = session.get(Run, turn.run_id)
                view["context_current"] = context_matches(run, current)
                if not view["context_current"] and (
                    run.input_data.get("previously_selected_reminder")
                    or run.input_data.get("coverage", {}).get("message_pages")
                    or run.input_data.get("coverage", {}).get(
                        "task_candidates_truncated"
                    )
                ):
                    view["context_current"] = context_matches(
                        run, context_for_turn(session, row, turn, run)
                    )
        except BoardProblem as exc:
            result["context_error"] = exc.code
        return result


def retry_question(identifier, actor, request_id, *, session_factory=SessionLocal):
    with session_factory.begin() as session:
        row = require_session(session, identifier, actor, lock=True)
        turn = session.get(QuestionTurn, (identifier, request_id))
        if not turn or turn.sequence != row.revision:
            raise BoardProblem(409, "TURN_CHANGED", "只能重试当前最后一轮失败的回答")
        previous = session.get(Run, turn.run_id)
        if previous.status in ("pending", "running") or previous.retry_after:
            return turn_view(session, turn)
        if previous.status not in ("failed", "needs_attention"):
            raise BoardProblem(409, "NOT_RETRYABLE", "这轮已经完成")
        context = context_for_turn(session, row, turn, previous)
        context["previous_run_id"] = str(previous.id)
        from app.services.run_retries import replacement_run

        replacement = replacement_run(session, previous, context, automatic=False)
        turn.run_id = replacement.id
        session.flush()
        return turn_view(session, turn)


def list_sessions(actor, chat, *, session_factory=SessionLocal):
    _, scope = authorized_chat(chat)
    first_title = (
        select(func.coalesce(Run.input_data["alert_context"]["title"].as_string(), QuestionTurn.question))
        .select_from(QuestionTurn)
        .outerjoin(Run, Run.id == QuestionTurn.run_id)
        .where(QuestionTurn.session_id == QuestionSession.id)
        .order_by(QuestionTurn.sequence)
        .limit(1)
        .scalar_subquery()
    )
    latest_turn = (
        select(QuestionTurn.created_at)
        .where(QuestionTurn.session_id == QuestionSession.id)
        .order_by(QuestionTurn.sequence.desc())
        .limit(1)
        .scalar_subquery()
    )
    updated = func.coalesce(latest_turn, QuestionSession.created_at).label("updated_at")
    query = (
        select(QuestionSession.id, QuestionSession.revision, QuestionSession.created_at,
               func.left(first_title, 160).label("title"), updated)
        .where(QuestionSession.scope == scope, QuestionSession.chat_id == chat,
               QuestionSession.actor == actor, QuestionSession.channel == "web")
        .order_by((QuestionSession.revision > 0).desc(), updated.desc(), QuestionSession.id.desc())
        .limit(30)
    )
    with session_factory() as session:
        return [
            {
                "id": str(r.id),
                "revision": r.revision,
                "created_at": r.created_at.isoformat(),
                "title": r.title,
                "updated_at": r.updated_at.isoformat(),
            }
            for r in session.execute(query)
        ]


def coordinate_questions(*, session_factory=SessionLocal):
    """只消费启用后的真实询问；历史提问进入记忆，不在升级时补发过时回答。"""
    settings, scope = config_scope()
    with session_factory() as session:
        states = session.scalars(
            select(BusinessDialogue).where(
                BusinessDialogue.scope == scope,
                BusinessDialogue.chat_id.in_(settings.allowed_chat_ids),
            )
        ).all()
        candidates = []
        for state in states:
            conversation = session.get(ConversationState, (scope, state.chat_id))
            if not conversation:
                continue
            if not state.run_id or state.run_id != conversation.published_run_id:
                continue
            published = session.get(Run, state.run_id)
            if not published or published.status != "succeeded":
                continue
            latest_versions = {
                m["message_id"]: m["observation"]
                for m in published.input_data["messages"]
            }
            inquiries = state.data.get("inquiries", [])
            asked = set(
                session.scalars(
                    select(QuestionTurn.source_message_id)
                    .join(
                        QuestionSession, QuestionSession.id == QuestionTurn.session_id
                    )
                    .where(
                        QuestionSession.scope == scope,
                        QuestionSession.chat_id == state.chat_id,
                        QuestionSession.channel == "feishu",
                        QuestionTurn.source_message_id.in_(
                            [q["evidence"]["message_id"] for q in inquiries]
                        ),
                    )
                )
            )
            for inquiry in inquiries:
                if (
                    not inquiry["addressed_to_assistant"]
                    or inquiry["evidence"]["message_id"] in asked
                ):
                    continue
                msg = session.get(
                    FeishuMessage, (settings.app_id, inquiry["evidence"]["message_id"])
                )
                if (
                    msg
                    and msg.chat_id == state.chat_id
                    and not msg.deleted
                    and msg.sender_type == "user"
                    and inquiry["evidence"]["quote"] in (msg.text or "")
                    and msg.create_time_ms >= int(state.enabled_at.timestamp() * 1000)
                ):
                    ack = session.get(
                        ConversationObservation, (scope, state.chat_id, msg.message_id)
                    )
                    observed = latest_versions.get(msg.message_id) or (
                        ack.observation if ack else None
                    )
                    if msg.last_observation_id != observed:
                        continue
                    candidates.append(
                        (
                            msg.chat_id,
                            msg.sender_id,
                            msg.message_id,
                            msg.text,
                            msg.create_time_ms,
                            feishu_session_id(session, scope, msg),
                            observed,
                        )
                    )
    for chat, sender, message_id, text, _, identifier, observation in sorted(
        candidates, key=lambda m: (m[4], m[2])
    ):
        actor = "feishu:" + sender
        item = create_session(
            chat,
            actor,
            channel="feishu",
            identifier=identifier,
            session_factory=session_factory,
        )
        try:
            enqueue_question(
                identifier,
                actor,
                uuid5(NAMESPACE_URL, message_id),
                text,
                item["revision"],
                source_message_id=message_id,
                source_observation=observation,
                session_factory=session_factory,
            )
        except BoardProblem as exc:
            if exc.code not in (
                "TURN_PENDING",
                "SESSION_CHANGED",
                "QUESTION_SOURCE_CHANGED",
                "MESSAGES_STALE",
                "TASKS_STALE",
            ):
                raise
    queue_question_answers(session_factory=session_factory)


def feishu_session_id(session, scope, message):
    """回复跟随已有问答；同一用户在其他独立话题里不借用这段问答。"""
    actor = "feishu:" + message.sender_id
    references = [m for m in (message.parent_id, message.root_id) if m]
    for reference in references:
        reply = session.scalar(
            select(SyncOperation).where(
                SyncOperation.scope == scope,
                SyncOperation.chat_id == message.chat_id,
                SyncOperation.message_id == reference,
                SyncOperation.kind == "notify_chat",
                SyncOperation.state == "succeeded",
                SyncOperation.payload["private_user_id"].as_string().is_(None),
            )
        )
        conditions = [QuestionTurn.source_message_id == reference]
        if reply and reply.payload.get("question_run_id"):
            conditions.append(
                QuestionTurn.run_id == UUID(reply.payload["question_run_id"])
            )
        row = session.scalar(
            select(QuestionSession)
            .join(QuestionTurn, QuestionSession.id == QuestionTurn.session_id)
            .where(
                QuestionSession.scope == scope,
                QuestionSession.chat_id == message.chat_id,
                QuestionSession.actor == actor,
                QuestionSession.channel == "feishu",
                or_(*conditions),
            )
            .limit(1)
        )
        if row:
            return row.id
    suffix = message.root_id or message.parent_id or "group"
    return uuid5(
        NAMESPACE_URL, scope + "/" + message.chat_id + "/" + actor + "/" + suffix
    )


def validate_answer_delivery(session, op, settings):
    turn = session.scalar(
        select(QuestionTurn).where(
            QuestionTurn.run_id == UUID(op["payload"]["question_run_id"])
        )
    )
    row = session.get(QuestionSession, turn.session_id) if turn else None
    if (
        not row
        or row.channel not in ("feishu", "feishu_private")
        or row.scope != op["scope"]
        or row.chat_id != op["chat_id"]
    ):
        raise BoardProblem(409, "QUESTION_SOURCE_CHANGED", "问答来源不匹配")
    if row.channel == "feishu_private":
        from app.services.private_chats import require_private_session

        require_private_session(session, settings, row)
        if op["payload"].get("private_user_id") != row.actor.removeprefix("feishu:"):
            raise BoardProblem(403, "PRIVATE_PROJECT_DENIED", "回答收件人不匹配")
    msg = session.get(FeishuMessage, (settings.app_id, turn.source_message_id))
    if (
        not msg
        or msg.deleted
        or msg.text != turn.question
        or row.actor != "feishu:" + msg.sender_id
        or msg.chat_id != (row.delivery_chat_id or row.chat_id)
    ):
        raise BoardProblem(409, "QUESTION_SOURCE_CHANGED", "提问已撤回或修改")
    run = session.get(Run, turn.run_id)
    if run.status != "succeeded" or not context_matches(
        run, context_for_turn(session, row, turn, run)
    ):
        raise BoardProblem(
            409, "ANSWER_CONTEXT_CHANGED", "回答期间项目来源发生变化，旧回答不发送"
        )


def queue_question_answers(*, session_factory=SessionLocal):
    from app.services.task_bridge import add_operation

    settings, scope = config_scope()
    with session_factory.begin() as session:
        # 固定锁顺序；多 Worker 只能为一个 turn 建立一个稳定外发键。
        rows = session.execute(
            select(QuestionTurn, QuestionSession, Run)
            .join(QuestionSession, QuestionTurn.session_id == QuestionSession.id)
            .join(Run, QuestionTurn.run_id == Run.id)
            .outerjoin(
                SyncOperation,
                SyncOperation.key == func.concat("question-answer:", Run.id),
            )
            .where(
                QuestionSession.scope == scope,
                QuestionSession.channel.in_(["feishu", "feishu_private"]),
                Run.status == "succeeded",
                or_(SyncOperation.key.is_(None), SyncOperation.state == "superseded"),
            )
            .order_by(QuestionTurn.created_at)
        ).all()
        for turn, row, run in rows:
            if row.chat_id not in settings.allowed_chat_ids:
                continue
            key = "question-answer:" + str(run.id)
            payload = {
                "question_run_id": str(run.id),
                "reply_message_id": turn.source_message_id,
                "text": reply_text(
                    present_answer(
                        run.result["project_answer"], run.input_data["sources"]
                    )
                ),
            }
            if row.channel == "feishu_private":
                payload["private_user_id"] = row.actor.removeprefix("feishu:")
            try:
                validate_answer_delivery(
                    session,
                    {"scope": scope, "chat_id": row.chat_id, "payload": payload},
                    settings,
                )
            except BoardProblem as exc:
                if exc.code == "ANSWER_CONTEXT_CHANGED":
                    refresh_answer(session, turn, row, run)
                continue
            add_operation(
                session,
                key=key,
                scope=scope,
                chat=row.chat_id,
                kind="notify_chat",
                payload=payload,
            )


def refresh_answer(session, turn, row, run):
    """保留旧执行证据，有限次按最新快照重新回答；不原地改写已完成 Run。"""
    locked = session.get(
        QuestionSession, row.id, with_for_update=True, populate_existing=True
    )
    session.refresh(turn)
    if turn.run_id != run.id or locked.revision != turn.sequence:
        return
    attempts = run.input_data.get("context_refreshes", 0)
    if attempts >= 3:
        return
    context = context_for_turn(session, locked, turn, run)
    context["context_refreshes"] = attempts + 1
    context["previous_run_id"] = str(run.id)
    replacement = Run(
        id=uuid4(),
        kind="project_question",
        title="项目来源更新后重新回答",
        goal=turn.question,
        input_data=context,
    )
    session.add(replacement)
    turn.run_id = replacement.id
