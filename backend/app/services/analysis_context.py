"""冻结任务事实；消息关联由独立对话 Agent 提供，不在此按字符串作业务判断。"""
from datetime import datetime, timezone


def build_context(session, task, event, settings):
    chat = task.fields.get("来源群ID", "")
    if chat and chat not in settings.allowed_chat_ids:
        raise ValueError("任务来源群不在允许列表中")
    return {"schema_version": 2, "captured_at": datetime.now(timezone.utc).isoformat(), "scope": task.scope,
        "task": {"record_id": task.record_id, "version": task.version, "fields": task.fields},
        "change": {"id": event.id, "kind": event.kind, "changed_fields": event.changed_fields,
            "before": event.before, "after": event.after, "observed_at": event.observed_at.isoformat()},
        "messages": [], "coverage": {"reason": "no_source_chat" if not chat else "association_pending"}}
