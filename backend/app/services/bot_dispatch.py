"""机器人任务投递复用同步账本；群消息发送成功不等于机器人接单。"""

from html import escape
import json
from sqlalchemy import select
from app.models.sync_operation import SyncOperation
from app.models.responsibility import Responsibility
from app.repositories.analysis_reviews import digest
from app.services.project_board import BoardProblem


def queue_bot_dispatch(session, oral, workflow, assignment):
    from app.services.task_bridge import add_operation

    person = assignment["person"]
    goal = workflow.data.get("confirmed_goal") or oral.fields["goal"]
    task_code = (
        (oral.base_fields or {}).get("任务编号")
        or oral.desired_fields.get("任务编号")
        or f"ORAL-{oral.id.hex[:16]}"
    )
    key = (
        "bot-dispatch:"
        + oral.id.hex
        + ":"
        + digest(
            {
                "receiver": person["id"],
                "goal": goal,
                "evidence": assignment.get("evidence"),
            }
        )[:32]
    )

    marker = "[派单:" + digest(key)[:24] + "]"
    text = (
        f'<at user_id="{escape(person["id"], quote=True)}">{escape(person["name"])}</at>\n'
        f'任务安排｜{oral.fields["title"]}\n工作内容：{goal}\n'
        f"任务编号：{task_code}\n"
        f"请回复本消息说明是否接单；任务表登记和消息送达均不代表已完成。\n{marker}"
    )
    add_operation(
        session,
        key=key,
        scope=oral.scope,
        chat=oral.chat_id,
        kind="notify_chat",
        payload={
            "text": text,
            "marker": marker,
            "publication_task_id": str(oral.id),
            "revision": workflow.revision,
            "chat_hash": oral.chat_source_hash,
            "bot_dispatch": {"receiver": person, "state": "awaiting_delivery"},
        },
        record=oral.remote_record_id,
    )


def role_key(row):
    data = row.data
    return (
        "role-dispatch:"
        + row.id
        + ":"
        + digest(
            {
                "person": data.get("person"),
                "action": data["action"],
                "work_type": data["work_type"],
                "evidence": data["evidence"],
            }
        )[:24]
    )


def queue_role_notices(session, scope, settings):
    from app.repositories.conversations import current_associations
    from app.services.bot_receivers import registered_bots
    from app.services.task_bridge import add_operation

    for chat in sorted(settings.allowed_chat_ids):
        try:
            current_associations(session, scope, chat, settings)
        except BoardProblem:
            continue
        rows = session.scalars(
            select(Responsibility).where(
                Responsibility.scope == scope,
                Responsibility.chat_id == chat,
                Responsibility.active.is_(True),
            )
        ).all()
        receivers = {
            b["id"]: b for b in registered_bots(session, settings.app_id, chat)
        }
        for row in rows:
            data = row.data
            person = data.get("person")
            if (
                not person
                or person["kind"] != "bot"
                or data["action"] != "assign"
                or not data["authorized"]
                or data["status"] != "eligible"
            ):
                continue
            if any(
                other.id != row.id
                and other.data["work_type"] == data["work_type"]
                and other.data["source_time"] >= data["source_time"]
                for other in rows
            ):
                continue
            receiver = receivers.get(person["id"])
            if not receiver:
                continue
            key = role_key(row)
            marker = "[职责:" + digest(key)[:24] + "]"
            text = (
                f'<at user_id="{escape(person["id"], quote=True)}">{escape(person["name"])}</at>\n'
                f'项目组职责安排｜{data["work_type"]}\n'
                f'根据群内分工，你负责本项目的“{data["work_type"]}”工作。\n'
                f'原始安排：{data["evidence"]["quote"]}\n'
                "请回复本消息说明是否接收该职责，以及开展工作需要哪些材料。\n"
                f"这是一条职责通知，未将任何具体任务标记为已接单或完成。\n{marker}"
            )
            add_operation(
                session,
                key=key,
                scope=scope,
                chat=chat,
                kind="notify_chat",
                payload={
                    "text": text,
                    "marker": marker,
                    "responsibility_id": row.id,
                    "role_revision": row.revision,
                    "bot_dispatch": {
                        "kind": "responsibility",
                        "receiver": receiver,
                        "state": "awaiting_delivery",
                    },
                },
            )


