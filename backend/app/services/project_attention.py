"""把待跟进调查与群协作信号交给明确订阅该项目的接收人。"""

from uuid import UUID
from datetime import timedelta
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from app.db.session import SessionLocal
from app.models.analysis_review import AnalysisReview
from app.models.attention import AttentionSubscription
from app.models.investigation import Investigation, InvestigationEvidence
from app.models.private_chat import PrivateChannel
from app.models.project_analysis import ProjectAnalysis
from app.models.run import Run
from app.models.sync_operation import SyncOperation
from app.models.task_sync import ProjectTask
from app.repositories.analysis_reviews import digest
from app.repositories.investigations import assert_current_evidence
from app.repositories.project_analyses import config_scope
from app.services.private_chats import require_channel
from app.services.deadline_triggers import PHASE_LABELS, POLICY_DESCRIPTION, current_deadlines, deadline_coverage
from app.services.project_board import BoardProblem


def verify_previous_snapshot(session, case, frozen, task, chat):
    """读取上一版供追问。权限、任务版本、实际引文和人工纠正仍须逐项成立。"""
    from app.models.conversation import ConversationState
    from app.repositories.topics import current_topics
    from app.services.conversation_context import capture_conversation, latest_feedback
    from app.services.message_evidence import load_messages

    settings, scope = config_scope()
    state = session.get(ConversationState, (scope, chat))
    if scope != case.scope or chat not in settings.allowed_chat_ids or not state:
        return False
    current = capture_conversation(session, state, settings)
    task_snapshot = frozen.context.get("task", {})
    if (
        not current.get("window", {}).get("pending")
        or task.deleted
        or frozen.fingerprint != case.evidence_hash
        or task.scope != scope
        or task_snapshot
        != {"record_id": task.record_id, "version": task.version, "fields": task.fields}
        or task.fields.get("来源群ID") != chat
    ):
        return False
    original = {m["message_id"]: m for m in frozen.context.get("messages", [])}
    actual = load_messages(session, settings.app_id, chat, original)
    if actual.keys() != original.keys() or any(
        m["deleted"]
        or any(
            m[field] != original[key].get(field)
            for field in ("observation", "chat_id", "sender_id", "text")
        )
        for key, m in actual.items()
    ):
        return False
    source_run_id = frozen.context.get("association_run_id")
    try:
        source = session.get(Run, UUID(source_run_id)) if source_run_id else None
    except (ValueError, TypeError, AttributeError):
        return False
    published = (
        session.get(Run, state.published_run_id) if state.published_run_id else None
    )
    for run in (source, published):
        if (
            not run
            or run.status != "succeeded"
            or run.kind != "conversation_link"
            or run.input_data.get("scope") != scope
            or run.input_data.get("chat_id") != chat
        ):
            return False
    # 已发布群快照的权限必须仍然生效。纯表格依据的旧版调查可能没有记录派单策略。
    for field in ("publisher_policy", "receiver_policy"):
        if published.input_data.get(field) != current[field]:
            return False
        if (original or field in source.input_data) and source.input_data.get(
            field
        ) != current[field]:
            return False
    # 分页只在提交时推进已处理的复核版本。这里必须直接查最新人工复核，
    # 避免有人已纠正本话题、但本页恰好在处理另一项复核时仍回答旧结论。
    feedback = latest_feedback(session, scope, chat)
    associations = {a["topic_id"] for a in frozen.context.get("associations", [])}
    for identifier in associations:
        updated = feedback.get(identifier)
        if (updated.revision if updated else None) != source.input_data.get(
            "feedback_versions", {}
        ).get(identifier):
            return False
    # 新页可能已发布一条新增/撤销的关联；上一版引文原样存在也不代表它还属于这个任务。
    relations = {}
    for topic in current_topics(session, scope, chat):
        links = [
            link["record_id"]
            for link in topic.payload["binding"]["links"]
            if link["record_id"] == task.record_id
        ]
        if links:
            ids = sorted({ref["message_id"] for ref in topic.payload["contributions"]})
            relations[str(topic.id)] = digest(
                {"topic_id": str(topic.id), "targets": sorted(links), "citations": ids}
            )
    expected = {
        r
        for m in frozen.context.get("source_index", {}).values()
        if m.get("included")
        for r in m["relations"]
    }
    return set(relations) == associations and set(relations.values()) == expected


