"""从真实 @ 元数据登记接收方；身份确认、消息送达与执行回执分别处理。"""

from copy import deepcopy
from datetime import datetime, timezone
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from app.db.session import SessionLocal
from app.models.bot_receiver import BotReceiver, BotReceiverVersion
from app.models.feishu import FeishuMessage
from app.integrations.feishu.settings import FeishuSettings
from app.integrations.feishu.client import FeishuClient
from app.services.project_board import BoardProblem


def receiver_policy(session, app_id, chat_id):
    return [
        {"open_id": r.open_id, "revision": r.revision, "enabled": r.enabled}
        for r in session.scalars(
            select(BotReceiver)
            .where(BotReceiver.app_id == app_id, BotReceiver.chat_id == chat_id)
            .order_by(BotReceiver.open_id)
        )
    ]


def observed_mentions(session, app_id, chat_id):
    rows = session.scalars(
        select(FeishuMessage)
        .where(
            FeishuMessage.app_id == app_id,
            FeishuMessage.chat_id == chat_id,
            FeishuMessage.deleted.is_(False),
            FeishuMessage.sender_type == "user",
            FeishuMessage.mentions != [],
        )
        .order_by(FeishuMessage.create_time_ms.desc())
        .limit(100)
    )
    found = {}
    for row in rows:
        for mention in row.mentions:
            if mention["id_type"] == "open_id" and mention["id"] not in found:
                found[mention["id"]] = {
                    **mention,
                    "message_id": row.message_id,
                    "sender_id": row.sender_id,
                    "source_text": row.text,
                    "source": "feishu_message_mention",
                }
    return list(found.values())


def registered_bots(session, app_id, chat_id):
    result = []
    for row in session.scalars(
        select(BotReceiver).where(
            BotReceiver.app_id == app_id,
            BotReceiver.chat_id == chat_id,
            BotReceiver.enabled.is_(True),
        )
    ):
        source = session.get(FeishuMessage, (app_id, row.data["message_id"]))
        if not source or source.deleted or source.chat_id != chat_id:
            continue
        if not any(
            m["id"] == row.open_id and m["name"] == row.data["name"]
            for m in source.mentions
        ):
            continue
        result.append(
            {
                "id": row.open_id,
                "name": row.data["name"],
                "kind": "bot",
                "source": "operator_verified_mention",
                "evidence_message_id": source.message_id,
                "receiver_revision": row.revision,
                "transport": "group_mention",
            }
        )
    return result


class ReceiverInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    expected_revision: int = Field(ge=0)
    enabled: bool
    evidence_message_id: str = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=5, max_length=500)


def verify_mention(client, chat_id, message_id, open_id):
    data = client.get(f"im/v1/messages/{message_id}", {})
    items = data.get("items", [])
    if len(items) != 1:
        raise BoardProblem(409, "IDENTITY_SOURCE_MISSING", "找不到身份来源消息")
    message = items[0]
    if (
        message.get("chat_id") != chat_id
        or message.get("deleted")
        or message.get("sender", {}).get("sender_type") != "user"
    ):
        raise BoardProblem(
            409, "IDENTITY_SOURCE_INVALID", "身份来源必须是当前群未撤回的真人消息"
        )
    matches = [
        m
        for m in message.get("mentions", [])
        if m.get("id_type") == "open_id" and m.get("id") == open_id
    ]
    if len(matches) != 1 or not matches[0].get("name"):
        raise BoardProblem(
            409, "MENTION_NOT_FOUND", "消息没有唯一对应的真实 @ 身份，手打名字无效"
        )
    return message, matches[0]


