"""每条原始消息版本独立确认，避免按时间游标漏掉晚到提交、旧消息编辑和撤回。"""

from datetime import timedelta
from sqlalchemy import select, or_, tuple_
from sqlalchemy.dialects.postgresql import insert
from app.models.conversation import ConversationObservation
from app.models.feishu import FeishuMessage
from app.models.sync_operation import SyncOperation
from app.services.project_board import BoardProblem


def record_observations(session, scope, chat, observations):
    if not observations:
        return
    statement = insert(ConversationObservation).values(
        [
            {
                "scope": scope,
                "chat_id": chat,
                "message_id": identifier,
                "observation": version,
            }
            for identifier, version in sorted(observations.items())
        ]
    )
    session.execute(
        statement.on_conflict_do_update(
            index_elements=[
                ConversationObservation.scope,
                ConversationObservation.chat_id,
                ConversationObservation.message_id,
            ],
            set_={"observation": statement.excluded.observation},
        )
    )


def published_observations(context):
    if context.get("window"):
        return context["window"]["observations"]
    return {m["message_id"]: m["observation"] for m in context["messages"]}


def adopt_published_history(session, state, app_id, context):
    known = list(published_observations(context).items())
    if not known:
        return
    rows = session.scalars(
        source_query(state.scope, state.chat_id, app_id).where(
            tuple_(FeishuMessage.message_id, FeishuMessage.last_observation_id).in_(
                known
            )
        )
    )
    record_observations(
        session,
        state.scope,
        state.chat_id,
        {r.message_id: r.last_observation_id for r in rows},
    )


def source_query(scope, chat, app_id):
    msg, op = FeishuMessage, SyncOperation
    echo = (
        select(op.key)
        .where(
            op.scope == scope,
            op.chat_id == chat,
            op.kind == "notify_chat",
            or_(
                op.message_id == msg.message_id,
                (msg.sender_type == "app")
                & op.state.in_(["sending", "verifying", "succeeded", "needs_confirmation"])
                & (op.payload["text"].as_string() == msg.text),
            ),
        )
        .exists()
    )
    return select(msg).where(
        msg.chat_id == chat, msg.app_id == app_id, msg.message_type == "text", ~echo
    )


