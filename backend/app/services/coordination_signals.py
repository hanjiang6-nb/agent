"""把当前会话里有工作影响的多人分歧投影为可追问的项目提醒。"""

from datetime import datetime, timezone

from app.integrations.feishu.settings import FeishuSettings
from app.models.dialogue import BusinessDialogue
from app.repositories.analysis_reviews import digest
from app.repositories.conversations import current_associations
from app.services.project_board import BoardProblem
from app.services.message_evidence import load_messages


def current_coordination_items(session, scope, chat_id):
    settings = FeishuSettings.from_env()
    if chat_id not in settings.allowed_chat_ids:
        return []
    dialogue = session.get(BusinessDialogue, (scope, chat_id))
    if not dialogue or not dialogue.data.get("coordination_blockers"):
        return []
    try:
        context, run, topics = current_associations(session, scope, chat_id, settings)
    except BoardProblem:
        # 新消息可能已解决分歧，旧判断不能继续用于提醒或新的追问。
        return []
    if run.id != dialogue.run_id or context["source_hash"] != dialogue.source_hash:
        return []
    by_topic = {str(t["id"]): t for t in topics}
    quoted_ids = {
        c["message_id"] for b in dialogue.data["coordination_blockers"]
        for c in [*b["positions"], b["impact"]]
    }
    messages = load_messages(session, settings.app_id, chat_id, quoted_ids)
    items = []
    for blocker in dialogue.data["coordination_blockers"]:
        topic = by_topic.get(blocker["topic_id"])
        if not topic:
            continue
        citations = [(c, "讨论原话") for c in blocker["positions"]]
        citations.append((blocker["impact"], "工作影响"))
        sources = [messages.get(c["message_id"]) for c, _ in citations]
        if any(
            not m or m["deleted"] or m["chat_id"] != chat_id or m["sender_type"] != "user"
            or not m["sender_id"] or c["quote"] not in m["text"]
            for (c, _), m in zip(citations, sources)
        ):
            continue
        if len({m["sender_id"] for m in sources[:-1]}) < 2:
            continue
        # 仅在依据变化时产生新版本，避免模型换种措辞就重复推送。
        versions = {m["message_id"]: [m["update_time_ms"], m["text"]] for m in sources}
        timestamp = max(max(m["update_time_ms"], m["create_time_ms"]) for m in sources)
        items.append({
            "attention_id": "coordination:" + blocker["topic_id"],
            "project_chat_id": chat_id,
            "task_code": None,
            "title": topic["title"],
            "kind": "coordination_blocker",
            "priority": "medium",
            "summary": blocker["summary"],
            "questions": [blocker["decision_needed"]],
            "evidence": [
                {"source": "message", "id": c["message_id"], "label": label, "quote": c["quote"]}
                for c, label in citations
            ],
            "evidence_version": int(digest(versions)[:12], 16),
            "updated_at": datetime.fromtimestamp(timestamp / 1000, timezone.utc).isoformat(),
        })
    return items
