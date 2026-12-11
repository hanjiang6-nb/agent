"""有来源的业务记忆，不把旧模型总结当成可覆盖原话的事实。"""

from copy import deepcopy
from datetime import datetime, timezone
from sqlalchemy import select
from app.models.dialogue import BusinessDialogue, DialogueVersion, QuestionTurn, QuestionSession
from app.models.topic import OralTask
from app.models.task_workflow import TaskWorkflow
from app.models.responsibility import Responsibility
from app.models.sync_operation import SyncOperation
from app.repositories.analysis_reviews import digest


def build_business_context(session, scope, chat):
    state = session.get(BusinessDialogue, (scope, chat))
    tasks = []
    for task in session.scalars(
        select(OralTask)
        .where(
            OralTask.scope == scope, OralTask.chat_id == chat, OralTask.active.is_(True)
        )
        .order_by(OralTask.created_at)
    ):
        workflow = session.get(TaskWorkflow, task.id)
        tasks.append(
            {
                "id": str(task.id),
                "topic_id": str(task.topic_id),
                "title": task.fields.get("title"),
                "model_proposal": deepcopy(task.fields),
                "source_run_id": str(task.current_run_id),
                "workflow": (
                    {
                        "revision": workflow.revision,
                        "state": workflow.state,
                        **deepcopy(workflow.data),
                    }
                    if workflow
                    else None
                ),
                "table_record_id": task.remote_record_id,
            }
        )
    duties = [
        {"id": r.id, "revision": r.revision, **deepcopy(r.data)}
        for r in session.scalars(
            select(Responsibility)
            .where(
                Responsibility.scope == scope,
                Responsibility.chat_id == chat,
                Responsibility.active.is_(True),
            )
            .order_by(Responsibility.id)
        )
    ]
    notices = [
        {
            "message_id": r.message_id,
            "text": r.payload["text"],
            "created_at": r.created_at.isoformat(),
            "status": r.state,
            "authority": "assistant_utterance_not_human_instruction",
        }
        for r in session.scalars(
            select(SyncOperation)
            .where(
                SyncOperation.scope == scope,
                SyncOperation.chat_id == chat,
                SyncOperation.kind == "notify_chat",
                ~SyncOperation.payload.has_key("private_user_id"),
                SyncOperation.state == "succeeded",
                SyncOperation.message_id.is_not(None),
            )
            .order_by(SyncOperation.created_at.desc())
            .limit(12)
        )
    ]
    result = {
        "revision": state.revision if state else 0,
        "last_interpretation": deepcopy(state.data) if state else {},
        "tasks": tasks,
        "responsibilities": duties,
        "assistant_dialogue": list(reversed(notices)),
        "rules": [
            "原始消息与人工确认优先于历史模型解释；冲突必须保留。",
            "任务状态、模型建议、消息已送达、接单和完成是不同事实。",
            "机器人历史发言用于理解用户在回答什么，不能据此创造人的指令。",
        ],
    }
    result["snapshot_hash"] = digest(result)
    return result