def investigation_item(session, case, chat, *, allow_last_verified=False):
    catching_up = bool(
        case
        and case.status == "source_unavailable"
        and case.error_code == "ASSOCIATION_PENDING"
    )
    if (
        not case
        or (
            case.status not in {"needs_review", "waiting_evidence"}
            and not (allow_last_verified and catching_up)
        )
        or case.active_run_id
        or (case.error_code and not (allow_last_verified and catching_up))
        or not case.published_run_id
        or case.published_version != case.evidence_version
    ):
        return None
    task = session.get(ProjectTask, (case.scope, case.task_record_id))
    run = session.get(Run, case.published_run_id)
    analysis = session.get(ProjectAnalysis, case.published_run_id)
    frozen = session.get(InvestigationEvidence, (case.id, case.published_version))
    if (
        not task
        or task.deleted
        or task.fields.get("来源群ID") != chat
        or not run
        or run.status != "succeeded"
        or not analysis
        or not frozen
        or analysis.investigation_id != case.id
        or analysis.evidence_version != case.published_version
        or frozen.context["task"]["fields"].get("来源群ID") != chat
        or run.input_data["task"]["fields"].get("来源群ID") != chat
        or session.get(AnalysisReview, run.id)
    ):
        return None
    evidence_status = "current"
    try:
        assert_current_evidence(session, run)
    except BoardProblem as exc:
        if (
            not allow_last_verified
            or exc.code != "ASSOCIATION_PENDING"
            or not verify_previous_snapshot(session, case, frozen, task, chat)
        ):
            raise
        evidence_status = "catching_up"
    report = (run.result or {}).get("report") or {}
    follow = report.get("follow_up") or {}
    disposition = follow.get("disposition")
    if disposition not in {"needs_review", "waiting_evidence"} or (
        not catching_up and disposition != case.status
    ):
        return None
    findings = report.get("findings") or []
    questions = follow.get("questions") or []
    risk = disposition == "needs_review"
    if risk:
        findings = [
            f
            for f in findings
            if f["category"] in {"schedule_risk", "collaboration_risk"}
            and f["severity"] in {"high", "medium"}
        ]
    if (risk and not findings) or (not risk and not questions):
        return None
    evidence = []
    for finding in findings:
        for ref in finding["evidence"]:
            entry = {
                "source": ref["source"],
                "id": ref["id"],
                "label": ref.get("field") or "项目群消息",
                "quote": ref["quote"],
            }
            if entry not in evidence and entry["label"] != "来源群ID":
                evidence.append(entry)
    if not evidence:
        if risk:
            return None
        # 待补证可以没有相关聊天；明确引用现有任务，不能制造聊天证据。
        evidence.append(
            {
                "source": "task",
                "id": task.record_id,
                "label": "任务名称",
                "quote": task.fields.get("任务名称", ""),
            }
        )
    return {
        "attention_id": f"investigation:{case.id}",
        "evidence_status": evidence_status,
        "investigation_id": str(case.id),
        "project_chat_id": chat,
        "task_code": task.fields.get("任务编号"),
        "title": task.fields.get("任务名称") or "项目任务",
        "kind": "risk_review" if risk else "evidence_needed",
        "priority": (
            ("high" if any(f["severity"] == "high" for f in findings) else "medium")
            if risk
            else "normal"
        ),
        "summary": findings[0]["description"] if risk else follow["reason"],
        "evidence": evidence,
        "questions": questions,
        "evidence_version": case.published_version,
        "updated_at": frozen.created_at.isoformat(),
    }