def validate_role_notice(session, op, settings):
    from app.repositories.conversations import current_associations

    row = session.get(Responsibility, op["payload"]["responsibility_id"])
    if (
        not row
        or row.scope != op["scope"]
        or row.chat_id != op["chat_id"]
        or not row.active
        or row.revision != op["payload"]["role_revision"]
        or role_key(row) != op["key"]
        or not row.data.get("authorized")
        or row.data.get("status") != "eligible"
    ):
        raise BoardProblem(409, "ROLE_CHANGED", "职责来源或版本已变化")
    current_associations(session, row.scope, row.chat_id, settings)
    later = session.scalars(
        select(Responsibility).where(
            Responsibility.scope == row.scope,
            Responsibility.chat_id == row.chat_id,
            Responsibility.active.is_(True),
        )
    ).all()
    if any(
        other.id != row.id
        and other.data["work_type"] == row.data["work_type"]
        and other.data["source_time"] >= row.data["source_time"]
        for other in later
    ):
        raise BoardProblem(409, "ROLE_SUPERSEDED", "职责存在更新或并列分工")


def matches_outgoing(message, payload, app_id):
    sender = message.get("sender", {})
    if (
        message.get("deleted")
        or sender.get("sender_type") != "app"
        or sender.get("id") != app_id
    ):
        return False
    try:
        text = json.loads(message.get("body", {}).get("content", "{}") or "{}").get(
            "text", ""
        )
    except (ValueError, TypeError):
        return False
    if nudge := payload.get("task_nudge"):
        mentions = message.get("mentions") or []
        if len(mentions) != 1:
            return False
        actual = mentions[0]
        prefix, separator, tail = text.partition("\n")
        return (
            separator == "\n"
            and actual.get("id_type") == "open_id"
            and actual.get("id") == nudge["receiver"]["id"]
            and actual.get("key") == prefix.strip()
            and tail == payload["text"].partition("\n")[2]
        )
    dispatch = payload.get("bot_dispatch")
    if not dispatch:
        return text == payload["text"] and (
            not payload.get("reply_message_id")
            or message.get("parent_id") == payload["reply_message_id"]
        )
    # 飞书会把 <at> 转成 @_user_n，不能直接比较原始发送文本。
    return payload["marker"] in text and any(
        m.get("id_type") == "open_id" and m.get("id") == dispatch["receiver"]["id"]
        for m in message.get("mentions", [])
    )


def verify_delivery(client, message_id, chat_id, payload, app_id):
    items = client.get(f"im/v1/messages/{message_id}", {}).get("items", [])
    if (
        len(items) != 1
        or items[0].get("message_id") != message_id
        or items[0].get("chat_id") != chat_id
        or not matches_outgoing(items[0], payload, app_id)
    ):
        raise BoardProblem(
            409,
            "BOT_DELIVERY_UNCONFIRMED",
            "发送接口已返回，但尚未核验消息和 @ 接收身份；不自动重发",
        )


def dispatch_view(session, oral):
    rows = session.scalars(
        select(SyncOperation)
        .where(
            SyncOperation.scope == oral.scope,
            SyncOperation.chat_id == oral.chat_id,
            SyncOperation.key.like("bot-dispatch:" + oral.id.hex + ":%"),
        )
        .order_by(SyncOperation.created_at)
    )
    return [
        {
            "receiver": r.payload["bot_dispatch"]["receiver"]["name"],
            "status": "sent_awaiting_receipt" if r.state == "succeeded" else r.state,
            "label": (
                "群消息与 @ 已核验，等待对方接单回执"
                if r.state == "succeeded"
                else "待投递或核验"
            ),
            "message_id": r.message_id,
            "error_code": r.error_code,
            "recipient_accepted": False,
        }
        for r in rows
    ]