def select_window(
    session,
    state,
    app_id,
    previous,
    topics,
    feedback,
    *,
    pinned=None,
    full_limit=40,
    page_size=24,
):
    query = source_query(state.scope, state.chat_id, app_id)
    msg, ack = FeishuMessage, ConversationObservation
    threshold = int((state.created_at - timedelta(days=7)).timestamp() * 1000)
    history = previous or {}
    previous_messages = {
        m["message_id"]: m["observation"] for m in history.get("messages", [])
    }

    def read_ids(ids):
        if not ids:
            return {}
        return {
            m.message_id: m
            for m in session.scalars(query.where(msg.message_id.in_(sorted(ids))))
        }

    def restore(page):
        rows = read_ids(page["context_ids"])
        # 删除以 tombstone 重读；物理缺失不视为正常移出窗口。
        missing = set(page["context_ids"]) - rows.keys()
        if missing:
            physical = set(
                session.scalars(
                    select(msg.message_id).where(
                        msg.app_id == app_id,
                        msg.chat_id == state.chat_id,
                        msg.message_id.in_(missing),
                    )
                )
            )
            if physical != missing:
                raise BoardProblem(
                    409, "EVIDENCE_MISSING", "整理页中的原消息不再可读，等待核查"
                )
        return rows

    if pinned:
        page = pinned["window"]
        rows = restore(page)
        observed = {
            k: rows[k].last_observation_id
            for k in page["changed_message_ids"]
            if k in rows
        }
        return rows, {**page, "observations": observed}, True

    if not history.get("window"):
        recent = list(
            session.scalars(
                query.where(msg.create_time_ms >= threshold)
                .order_by(msg.create_time_ms, msg.message_id)
                .limit(full_limit + 1)
            )
        )
        if len(recent) <= full_limit:
            by_id = {m.message_id: m for m in recent}
            extra = set(previous_messages) | {
                ref for m in recent for ref in (m.parent_id, m.root_id) if ref
            }
            by_id.update(read_ids(extra))
            if len(by_id) <= full_limit:
                return by_id, None, False
    acknowledged = (
        (ack.scope == state.scope)
        & (ack.chat_id == state.chat_id)
        & (ack.message_id == msg.message_id)
    )
    pending = query.outerjoin(ack, acknowledged).where(
        or_(msg.create_time_ms >= threshold, ack.message_id.is_not(None)),
        ack.observation.is_distinct_from(msg.last_observation_id),
    )
    if not history.get("window") and previous_messages:
        # 已有发布结果安装于小群时也能无副作用升级；变化过的旧消息仍需重读。
        pending = pending.where(
            tuple_(msg.message_id, msg.last_observation_id).not_in(
                list(previous_messages.items())
            )
        )
    if feedback:
        # 一个复核单独占一页，主题契约最多100条贡献；其余复核在本页确认后继续安排。
        topic_id = sorted(feedback)[0]
        topic = next((t for t in topics if str(t.id) == topic_id), None)
        ids = (
            [c["message_id"] for c in topic.payload.get("contributions", [])]
            if topic
            else []
        )
        rows = read_ids(ids)
        changed = sorted(rows)
        if not rows and history.get("window"):
            rows = restore(history["window"])
        return (
            rows,
            {
                "version": 1,
                "pending": True,
                "has_more": len(feedback) > 1
                or session.scalar(pending.limit(1)) is not None,
                "changed_message_ids": changed,
                "context_ids": sorted(rows),
                "observations": {k: rows[k].last_observation_id for k in changed},
                "feedback_topic_ids": [topic_id],
            },
            True,
        )
    dirty = list(
        session.scalars(
            pending.order_by(msg.create_time_ms, msg.message_id).limit(page_size + 1)
        )
    )
    more = len(dirty) > page_size
    dirty = dirty[:page_size]
    if not dirty and history.get("window"):
        page = history["window"]
        return restore(page), {**page, "pending": False, "has_more": False}, True
    if not dirty:
        # 老协议的全部消息已经发布且与源一致，先继续使用原来事实的哈希。
        return read_ids(previous_messages), None, False
    rows = {m.message_id: m for m in dirty}
    primary_ids = set(rows)
    replies = {r for m in dirty for r in (m.parent_id, m.root_id) if r}
    rows.update(read_ids(replies))
    related = [
        t
        for t in topics
        if str(t.id) in feedback
        or any(
            c["message_id"] in primary_ids | replies
            for c in t.payload.get("contributions", [])
        )
    ]
    # 关联话题可能有很长历史：先选原始锚点，再补同话题的其余原文，最后才补相邻闲聊。
    anchors = []
    citations = []
    for topic in sorted(related, key=lambda t: str(t.id)):
        anchor = topic.payload.get("anchor") or {}
        if anchor.get("message_id"):
            anchors.append(anchor["message_id"])
        citations.extend(
            c["message_id"] for c in topic.payload.get("contributions", [])
        )
    extra = list(dict.fromkeys(r for r in [*anchors, *citations] if r not in rows))
    rows.update(read_ids(extra[: max(0, 96 - len(rows))]))
    confirmed = ack.observation == msg.last_observation_id
    if not history.get("window") and previous_messages:
        confirmed = or_(
            confirmed,
            tuple_(msg.message_id, msg.last_observation_id).in_(
                list(previous_messages.items())
            ),
        )
    neighbors = session.scalars(
        query.outerjoin(ack, acknowledged)
        .where(
            confirmed,
            msg.create_time_ms <= dirty[0].create_time_ms,
            msg.message_id.not_in(sorted(rows)),
        )
        .order_by(msg.create_time_ms.desc(), msg.message_id)
        .limit(4)
    )
    rows.update({m.message_id: m for m in neighbors})
    return (
        rows,
        {
            "version": 1,
            "pending": True,
            "has_more": more,
            "changed_message_ids": sorted(primary_ids),
            "context_ids": sorted(rows),
            "observations": {m.message_id: m.last_observation_id for m in dirty},
        },
        True,
    )