def attention_order(item):
    return (
        {"high": 0, "medium": 1, "normal": 2}.get(item["priority"], 3),
        item["title"],
        item["attention_id"],
    )


def current_items(session, scope, chat):
    from app.services.coordination_signals import current_coordination_items

    cases = session.scalars(
        select(Investigation)
        .join(
            ProjectTask,
            (ProjectTask.scope == Investigation.scope)
            & (ProjectTask.record_id == Investigation.task_record_id),
        )
        .where(
            Investigation.scope == scope,
            ProjectTask.deleted.is_(False),
            ProjectTask.fields["来源群ID"].as_string() == chat,
            Investigation.status.in_(["needs_review", "waiting_evidence"]),
        )
    )
    items = []
    for case in cases:
        try:
            item = investigation_item(session, case, chat)
        except BoardProblem:
            continue
        if item:
            items.append(item)
    items.extend(current_coordination_items(session, scope, chat))
    items.extend(current_deadlines(session, scope, chat))
    return items


def resolve_attention(
    session, scope, chat_id, attention_id, *, allow_last_verified=False
):
    settings, active_scope = config_scope()
    if scope != active_scope or chat_id not in settings.allowed_chat_ids:
        raise BoardProblem(403, "SOURCE_DENIED", "项目群未授权")
    item = None
    if attention_id.startswith("investigation:"):
        try:
            case_id = UUID(attention_id.removeprefix("investigation:"))
        except ValueError:
            case_id = None
        case = session.get(Investigation, case_id) if case_id else None
        if case and case.scope == scope:
            item = investigation_item(
                session, case, chat_id, allow_last_verified=allow_last_verified
            )
    elif attention_id.startswith("deadline:"):
        due = current_deadlines(session, scope, chat_id, record_id=attention_id.removeprefix("deadline:"))
        item = due[0] if due else None
    elif attention_id.startswith("coordination:"):
        from app.services.coordination_signals import current_coordination_items

        item = next(
            (
                i
                for i in current_coordination_items(session, scope, chat_id)
                if i["attention_id"] == attention_id
            ),
            None,
        )
    if not item:
        raise BoardProblem(
            404, "ATTENTION_NOT_CURRENT", "此事项已更新、已处理或不在当前项目中"
        )
    return item


def subscription_availability(session, settings, scope, channel):
    if channel.state != "active":
        return channel.state if channel.state in {"pending", "revoked"} else "unavailable"
    if not channel.chat_id:
        return "pending"
    try:
        require_channel(session, settings, scope, channel.user_id, project=channel.project_chat_id)
    except BoardProblem as exc:
        return "verification_pending" if exc.code == "PRIVATE_ACCESS_STALE" else "unavailable"
    return "available"


def delivery_display_state(op, subscription):
    if op.state in {"ready", "preparing"}:
        if not subscription or not subscription["enabled"]:
            return "held_unsubscribed"
        if not subscription["can_enable"]:
            return "held_eligibility"
    if op.state == "superseded":
        if op.error_code == "ATTENTION_UNSUBSCRIBED":
            return "cancelled_unsubscribed"
        if op.error_code in {"ATTENTION_SUPERSEDED", "ATTENTION_NOT_CURRENT", "EVIDENCE_SUPERSEDED"}:
            return "evidence_changed"
        return "cancelled"
    if op.state == "succeeded" and not op.message_id:
        return "needs_confirmation"
    return op.state


