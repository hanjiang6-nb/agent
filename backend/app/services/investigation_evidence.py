"""将语义关联转为调查证据。关联不是事实确认，原文和判断依据一起保留。"""
from sqlalchemy import select

from app.models.investigation import InvestigationEvidence
from app.models.task_sync import TaskChange
from app.repositories.analysis_reviews import digest
from app.repositories.conversations import current_associations
from app.services.analysis_context import build_context
from app.services.project_board import BoardProblem


def collect_evidence(session, case, task, settings):
    event = session.scalar(select(TaskChange).where(TaskChange.scope == task.scope,
        TaskChange.record_id == task.record_id, TaskChange.version == task.version))
    if not event:
        raise BoardProblem(409, "MISSING_CHANGE", "任务缺少对应观测版本")
    context = build_context(session, task, event, settings)
    prior = session.get(InvestigationEvidence, (case.id, case.evidence_version)) if case.evidence_version else None
    old = prior.context if prior else {}
    chat = task.fields.get("来源群ID", "")
    old_index = old.get("source_index", {}) if old.get("task", {}).get("fields", {}).get("来源群ID", "") == chat else {}
    index, selected, associations = {}, {}, []
    if chat:
        source, run, decisions = current_associations(session, case.scope, chat, settings)
        from app.services.message_evidence import load_messages
        related = [t for t in decisions if any(l["record_id"] == task.record_id for l in t["binding"]["links"])]
        ids = {c["message_id"] for t in related for c in t["contributions"]}
        messages = load_messages(session, settings.app_id, chat, ids)
        for topic in related:
            links = [link for link in topic["binding"]["links"] if link["record_id"] == task.record_id]
            if not links:
                continue
            relation = {"topic_id":topic["id"],"title":topic["title"],"reason":topic["binding"]["reason"],"links":links}
            associations.append(relation)
            for identifier in {c["message_id"] for c in topic["contributions"]}:
                message = messages.get(identifier)
                citations = (c["quote"] for c in topic["contributions"] if c["message_id"] == identifier)
                if not message or message["deleted"] or any(q not in message["text"] for q in citations):
                    raise BoardProblem(409, "EVIDENCE_SUPERSEDED", "讨论原话已变化，等待重新核验关联")
                selected[identifier] = {**message, "matched_by": ["topic_context"]}
                entry = index.setdefault(identifier, {"observation": message["observation"], "included": True, "relations": []})
                # 模型换一种措辞不算新的业务证据；关联目标/引用/人工版本变化才算。
                entry["relations"].append(digest({"topic_id":topic["id"],
                    "targets": sorted(l["record_id"] for l in links),
                    "citations": sorted({c["message_id"] for c in topic["contributions"]})}))
        context["association_run_id"] = str(run.id)
        context["associations"] = associations
        context["coverage"] = {**source["coverage"], "reason": "agent_semantic" if selected else "no_related_messages",
            "limitations": [*source["coverage"]["limitations"], "关联表示可能涉及该任务，不表示消息说法已获证实；需要核对语义和业务事实。"]}
    for identifier in old_index:
        if identifier not in index:
            index[identifier] = {"included": False}
    for entry in index.values():
        if "relations" in entry:
            entry["relations"].sort()
    context["messages"] = sorted(selected.values(), key=lambda m: (m["create_time_ms"], m["message_id"]))
    context["source_index"] = index
    fingerprint = digest({"task": context["task"], "source_index": index, "policy_version": 3})
    delta = {"task_version_before": old.get("task", {}).get("version"), "task_version_after": task.version,
        "added_messages": sorted(k for k, v in index.items() if v["included"] and not old_index.get(k, {}).get("included")),
        "changed_messages": sorted(k for k in index.keys() & old_index.keys() if index[k] != old_index[k]),
        "withdrawn_messages": sorted(k for k, v in index.items() if not v["included"] and old_index.get(k, {}).get("included")),
        "source_chat_changed": bool(old) and old.get("task", {}).get("fields", {}).get("来源群ID", "") != chat}
    return context, fingerprint, delta