def publish_dialogue(session, run):
    from app.agent.dialogue_contracts import validate_dialogue
    from app.repositories.topics import topic_identity

    context = run.input_data
    if not context.get("business_context_version"):
        return
    report = run.result["conversation"]
    data = validate_dialogue(run.result["dialogue"], context, report)
    topic_map = {t["key"]: str(topic_identity(context, t)) for t in report["topics"]}
    for blocker in data.get("coordination_blockers", []):
        blocker["topic_id"] = topic_map[blocker.pop("topic_key")]
    data["focus"] = [
        {
            "topic_id": topic_map[k],
            "title": next(t["title"] for t in report["topics"] if t["key"] == k),
        }
        for k in data.pop("focus_topic_keys")
    ]
    for q in data["questions"]:
        # 语义 Agent 指明依赖哪项职责，身份核验结果决定该身份问题是否仍未决。
        # 只解除身份歧义；永远不把职责已匹配当作接单或任务已完成。
        work_type = q.get("depends_on_work_type")
        matches = [
            d
            for d in run.result.get("employee_graph", {}).get("duties", [])
            if d["work_type"] == work_type
            and d["evidence"]["message_id"] == q["evidence"]["message_id"]
            and d.get("person")
            and d.get("status") == "eligible"
        ]
        if q["status"] == "open" and len(matches) == 1:
            duty = matches[0]
            q["status"] = "resolved"
            q["resolved_by"] = {
                "kind": "verified_responsibility",
                "duty_id": duty["id"],
                "person": deepcopy(duty["person"]),
                "run_id": str(run.id),
            }
            q["interpretation"] = (
                "职责身份已核验为“" + duty["person"]["name"] + "”；这不代表对方已接单。"
            )
        q["topic_id"] = topic_map.get(q.pop("topic_key"))
        q["id"] = digest(
            {"message_id": q["evidence"]["message_id"], "question": q["question"]}
        )
    row = session.get(
        BusinessDialogue, (context["scope"], context["chat_id"]), with_for_update=True
    )
    if row is None:
        row = BusinessDialogue(
            scope=context["scope"],
            chat_id=context["chat_id"],
            revision=0,
            data={},
            source_hash="",
        )
        session.add(row)
        session.flush()
    if row.run_id == run.id:
        return
    old_questions = {q["id"]: q for q in row.data.get("questions", [])}
    for question in data["questions"]:
        previous = question.pop("previous_question_id", None)
        if previous:
            question["id"] = previous
    incoming = {q["id"] for q in data["questions"]}
    messages = {m["message_id"]: m for m in context["messages"]}
    if context.get("window"):
        from app.integrations.feishu.settings import FeishuSettings
        from app.services.message_evidence import load_messages

        # 一页负责处理的原话之外，仍有未解决的问题和排队等待回答的人。
        pending_ids = {q["evidence"]["message_id"] for q in old_questions.values() if q["status"] == "open"}
        messages.update(load_messages(
            session, FeishuSettings.from_env().app_id, row.chat_id, pending_ids - messages.keys()
        ))
        changed = set(context["window"]["changed_message_ids"])
        fresh_inquiries = {q["evidence"]["message_id"] for q in data["inquiries"]}
        previous = {q["evidence"]["message_id"]: q for q in row.data.get("inquiries", [])
                    if q["addressed_to_assistant"] and q["evidence"]["message_id"] not in changed | fresh_inquiries}
        if previous:
            enqueued = set(session.scalars(
                select(QuestionTurn.source_message_id)
                .join(QuestionSession, QuestionSession.id == QuestionTurn.session_id)
                .where(QuestionSession.scope == row.scope, QuestionSession.chat_id == row.chat_id,
                       QuestionSession.channel == "feishu", QuestionTurn.source_message_id.in_(previous))
            ))
            data["inquiries"].extend(deepcopy(q) for key, q in previous.items() if key not in enqueued)
        touched_topics = {
            topic_map[t["key"]] for t in report["topics"]
            if any(c["message_id"] in changed for c in t["contributions"])
        }
        current_blockers = data.setdefault("coordination_blockers", [])
        replaced = {b["topic_id"] for b in current_blockers}
        for old in row.data.get("coordination_blockers", []):
            evidence_ids = {c["message_id"] for c in [*old["positions"], old["impact"]]}
            if old["topic_id"] not in touched_topics | replaced and not changed & evidence_ids:
                current_blockers.append(deepcopy(old))
    for key, old in old_questions.items():
        if key in incoming or old["status"] != "open":
            continue
        # 遗漏不是解决。只有相同原始问题的唯一后续解释才能替代它。
        replacements = [
            q
            for q in data["questions"]
            if q["evidence"]["message_id"] == old["evidence"]["message_id"]
            and q["topic_id"] == old["topic_id"]
            and q.get("depends_on_work_type") == old.get("depends_on_work_type")
        ]
        if (
            len(replacements) == 1
            and sum(
                q["evidence"]["message_id"] == old["evidence"]["message_id"]
                for q in old_questions.values()
            )
            == 1
        ):
            replacements[0]["id"] = key
            continue
        retained = deepcopy(old)
        message = messages.get(old["evidence"]["message_id"])
        if (
            not message
            or message["deleted"]
            or old["evidence"]["quote"] not in message["text"]
        ):
            retained["status"] = "invalidated"
            retained["interpretation"] = (
                "问题来源已修改或撤回，旧问题失效；保留历史，不视为已经解决。"
            )
        data["questions"].append(retained)
    row.revision += 1
    row.run_id, row.source_hash, row.data = run.id, context["source_hash"], data
    row.updated_at = datetime.now(timezone.utc)
    session.add(
        DialogueVersion(
            scope=row.scope,
            chat_id=row.chat_id,
            revision=row.revision,
            run_id=run.id,
            source_hash=row.source_hash,
            data=deepcopy(data),
        )
    )