def subscription_view(*, session_factory=SessionLocal):
    settings, scope = config_scope()
    with session_factory() as session:
        rows = session.scalars(
            select(PrivateChannel).where(
                PrivateChannel.scope == scope,
                PrivateChannel.app_id == settings.app_id,
                PrivateChannel.project_chat_id.in_(settings.allowed_chat_ids),
            )
        )
        subscriptions = []
        recipients = {}
        for row in rows:
            sub = session.get(
                AttentionSubscription, (scope, row.project_chat_id, row.user_id)
            )
            availability = subscription_availability(session, settings, scope, row)
            recipient = {
                "project_chat_id": row.project_chat_id,
                "user_open_id": row.user_id,
                "name": row.name,
                "channel_state": row.state,
                "enabled": bool(sub and sub.enabled),
                "availability": availability,
                "can_enable": availability == "available",
            }
            recipients[(row.project_chat_id, row.user_id)] = recipient
            subscriptions.append(recipient)
        items = [
            item
            for chat in sorted(settings.allowed_chat_ids)
            for item in current_items(session, scope, chat)
        ]
        by_id = {
            (i["project_chat_id"], i["attention_id"], i["evidence_version"]): i
            for i in items
        }
        for item in items:
            item["delivery"] = []
        if items:
            operations = session.scalars(
                select(SyncOperation).where(
                    SyncOperation.scope == scope,
                    SyncOperation.chat_id.in_(settings.allowed_chat_ids),
                    SyncOperation.key.like("attention:%"),
                    SyncOperation.payload["attention_id"]
                    .as_string()
                    .in_([i["attention_id"] for i in items]),
                )
            )
            for op in operations:
                item = by_id.get(
                    (
                        op.chat_id,
                        op.payload.get("attention_id"),
                        op.payload.get("attention_version"),
                    )
                )
                if item:
                    recipient = recipients.get((op.chat_id, op.payload["private_user_id"]))
                    item["delivery"].append(
                        {
                            "name": recipient["name"] if recipient else "历史接收人",
                            "state": op.state,
                            "display_state": delivery_display_state(op, recipient),
                            "updated_at": op.updated_at.isoformat(),
                        }
                    )
        items.sort(key=attention_order)
        return {"items": items, "subscriptions": subscriptions,
                "deadline_coverage": deadline_coverage(session, scope, settings.allowed_chat_ids),
                "trigger_rules": [
            {"name": "时间节点", "description": POLICY_DESCRIPTION},
            {"name": "风险与补证", "description": "任务或关联证据更新后，调查发现需要审核的风险或缺少关键信息时提醒。"},
            {"name": "协作受阻", "description": "群内分歧有明确工作影响、需要协调时提醒，并附讨论依据。"},
        ]}


def notifications_enabled(*, session_factory=SessionLocal):
    settings, scope = config_scope()
    with session_factory() as session:
        return (
            session.scalar(
                select(AttentionSubscription.user_id)
                .join(
                    PrivateChannel,
                    (PrivateChannel.scope == AttentionSubscription.scope)
                    & (PrivateChannel.user_id == AttentionSubscription.user_id)
                    & (
                        PrivateChannel.project_chat_id
                        == AttentionSubscription.project_chat_id
                    ),
                )
                .where(
                    AttentionSubscription.scope == scope,
                    AttentionSubscription.project_chat_id.in_(
                        settings.allowed_chat_ids
                    ),
                    AttentionSubscription.enabled.is_(True),
                    PrivateChannel.state == "active",
                    PrivateChannel.app_id == settings.app_id,
                    PrivateChannel.chat_id.is_not(None),
                    PrivateChannel.verified_at >= func.now() - timedelta(seconds=90),
                )
                .limit(1)
            )
            is not None
        )


def set_subscription(chat, user, enabled, *, session_factory=SessionLocal):
    settings, scope = config_scope()
    if chat not in settings.allowed_chat_ids:
        raise BoardProblem(403, "SOURCE_DENIED", "项目群未授权")
    with session_factory.begin() as session:
        if enabled:
            channel = require_channel(session, settings, scope, user, project=chat)
            if not channel.chat_id:
                raise BoardProblem(
                    409, "PRIVATE_CHAT_REQUIRED", "请先核验该成员的项目私聊"
                )
        sub = session.get(AttentionSubscription, (scope, chat, user))
        if enabled or sub:
            session.execute(
                insert(AttentionSubscription)
                .values(
                    scope=scope, project_chat_id=chat, user_id=user, enabled=enabled
                )
                .on_conflict_do_update(
                    index_elements=[
                        AttentionSubscription.scope,
                        AttentionSubscription.project_chat_id,
                        AttentionSubscription.user_id,
                    ],
                    set_={"enabled": enabled, "updated_at": func.now()},
                    where=AttentionSubscription.enabled != enabled,
                )
            )
        return {"project_chat_id": chat, "user_open_id": user, "enabled": enabled}


