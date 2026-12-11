"""Resolve a question's subject from an authorized business item or a delivered reminder."""

from datetime import datetime, timedelta, timezone
from sqlalchemy import String, func, or_, select
from app.models.feishu import FeishuMessage
from app.models.sync_operation import SyncOperation
from app.models.task_sync import ProjectTask
from app.repositories.analysis_reviews import digest
from app.services.project_board import BoardProblem


def recorded_assignment(session, scope, chat, item):
    """Match the exact task row and its dispatch ledger. Roles do not identify an assignee."""
    from app.models.topic import OralTask

    if not item.get("task_code"):
        return None
    matches = session.scalars(
        select(ProjectTask)
        .where(
            ProjectTask.scope == scope,
            ProjectTask.deleted.is_(False),
            ProjectTask.fields["来源群ID"].as_string() == chat,
            ProjectTask.fields["任务编号"].as_string() == item["task_code"],
        )
        .limit(2)
    ).all()
    if len(matches) != 1:
        return None
    task = matches[0]
    evidence_records = {e["id"] for e in item["evidence"] if e["source"] == "task"}
    if evidence_records and task.record_id not in evidence_records:
        return None
    oral_ids = select(OralTask.id.cast(String)).where(
        OralTask.scope == scope,
        OralTask.chat_id == chat,
        OralTask.remote_record_id == task.record_id,
    )
    states = session.scalars(
        select(SyncOperation.state).where(
            SyncOperation.scope == scope,
            SyncOperation.chat_id == chat,
            SyncOperation.kind == "notify_chat",
            SyncOperation.key.like("bot-dispatch:%"),
            or_(
                SyncOperation.record_id == task.record_id,
                SyncOperation.payload["publication_task_id"].as_string().in_(oral_ids),
            ),
        )
    ).all()
    owner = task.fields.get("负责人") or None
    if owner is not None and not isinstance(owner, str):
        # Non-text user fields require explicit identity resolution.
        return None
    dispatch = (
        "系统有已核验的派单送达记录，但送达不能证明对方已接单。"
        if "succeeded" in states
        else (
            "系统有派单记录，尚未核验送达或接单。"
            if states
            else "系统里没有这项任务的派单记录，也没有可据此确认接单的回执。"
        )
    )
    return {"record_id": task.record_id, "owner": owner, "dispatch": dispatch}


def read_alert(
    session,
    scope,
    chat,
    alert_id,
    origin_version=None,
    *,
    allow_inactive=False,
    private_recipient=None,
):
    from app.services.project_attention import resolve_attention

    delivery = {
        "channel": "workbench",
        "recipient_receipt": False,
        "fact": "工作台会话记录表明，本次从工作台打开事项。工作台身份未绑定飞书收件人，据此无法确认本人或其他人是否收到飞书私聊。",
    }
    if private_recipient is not None:
        from sqlalchemy import BigInteger

        receipt = session.scalar(
            private_deliveries(scope, chat, private_recipient)
            .where(
                SyncOperation.payload["attention_id"].as_string() == alert_id,
                SyncOperation.payload["attention_version"].as_string().cast(BigInteger)
                == origin_version,
            )
            .limit(1)
        )
        if not receipt:
            raise BoardProblem(
                404, "ATTENTION_NOT_FOUND", "该收件人在此项目没有这条提醒的送达记录"
            )
        delivery = {
            "channel": "feishu_private",
            "recipient_receipt": True,
            "fact": "飞书已核验此版本提醒送达当前收件人的私聊，是否已读未知。",
            "receipt_reference": digest([receipt.key, receipt.message_id]),
        }
    try:
        item = resolve_attention(
            session, scope, chat, alert_id, allow_last_verified=True
        )
    except BoardProblem as exc:
        if not allow_inactive or (
            exc.status != 404 and exc.code != "EVIDENCE_SUPERSEDED"
        ):
            raise
        # Only previously verified session bindings or this recipient's own successful
        # delivery can reach here. Never reuse the old outbound text as current evidence.
        return {
            "alert_id": alert_id,
            "project_chat_id": chat,
            "title": "原提醒",
            "state": "unavailable",
            "evidence_revision": None,
            "origin_revision": origin_version,
            "summary": "该提醒已不在当前待关注列表中，原先的判断需重新核实。",
            "sources": [],
            "delivery": delivery,
        }
    version = item["evidence_version"]
    result = {
        "alert_id": item["attention_id"],
        "project_chat_id": chat,
        "title": item["title"],
        "state": (
            "updated"
            if origin_version is not None and origin_version != version
            else item.get("evidence_status", "current")
        ),
        "evidence_status": item.get("evidence_status", "current"),
        "evidence_revision": version,
        "origin_revision": origin_version if origin_version is not None else version,
        "summary": item["summary"],
        "sources": item["evidence"],
        "questions": item["questions"],
        "task_code": item.get("task_code"),
        "delivery": delivery,
    }
    if private_recipient and (
        assignment := recorded_assignment(session, scope, chat, item)
    ):
        result["task_assignment"] = assignment
    return result


def session_alert(session, row):
    if not row.alert_id:
        return None
    return read_alert(
        session,
        row.scope,
        row.chat_id,
        row.alert_id,
        row.alert_evidence_version,
        allow_inactive=True,
        private_recipient=(
            row.actor.removeprefix("feishu:")
            if row.channel == "feishu_private"
            else None
        ),
    )


