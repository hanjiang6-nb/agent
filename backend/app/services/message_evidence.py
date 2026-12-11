"""按已授权来源回读原始消息，包括编辑和撤回后的最新观测。"""

from sqlalchemy import select

from app.models.feishu import FeishuMessage


def message_payload(row):
    return {
        "message_id": row.message_id,
        "text": (row.text or "")[:2000],
        "truncated": len(row.text or "") > 2000,
        "sender_id": row.sender_id,
        "sender_type": row.sender_type,
        "mentions": row.mentions or [],
        "parent_id": row.parent_id,
        "root_id": row.root_id,
        "deleted": row.deleted,
        "observation": row.last_observation_id,
        "create_time_ms": row.create_time_ms,
        "update_time_ms": row.update_time_ms,
        "chat_id": row.chat_id,
    }


def load_messages(session, app_id, chat_id, identifiers):
    ids = set(identifiers)
    if not ids:
        return {}
    rows = session.scalars(select(FeishuMessage).where(
        FeishuMessage.app_id == app_id, FeishuMessage.chat_id == chat_id,
        FeishuMessage.message_id.in_(ids), FeishuMessage.message_type == "text",
    ))
    return {row.message_id: message_payload(row) for row in rows}
