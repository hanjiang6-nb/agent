"""会话整理的调度、过期结果隔离与自然语言复核。停用逐消息强行选任务的接口。"""

from uuid import UUID, uuid4
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from app.db.session import SessionLocal
from app.models.conversation import AssociationFeedback, ConversationState
from app.models.topic import ConversationTopic, OralTask, TopicVersion
from app.models.sync_operation import SyncOperation
from app.models.task_workflow import TaskWorkflow
from app.models.run import Run
from app.repositories.topics import publish_topics, current_topics
from app.services.conversation_context import capture_conversation, latest_feedback
from app.services.conversation_window import (
    adopt_published_history,
    published_observations,
    record_observations,
)
from app.services.project_board import BoardProblem
from app.repositories.analysis_reviews import digest


def ensure_state(session, scope, chat):
    from app.models.dialogue import BusinessDialogue

    session.execute(
        insert(BusinessDialogue)
        .values(scope=scope, chat_id=chat, revision=0, source_hash="", data={})
        .on_conflict_do_nothing()
    )
    session.execute(
        insert(ConversationState)
        .values(scope=scope, chat_id=chat)
        .on_conflict_do_nothing()
    )
    return session.scalar(
        select(ConversationState)
        .where(ConversationState.scope == scope, ConversationState.chat_id == chat)
        .with_for_update()
    )


def advance_association(session, state, settings, *, full_limit=40, page_size=24):
    limits = {"full_limit": full_limit, "page_size": page_size}
    run = session.get(Run, state.active_run_id) if state.active_run_id else None
    try:
        context = capture_conversation(
            session,
            state,
            settings,
            pinned=run.input_data if run and run.input_data.get("window") else None,
            **limits,
        )
    except BoardProblem as exc:
        state.error_code = exc.code
        return
    state.error_code = None
    if state.active_run_id:
        if run.status in ("pending", "running"):
            return
        if (
            run.status == "succeeded"
            and run.input_data["source_hash"] == context["source_hash"]
        ):
            if run.input_data.get("window") and state.published_run_id:
                previous = session.get(Run, state.published_run_id)
                if not previous.input_data.get("window"):
                    adopt_published_history(
                        session, state, settings.app_id, previous.input_data
                    )
            publish_topics(session, run)
            from app.services.business_context import publish_dialogue

            publish_dialogue(session, run)
            record_observations(
                session,
                state.scope,
                state.chat_id,
                published_observations(run.input_data),
            )
            state.published_run_id = run.id
        state.active_run_id = None
        # 页确认与业务发布同一事务。下一页以刚提交的逐消息版本为起点选取。
        if run.input_data.get("window"):
            session.flush()
            context = capture_conversation(session, state, settings, **limits)
    if state.attempted_hash == context["source_hash"]:
        if (
            not state.published_run_id
            or session.get(Run, state.published_run_id).input_data["source_hash"]
            != context["source_hash"]
        ):
            state.error_code = "ASSOCIATION_FAILED"
            latest = session.scalar(
                select(Run)
                .where(
                    Run.kind == "conversation_link",
                    Run.input_data["scope"].as_string() == state.scope,
                    Run.input_data["chat_id"].as_string() == state.chat_id,
                    Run.input_data["source_hash"].as_string() == context["source_hash"],
                )
                .order_by(Run.created_at.desc())
                .limit(1)
            )
            if latest and latest.retry_after:
                state.error_code = "AUTO_RETRY_WAIT"
        return
    run = Run(
        id=uuid4(),
        kind="conversation_link",
        title="群会话与口头任务整理",
        goal="先按上下文划分群话题并记录口头发布的任务，再对照外部任务表；保留闲聊与未决指代，提交完整原文依据。",
        input_data=context,
    )
    session.add(run)
    session.flush()
    state.active_run_id, state.attempted_hash = run.id, context["source_hash"]


def coordinate_associations(*, session_factory=SessionLocal):
    from app.repositories.project_analyses import config_scope

    settings, scope = config_scope()
    for chat in sorted(settings.allowed_chat_ids):
        with session_factory.begin() as session:
            advance_association(session, ensure_state(session, scope, chat), settings)


def current_associations(session, scope, chat, settings):
    state = session.get(ConversationState, (scope, chat))
    if not state:
        raise BoardProblem(409, "ASSOCIATION_PENDING", "等待群会话整理")
    context = capture_conversation(session, state, settings)
    run = session.get(Run, state.published_run_id) if state.published_run_id else None
    if (
        not run
        or context.get("window", {}).get("pending")
        or run.input_data["source_hash"] != context["source_hash"]
    ):
        raise BoardProblem(
            409,
            state.error_code or "ASSOCIATION_PENDING",
            "来源已变化，等待新的会话整理",
        )
    return (
        context,
        run,
        [
            {"id": str(t.id), "version": t.version, **t.payload}
            for t in current_topics(session, scope, chat)
        ],
    )


class TopicFeedbackInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    source_hash: str = Field(min_length=64, max_length=64)
    expected_revision: int = Field(ge=0)
    reason: str = Field(min_length=5, max_length=1000)