def focused_context(session, row):
    alert = session_alert(session, row)
    if alert["delivery"]["channel"] == "workbench":
        alert["delivery"]["session_reference"] = str(row.id)
    sources = {}
    if alert.get("task_code"):
        tasks = session.scalars(
            select(ProjectTask)
            .where(
                ProjectTask.scope == row.scope,
                ProjectTask.deleted.is_(False),
                ProjectTask.fields["来源群ID"].as_string() == row.chat_id,
                ProjectTask.fields["任务编号"].as_string() == alert["task_code"],
            )
            .limit(2)
        ).all()
        # A duplicate business number cannot grant an unrelated record the same provenance.
        if len(tasks) == 1:
            task = tasks[0]
            fields = {k: v for k, v in task.fields.items() if k != "来源群ID"}
            sources["table:" + task.record_id] = {"fields": fields}
    evidence_hash = digest([row.scope, row.chat_id, alert, sources])
    return include_alerts(
        {
            "scope": row.scope,
            "chat_id": row.chat_id,
            "source_hash": evidence_hash,
            "business_hash": evidence_hash,
            "sources": sources,
        },
        alert,
    )


def private_deliveries(scope, project, sender):
    """Private delivery operations store the project group in chat_id, not the DM ID."""
    return select(SyncOperation).where(
        SyncOperation.scope == scope,
        SyncOperation.chat_id == project,
        SyncOperation.kind == "notify_chat",
        SyncOperation.state == "succeeded",
        SyncOperation.key.like("attention:%"),
        SyncOperation.message_id.is_not(None),
        SyncOperation.payload["private_user_id"].as_string() == sender,
        SyncOperation.payload["attention_id"].as_string().is_not(None),
    )


def visible_private_receipts(scope, project, sender, app_id, private_chat, at_ms):
    """Use the recipient's timeline, including the actual Feishu timestamp when collected."""
    source = FeishuMessage
    event_ms = func.coalesce(
        source.create_time_ms,
        func.floor(func.extract("epoch", SyncOperation.updated_at) * 1000),
    )
    query = (
        private_deliveries(scope, project, sender)
        .outerjoin(
            source,
            (source.app_id == app_id) & (source.message_id == SyncOperation.message_id),
        )
        .where(
            or_(
                source.message_id.is_(None),
                (source.chat_id == private_chat)
                & source.deleted.is_(False)
                & (source.sender_type == "app")
                & (source.sender_id == app_id),
            ),
            event_ms <= at_ms,
        )
    )
    return query, event_ms


def recent_deliveries(
    session, scope, project, sender, *, app_id, private_chat, at_ms=None
):
    """At most four distinct subjects, even when one item had many deliveries."""
    alert = SyncOperation.payload["attention_id"].as_string()
    if at_ms is None:
        at_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    visible, event_ms = visible_private_receipts(
        scope, project, sender, app_id, private_chat, at_ms
    )
    latest = (
        visible.where(event_ms >= at_ms - int(timedelta(days=7).total_seconds() * 1000))
        .with_only_columns(
            SyncOperation.payload,
            event_ms.label("event_ms"),
            func.row_number()
            .over(
                partition_by=alert,
                order_by=(event_ms.desc(), SyncOperation.key.desc()),
            )
            .label("rank"),
        )
        .subquery()
    )
    return session.scalars(
        select(latest.c.payload)
        .where(latest.c.rank == 1)
        .order_by(latest.c.event_ms.desc())
        .limit(4)
    ).all()


def include_alerts(context, alert=None, candidates=()):
    if not alert and not candidates:
        return context
    if alert:
        context["alert_context"] = alert
    if candidates:
        context["recent_reminders"] = candidates
        context["private_question_protocol"] = 2
    for item in ([alert] if alert else candidates):
        item["source_ids"] = []
        if assignment := item.get("task_assignment"):
            key = "assignment:" + digest([item["alert_id"], assignment])[:24]
            item["assignment_source_id"] = key
            item["source_ids"].append(key)
            context["sources"][key] = {
                "source": "assignment",
                "label": "任务表负责人及该任务派单记录",
                "text": f"任务：{item['title']}；负责人：{assignment['owner'] or '未填写'}。{assignment['dispatch']}",
            }
        for evidence in item["sources"]:
            source_id = "attention:" + digest([item["alert_id"], evidence])[:24]
            context["sources"][source_id] = {
                "text": evidence["quote"],
                "label": evidence["label"],
                "source": evidence["source"],
                "id": evidence["id"],
            }
            item["source_ids"].append(source_id)
        delivery = item["delivery"]
        channel_source = (
            "channel:"
            + digest([item["alert_id"], item["origin_revision"], delivery])[:24]
        )
        item["delivery_source_id"] = channel_source
        item["source_ids"].append(channel_source)
        context["sources"][channel_source] = {
            "text": delivery["fact"],
            "source": "delivery",
            "label": (
                "已核验的本人飞书私聊回执"
                if delivery["recipient_receipt"]
                else "本次工作台会话记录"
            ),
        }
    context["business_hash"] = digest([context["business_hash"], alert, candidates])
    return context
