"""同群候选检索只决定可见范围，语义归属由 Agent 决定。模型调用不持有数据库锁。"""

from datetime import datetime, timezone

from sqlalchemy import select

from app.models.conversation import AssociationFeedback
from app.models.feishu import FeishuMessage, FeishuSyncCursor
from app.models.run import Run
from app.models.topic import ConversationTopic
from app.models.task_sync import TaskSyncState
from app.repositories.analysis_reviews import digest
from app.services.project_board import BoardProblem
from app.services.business_context import build_business_context
from app.services.message_evidence import message_payload
from app.services.task_candidates import select_task_candidates


def latest_feedback(session, scope, chat):
    rows = session.scalars(
        select(AssociationFeedback)
        .where(AssociationFeedback.scope == scope, AssociationFeedback.chat_id == chat)
        .order_by(AssociationFeedback.id)
    ).all()
    return {r.message_id: r for r in rows}


def capture_conversation(
    session, state, settings, *, pinned=None, full_limit=40, page_size=24
):
    from app.repositories.project_analyses import fresh_state
    from app.agent.delegation import publisher_ids
    from app.services.bot_receivers import receiver_policy

    if state.chat_id not in settings.allowed_chat_ids:
        raise BoardProblem(403, "SOURCE_DENIED", "群不在授权范围")
    cursor = session.get(FeishuSyncCursor, (settings.app_id, state.chat_id))
    if (
        not cursor
        or (datetime.now(timezone.utc) - cursor.last_success_at).total_seconds() > 120
    ):
        raise BoardProblem(409, "MESSAGES_STALE", "等待群消息同步恢复")
    if not fresh_state(session.get(TaskSyncState, state.scope)):
        raise BoardProblem(409, "TASKS_STALE", "等待任务同步恢复")
    previous = (
        session.get(Run, state.published_run_id) if state.published_run_id else None
    )
    history = previous.input_data if previous else {}
    feedback = {
        key: value
        for key, value in latest_feedback(session, state.scope, state.chat_id).items()
        if value.decision.get("operation") == "reconsider_topic"
    }
    topics = session.scalars(
        select(ConversationTopic).where(
            ConversationTopic.scope == state.scope,
            ConversationTopic.chat_id == state.chat_id,
            ConversationTopic.active.is_(True),
        )
    ).all()
    from app.services.conversation_window import select_window

    by_id, window, clipped = select_window(
        session,
        state,
        settings.app_id,
        history,
        topics,
        {
            key
            for key, entry in feedback.items()
            if history.get("feedback_versions", {}).get(key) != entry.revision
        },
        pinned=pinned,
        full_limit=full_limit,
        page_size=page_size,
    )
    messages = sorted(
        (message_payload(row) for row in by_id.values()),
        key=lambda m: (m["create_time_ms"], m["message_id"]),
    )
    links = {
        link["record_id"]
        for topic in topics
        if any(c["message_id"] in by_id for c in topic.payload.get("contributions", []))
        for link in topic.payload.get("binding", {}).get("links", [])
    }
    tasks, partial_catalog = select_task_candidates(
        session,
        state.scope,
        state.chat_id,
        texts=[m["text"] for m in messages if not m["deleted"]]
        + [f.reason for f in feedback.values()],
        linked_ids=links,
    )
    facts = {
        "business_context_version": 2,
        "policy_version": 2,
        "task_facts_version": 3,
        "employee_graph_version": 4,
        "publisher_policy": sorted(publisher_ids()),
        "receiver_policy": receiver_policy(session, settings.app_id, state.chat_id),
        "scope": state.scope,
        "chat_id": state.chat_id,
        "feedback_versions": (
            {
                **history.get("feedback_versions", {}),
                **{
                    key: feedback[key].revision
                    for key in window.get("feedback_topic_ids", [])
                    if key in feedback
                },
            }
            if window
            else {key: value.revision for key, value in feedback.items()}
        ),
        "messages": messages,
        "tasks": [
            {"record_id": t.record_id, "version": t.version, "fields": t.fields}
            for t in tasks
        ],
    }
    if partial_catalog:
        facts["task_candidates_truncated"] = True
    # 历史结论和人工意见不属于原始事实；不让本轮发布触发下一轮无限循环。
    business = build_business_context(session, state.scope, state.chat_id)
    duty_sources = {}
    if window:
        # 进度/积压标志由队列决定，不能让新到的页外消息改变执行中的哈希。
        topics = [
            t
            for t in topics
            if any(c["message_id"] in by_id for c in t.payload.get("contributions", []))
        ]
        ids = {
            d["evidence"]["message_id"]
            for d in business["responsibilities"]
            if (d.get("evidence") or {}).get("message_id")
        }
        window = {**window, "duty_ids": window.get("duty_ids", sorted(ids))}
        ids.update(window["duty_ids"])
        if ids:
            duty_sources = {
                m.message_id: message_payload(m)
                for m in session.scalars(
                    select(FeishuMessage).where(
                        FeishuMessage.app_id == settings.app_id,
                        FeishuMessage.chat_id == state.chat_id,
                        FeishuMessage.message_type == "text",
                        FeishuMessage.message_id.in_(ids),
                    )
                )
            }
        source_hash = digest(
            {
                **facts,
                "window_observations": window["observations"],
                "duty_versions": {
                    key: (duty_sources.get(key) or {}).get("observation")
                    for key in window["duty_ids"]
                },
            }
        )
    else:
        source_hash = digest(facts)
    return {
        **facts,
        "source_hash": source_hash,
        **({"window": window, "duty_sources": duty_sources} if window else {}),
        # 新一轮来源变化时启用。已有整理和运行中的检查点保留原协议。
        "coordination_signal_version": 1,
        "business_context": business,
        "previous_topics": [
            {"id": str(t.id), "version": t.version, "payload": t.payload}
            for t in topics
        ],
        "human_feedback": [
            {
                "message_id": f.message_id,
                "revision": f.revision,
                "decision": f.decision,
                "reason": f.reason,
                "source_hash": f.source_hash,
            }
            for f in feedback.values()
            if not window or f.message_id in {str(t.id) for t in topics}
        ],
        "coverage": {
            "initial_limit": 40,
            "retained_limit": 100,
            "candidates_truncated": clipped,
            "task_candidates_truncated": partial_catalog,
            "limitations": [
                "仅当前授权群文字消息，每条最多2000字符。",
                (
                    "本页有界读取；历史原文保留在数据库。"
                    if window
                    else "当前已采集的项目消息与直接回复来源。"
                ),
                "持续职责按原文单独整理；只有唯一群成员身份才能形成可执行分派。",
            ],
        },
    }