def reconsider_topic(chat, topic_id, payload, *, session_factory=SessionLocal):
    from app.repositories.project_analyses import config_scope

    settings, scope = config_scope()
    if chat not in settings.allowed_chat_ids:
        raise BoardProblem(403, "SOURCE_DENIED", "群未授权")
    with session_factory.begin() as session:
        ensure_state(session, scope, chat)
        context, run, topics = current_associations(session, scope, chat, settings)
        if payload.source_hash != context["source_hash"]:
            raise BoardProblem(409, "SOURCE_CHANGED", "会话已更新，请刷新")
        if str(topic_id) not in {t["id"] for t in topics}:
            raise BoardProblem(404, "TOPIC_NOT_FOUND", "会话不存在或已归档")
        old = latest_feedback(session, scope, chat).get(str(topic_id))
        revision = old.revision if old else 0
        if revision != payload.expected_revision:
            raise BoardProblem(409, "FEEDBACK_CONFLICT", "已有新复核意见")
        session.add(
            AssociationFeedback(
                scope=scope,
                chat_id=chat,
                message_id=str(topic_id),
                revision=revision + 1,
                source_hash=context["source_hash"],
                run_id=run.id,
                decision={"operation": "reconsider_topic", "topic_id": str(topic_id)},
                reason=payload.reason,
            )
        )
        return {
            "topic_id": str(topic_id),
            "revision": revision + 1,
            "status": "pending_reconsideration",
        }


def retry_association(chat, *, session_factory=SessionLocal):
    from app.repositories.project_analyses import config_scope

    settings, scope = config_scope()
    if chat not in settings.allowed_chat_ids:
        raise BoardProblem(403, "SOURCE_DENIED", "群未授权")
    with session_factory.begin() as session:
        state = ensure_state(session, scope, chat)
        if state.active_run_id:
            return {"run_id": str(state.active_run_id), "reused": True}
        if state.error_code != "ASSOCIATION_FAILED":
            raise BoardProblem(409, "NOT_RETRYABLE", "当前无需重试")
        failed = session.scalar(
            select(Run)
            .where(
                Run.kind == "conversation_link",
                Run.input_data["scope"].as_string() == scope,
                Run.input_data["chat_id"].as_string() == chat,
                Run.input_data["source_hash"].as_string() == state.attempted_hash,
                Run.status.in_(["failed", "needs_attention"]),
            )
            .order_by(Run.created_at.desc())
            .limit(1)
            .with_for_update()
        )
        current = capture_conversation(session, state, settings)
        if failed and failed.input_data["source_hash"] == current["source_hash"]:
            from app.services.run_retries import replacement_run

            replacement = replacement_run(session, failed, current, automatic=False)
            state.active_run_id, state.error_code = replacement.id, None
            return {
                "run_id": str(replacement.id),
                "reused": False,
                "resumed_checkpoint": bool(replacement.checkpoint),
            }
        state.attempted_hash = None
        advance_association(session, state, settings)
        return {"run_id": str(state.active_run_id), "reused": False}


def list_conversations(*, session_factory=SessionLocal):
    from app.repositories.project_analyses import config_scope
    from app.integrations.feishu.bitable import BoardSettings, ProjectBoard
    from app.services.task_lifecycle import review_blocks_sync

    settings, scope = config_scope()
    groups = []
    config = BoardSettings.from_env()
    tasks_url = f"{config.base_url}/base/{config.app_token}?table={config.tasks_table}"
    with session_factory() as session:
        for chat in sorted(settings.allowed_chat_ids):
            state = session.get(ConversationState, (scope, chat))
            try:
                context, run, topics = current_associations(
                    session, scope, chat, settings
                )
            except BoardProblem as exc:
                groups.append(
                    {
                        "chat_id": chat,
                        "status": (
                            "processing"
                            if state and state.active_run_id
                            else "needs_attention"
                        ),
                        "error_code": exc.code,
                        "topics": [],
                    }
                )
                continue
            feedback = latest_feedback(session, scope, chat)
            for topic in topics:
                topic["feedback_revision"] = (
                    feedback[str(topic["id"])].revision
                    if str(topic["id"]) in feedback
                    else 0
                )
                topic["history_count"] = topic["version"]
            oral = session.execute(
                select(OralTask, TaskWorkflow)
                .outerjoin(TaskWorkflow, TaskWorkflow.task_id == OralTask.id)
                .where(OralTask.scope == scope, OralTask.chat_id == chat)
                .order_by(OralTask.created_at)
            ).all()
            operations = session.scalars(
                select(SyncOperation)
                .where(SyncOperation.scope == scope, SyncOperation.chat_id == chat)
                .order_by(SyncOperation.created_at.desc())
                .limit(30)
            ).all()
            groups.append(
                {
                    "chat_id": chat,
                    "status": "current",
                    "run_id": str(run.id),
                    "model": run.result.get("model"),
                    "source_hash": context["source_hash"],
                    "coverage": context["coverage"],
                    "topics": topics,
                    "messages": context["messages"],
                    "tasks": context["tasks"],
                    "oral_tasks": [
                        {
                            "id": str(o.id),
                            "topic_id": str(o.topic_id),
                            "active": o.active,
                            "version": o.version,
                            "fields": o.fields,
                            "remote_record_id": o.remote_record_id,
                            "remote_url": (
                                tasks_url + "&record=" + o.remote_record_id
                                if o.remote_record_id
                                else None
                            ),
                            "sync_state": o.sync_state,
                            "sync_blocked_by_review": review_blocks_sync(o, workflow),
                            "table_fields": o.base_fields,
                            "conflicts": o.conflicts,
                            "conflict_hash": digest(o.conflicts),
                            "chat_source_hash": o.chat_source_hash,
                        }
                        for o, workflow in oral
                    ],
                    "sync_operations": [
                        {
                            "key": o.key,
                            "kind": o.kind,
                            "state": o.state,
                            "record_id": o.record_id,
                            "message_id": o.message_id,
                            "error_code": o.error_code,
                            "created_at": o.created_at,
                        }
                        for o in operations
                    ],
                    "feedback": [
                        {
                            "topic_id": f.message_id,
                            "revision": f.revision,
                            "reason": f.reason,
                        }
                        for f in feedback.values()
                        if f.decision.get("operation") == "reconsider_topic"
                    ],
                }
            )
    return groups