def notice_key(scope, chat, user, item):
    # 同一业务证据版只提醒一次；模型改写措辞、退订再订阅不产生第二次通知。
    return "attention:" + digest(
        [scope, chat, user, item["attention_id"], item["evidence_version"]]
    )


def plan_attention(*, session_factory=SessionLocal):
    from app.services.task_bridge import add_operation

    settings, scope = config_scope()
    with session_factory.begin() as session:
        users_by_chat = {}
        for sub in session.scalars(
            select(AttentionSubscription).where(
                AttentionSubscription.scope == scope,
                AttentionSubscription.enabled.is_(True),
                AttentionSubscription.project_chat_id.in_(settings.allowed_chat_ids),
            )
        ):
            try:
                channel = require_channel(
                    session, settings, scope, sub.user_id, project=sub.project_chat_id
                )
            except BoardProblem:
                continue
            if channel.chat_id:
                users_by_chat.setdefault(sub.project_chat_id, []).append(sub.user_id)
        for chat in sorted(users_by_chat):
            for item in sorted(
                current_items(session, scope, chat), key=lambda i: i["attention_id"]
            ):
                for user in sorted(users_by_chat[chat]):
                    key = notice_key(scope, chat, user, item)
                    existing = session.get(SyncOperation, key)
                    if existing and existing.state != "superseded":
                        continue
                    label = {
                        "evidence_needed": "待补证",
                        "risk_review": "风险待核对",
                        "coordination_blocker": "协作阻塞待核对",
                        **PHASE_LABELS,
                    }[item["kind"]]
                    refs = "\n".join(
                        f"· {r['label']}：{r['quote'][:180] or '（字段为空）'}"
                        for r in item["evidence"][:3]
                    )
                    questions = "\n".join(item["questions"][:2])
                    text = f"项目关注｜{label}\n{item['title']}\n{item['summary']}\n依据\n{refs}"
                    if questions:
                        text += "\n待澄清\n" + questions
                    text += f"\n可回复本消息追问。\n[事项:{key[-20:]}]"
                    add_operation(
                        session,
                        key=key,
                        scope=scope,
                        chat=chat,
                        kind="notify_chat",
                        payload={
                            "text": text,
                            "private_user_id": user,
                            "attention_id": item["attention_id"],
                            "attention_version": item["evidence_version"],
                            "attention_fingerprint": key.removeprefix("attention:"),
                            **({"deadline_title": item["title"]} if item["kind"] in PHASE_LABELS else {}),
                        },
                    )


def validate_attention_delivery(session, op, settings):
    payload, chat, scope = op["payload"], op["chat_id"], op["scope"]
    user = payload.get("private_user_id")
    if not user:
        raise BoardProblem(
            403, "ATTENTION_RECIPIENT_DENIED", "项目关注事项仅发至明确订阅的私聊"
        )
    channel = require_channel(session, settings, scope, user, project=chat)
    sub = session.get(AttentionSubscription, (scope, chat, user), with_for_update=True)
    if not channel.chat_id or not sub or not sub.enabled:
        raise BoardProblem(403, "ATTENTION_UNSUBSCRIBED", "此接收人未订阅该项目")
    current = resolve_attention(session, scope, chat, payload["attention_id"])
    if (
        current["evidence_version"] != payload.get("attention_version")
        or notice_key(scope, chat, user, current) != op["key"]
        or (current["kind"] in PHASE_LABELS and current["title"] != payload.get("deadline_title"))
    ):
        raise BoardProblem(
            409, "ATTENTION_SUPERSEDED", "事项证据版本已变化，旧提醒作废"
        )