def register_receiver(chat_id, open_id, payload, *, session_factory=SessionLocal):
    settings = FeishuSettings.from_env()
    if chat_id not in settings.allowed_chat_ids:
        raise BoardProblem(403, "SOURCE_DENIED", "群未授权")
    if not payload.enabled:
        return _commit_registration(
            settings, chat_id, open_id, payload, None, session_factory
        )
    client = FeishuClient(settings)
    try:
        message, mention = verify_mention(
            client, chat_id, payload.evidence_message_id, open_id
        )
        own = client.bot_info()
        if own["id"] == open_id:
            raise BoardProblem(
                409, "SELF_DISPATCH", "不能通过群消息把任务派回当前机器人自身"
            )
        # 成员接口不返回机器人；登记仍是操作员对其机器人性质与用途的明确确认。
        page = None
        while True:
            params = {"member_id_type": "open_id", "page_size": 100}
            if page:
                params["page_token"] = page
            members = client.get(f"im/v1/chats/{chat_id}/members", params)
            if any(m.get("member_id") == open_id for m in members.get("items", [])):
                raise BoardProblem(
                    409, "HUMAN_IS_NOT_BOT", "该身份是真人，不能登记为机器人"
                )
            if not members.get("has_more"):
                break
            next_page = members.get("page_token")
            if not next_page or next_page == page:
                raise BoardProblem(409, "ROSTER_INCOMPLETE", "人员列表分页不完整")
            page = next_page
        from app.integrations.feishu.events import ingest_message

        ingest_message(
            message,
            settings,
            requested_chat_id=chat_id,
            session_factory=session_factory,
        )
    finally:
        client.close()
    return _commit_registration(
        settings,
        chat_id,
        open_id,
        payload,
        {
            "name": mention["name"],
            "message_id": message["message_id"],
            "transport": "group_mention",
        },
        session_factory,
    )


def _commit_registration(settings, chat_id, open_id, payload, data, session_factory):
    with session_factory.begin() as session:
        session.execute(
            insert(BotReceiver)
            .values(
                app_id=settings.app_id,
                chat_id=chat_id,
                open_id=open_id,
                revision=0,
                enabled=False,
                data={},
            )
            .on_conflict_do_nothing()
        )
        row = session.get(
            BotReceiver, (settings.app_id, chat_id, open_id), with_for_update=True
        )
        if row.revision != payload.expected_revision:
            raise BoardProblem(409, "RECEIVER_CONFLICT", "接收方登记已变化，请刷新")
        row.revision += 1
        row.enabled = payload.enabled
        row.updated_at = datetime.now(timezone.utc)
        if data is None and row.revision == 1:
            raise BoardProblem(404, "RECEIVER_NOT_FOUND", "接收方尚未登记")
        row.data = {
            **deepcopy(data if data is not None else row.data),
            "actor": "local_operator",
            "reason": payload.reason,
        }
        session.add(
            BotReceiverVersion(
                app_id=row.app_id,
                chat_id=chat_id,
                open_id=open_id,
                revision=row.revision,
                data={**deepcopy(row.data), "enabled": row.enabled},
            )
        )
        result = {
            "id": open_id,
            "chat_id": chat_id,
            "revision": row.revision,
            "enabled": row.enabled,
            **row.data,
        }

    from app.services.feishu_directory import invalidate_directory

    invalidate_directory()
    return result


def list_receivers(*, session_factory=SessionLocal):
    settings = FeishuSettings.from_env()
    with session_factory() as session:
        return [
            {
                "chat_id": chat,
                "candidates": observed_mentions(session, settings.app_id, chat),
                "registrations": [
                    {
                        "id": r.open_id,
                        "revision": r.revision,
                        "enabled": r.enabled,
                        **r.data,
                    }
                    for r in session.scalars(
                        select(BotReceiver).where(
                            BotReceiver.app_id == settings.app_id,
                            BotReceiver.chat_id == chat,
                        )
                    )
                ],
            }
            for chat in sorted(settings.allowed_chat_ids)
        ]


def require_receiver(client, settings, chat_id, person):
    if chat_id not in settings.allowed_chat_ids:
        raise BoardProblem(403, "SOURCE_DENIED", "群未授权")
    with SessionLocal() as session:
        bot = next(
            (
                b
                for b in registered_bots(session, settings.app_id, chat_id)
                if b["id"] == person["id"]
            ),
            None,
        )
    if (
        not bot
        or bot["name"] != person["name"]
        or bot["receiver_revision"] != person.get("receiver_revision")
    ):
        raise BoardProblem(409, "BOT_RECEIVER_CHANGED", "接收方已停用或身份登记已变化")
    verify_mention(client, chat_id, bot["evidence_message_id"], person["id"])
