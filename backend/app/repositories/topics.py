"""发布已核验的会话版本、口头任务和来源；表格同步另由确定性服务处理。"""

from copy import deepcopy
from uuid import UUID, uuid5, NAMESPACE_URL
from sqlalchemy import select
from app.agent.task_events import project_events, task_summary
from app.integrations.feishu.settings import FeishuSettings
from app.models.topic import ConversationTopic, TopicVersion, OralTask
from app.models.task_sync import ProjectTask
from app.repositories.analysis_reviews import digest
from app.services.message_evidence import load_messages


def topic_identity(context, topic):
    if topic["previous_topic_id"]:
        return UUID(topic["previous_topic_id"])
    if "window" in context:
        anchor = topic["anchor"]
        # 模型可能缩短原句；同条消息内多个事项仍须通过引文唯一匹配。
        matches = []
        for item in context.get("previous_topics", []):
            old = item["payload"]
            old_anchor = old["anchor"]
            if (
                old["kind"] == topic["kind"] and old_anchor["message_id"] == anchor["message_id"]
                and (old_anchor["quote"] in anchor["quote"] or anchor["quote"] in old_anchor["quote"])
            ):
                matches.append(item["id"])
        if len(matches) == 1:
            return UUID(matches[0])
    return uuid5(
        NAMESPACE_URL,
        context["scope"] + "/" + context["chat_id"] + "/" + digest(topic["anchor"]),
    )


def current_citation(cite, messages):
    if not cite:
        return False
    message = messages.get(cite["message_id"])
    return bool(message and not message["deleted"] and cite["quote"] in message["text"])


def merge_citations(previous, incoming, changed, messages, archived, *, nested=False):
    """按原话身份合并；本批变更替换旧引用，纯背景保留已核实的事实。"""
    entries = {}
    for item in incoming:
        cite = item["evidence"] if nested else item
        if (cite["message_id"] in changed or cite["message_id"] not in archived) and current_citation(cite, messages):
            key = (cite["message_id"], item["kind"] if nested else cite["quote"])
            entries[key] = deepcopy(item)
    for item in previous:
        cite = item["evidence"] if nested else item
        if cite["message_id"] not in changed and current_citation(cite, messages):
            key = (cite["message_id"], item["kind"] if nested else cite["quote"])
            entries[key] = deepcopy(item)
    return sorted(entries.values(), key=lambda i: (
        messages[(i["evidence"] if nested else i)["message_id"]]["create_time_ms"],
        (i["evidence"] if nested else i)["message_id"],
        (i["evidence"] if nested else i)["quote"],
    ))


def merge_window_topic(payload, old, changed, messages, *, residual=False):
    if old["kind"] != payload["kind"]:
        return
    archived = {c["message_id"] for c in old["contributions"]}
    contributions = merge_citations(old["contributions"], payload["contributions"], changed, messages, archived)
    payload["contributions"] = contributions
    if payload["kind"] == "responsibility":
        payload["responsibilities"] = [
            d for d in payload.get("responsibilities", [])
            if d["evidence"]["message_id"] in changed or d["evidence"]["message_id"] not in archived
        ] + [
            deepcopy(d) for d in old.get("responsibilities", [])
            if d["evidence"]["message_id"] not in changed and current_citation(d["evidence"], messages)
        ]
    if payload["kind"] != "task":
        return
    task, last = payload["task"], old["task"]
    task["events"] = merge_citations(last.get("events", []), task.get("events", []),
                                     changed, messages, archived, nested=True)
    task.update(project_events(payload, {"messages": list(messages.values())}))
    if current_citation(last["declaration"], messages) and last["declaration"]["message_id"] not in changed:
        task["declaration"] = deepcopy(last["declaration"])
    before, after = last.get("status_evidence"), task.get("status_evidence")
    if current_citation(before, messages) and before["message_id"] not in changed and (
        not current_citation(after, messages)
        or messages[before["message_id"]]["create_time_ms"] > messages[after["message_id"]]["create_time_ms"]
        or after["message_id"] not in changed
    ):
        task["status_evidence"], task["reported_status"] = deepcopy(before), last["reported_status"]
    elif not current_citation(after, messages) or (residual and after["message_id"] in changed):
        task["status_evidence"], task["reported_status"] = None, "unclear"
    payload["summary"] = task_summary(task)


def retain_binding(session, context, payload, old, changed, messages):
    if payload["kind"] != "task" or payload["binding"]["links"]:
        return
    # 本页未读到依据时，沿用同时满足本群原话及表中原字段的历史关联。
    valid = []
    for link in old["binding"]["links"]:
        cite = link["conversation_evidence"]
        if cite["message_id"] in changed or not current_citation(cite, messages):
            continue
        task = session.get(ProjectTask, (context["scope"], link["record_id"]))
        if (task and not task.deleted and task.fields.get("来源群ID") == context["chat_id"]
                and link["quote"] in str(task.fields.get(link["field"]) or "")):
            valid.append(deepcopy(link))
    if valid:
        payload["binding"] = {**old["binding"], "topic_key": payload["key"], "links": valid}

def window_payloads(session, context, previous, entries, messages):
    changed = set(context["window"]["changed_message_ids"])
    prior = {t.id: t for t in previous}
    handled = set()
    affected = {
        t.id for t in previous
        if any(c["message_id"] in changed for c in t.payload["contributions"])
    }
    writes = []
    for identifier, payload in entries:
        if identifier not in affected and not any(c["message_id"] in changed for c in payload["contributions"]):
            continue
        handled.add(identifier)
        writes.append((identifier, payload, False))
    retired = affected - handled
    for identifier in list(retired):
        old = prior[identifier].payload
        old_ids = {c["message_id"] for c in old["contributions"]}
        if old["anchor"]["message_id"] in changed or old_ids <= messages.keys():
            continue
        if old["kind"] == "task" and old["task"]["declaration"]["message_id"] in changed:
            continue
        # 没有一份完整的替代解释，只移除此批已被撤回或重新归类的证据。
        payload = deepcopy(old)
        payload["contributions"] = []
        if payload.get("task"):
            payload["task"]["events"] = []
        payload["responsibilities"] = [
            d for d in payload.get("responsibilities", []) if d["evidence"]["message_id"] not in changed
        ]
        payload["binding"]["links"] = []
        writes.append((identifier, payload, True))
        retired.remove(identifier)
    # 模型上下文保持有界；只为正在修订的事项回查其自身跨页原话。
    old_ids = {
        c["message_id"] for identifier, _, _ in writes if identifier in prior
        for c in prior[identifier].payload["contributions"]
    }
    messages.update(load_messages(session, FeishuSettings.from_env().app_id, context["chat_id"], old_ids - messages.keys()))
    published = []
    for identifier, payload, residual in writes:
        if identifier in prior:
            if residual and (
                not current_citation(payload["anchor"], messages)
                or (payload["kind"] == "task" and not current_citation(payload["task"]["declaration"], messages))
            ):
                retired.add(identifier)
                continue
            merge_window_topic(payload, prior[identifier].payload, changed, messages, residual=residual)
            retain_binding(session, context, payload, prior[identifier].payload, changed, messages)
        published.append((identifier, payload, residual))
    return published, retired

def publish_topics(session, run):
    from app.repositories.responsibilities import publish_responsibilities

    publish_responsibilities(session, run)
    context, report = run.input_data, run.result["conversation"]
    bindings = {b["topic_key"]: b for b in report["bindings"]}
    messages = {m["message_id"]: m for m in context["messages"]}
    previous = session.scalars(
        select(ConversationTopic).where(
            ConversationTopic.scope == context["scope"],
            ConversationTopic.chat_id == context["chat_id"],
            ConversationTopic.active.is_(True),
        )
    ).all()
    entries = []
    for source in report["topics"]:
        identifier = topic_identity(context, source)
        payload = {
            **deepcopy(source),
            "binding": deepcopy(
                bindings.get(
                    source["key"], {"links": [], "reason": "非任务会话无需对照表格"}
                )
            ),
        }
        entries.append((identifier, payload))
    if "window" in context:
        entries, retired = window_payloads(session, context, previous, entries, messages)
    else:
        retired = {t.id for t in previous} - {identifier for identifier, _ in entries}
        entries = [(identifier, payload, False) for identifier, payload in entries]
    for identifier, payload, residual in entries:
        source = payload
        # key 是本次模型提交的临时引用，不能让更换 key 制造会话版本。
        canonical = {
            k: v for k, v in payload.items() if k not in ("key", "previous_topic_id")
        }
        canonical["binding"] = {
            k: v for k, v in payload["binding"].items() if k != "topic_key"
        }
        content_hash = digest(canonical)
        topic = session.get(ConversationTopic, identifier)
        if topic is None:
            topic = ConversationTopic(
                id=identifier,
                scope=context["scope"],
                chat_id=context["chat_id"],
                version=0,
                active=True,
                current_run_id=run.id,
                content_hash="",
                payload={},
            )
            session.add(topic)
            session.flush()
        if topic.content_hash != content_hash or not topic.active:
            topic.version += 1
            topic.payload = payload
            topic.content_hash = content_hash
            session.add(
                TopicVersion(
                    topic_id=identifier,
                    version=topic.version,
                    run_id=run.id,
                    payload=payload,
                )
            )
        topic.current_run_id, topic.active = run.id, True
        oral = session.scalar(
            select(OralTask).where(OralTask.topic_id == identifier).with_for_update()
        )
        if source["kind"] != "task":
            if oral:
                oral.active = False
                oral.sync_state = "source_retracted"

            continue
        task = source["task"]
        if oral is None:
            oral = OralTask(
                id=uuid5(NAMESPACE_URL, str(identifier) + "/oral-task"),
                topic_id=identifier,
                scope=context["scope"],
                chat_id=context["chat_id"],
                active=True,
                version=topic.version,
                fields={},
                first_run_id=run.id,
                current_run_id=run.id,
                base_fields={},
                desired_fields={},
                sync_state="pending",
                conflicts={},
            )
            session.add(oral)
            session.flush()
        old_fields = oral.fields
        if not oral.active and oral.sync_state == "source_retracted":
            oral.sync_state = "pending"
        oral.active, oral.version, oral.current_run_id = True, topic.version, run.id
        oral.fields = {
            **deepcopy(task),
            "title": source["title"],
            "publisher_id": messages[task["declaration"]["message_id"]]["sender_id"],
            "source_message_ids": sorted(
                {c["message_id"] for c in source["contributions"]}
            ),
        }
        graph = run.result.get("employee_graph")
        if "window" in context:
            oral.fields["source_observations"] = {
                k: messages[k]["observation"] for k in oral.fields["source_message_ids"]
            }
        assignment = next((a for a in graph["assignments"] if a["topic_key"] == source["key"]), None) if graph and not residual else None
        prior_assignment = old_fields.get("delegation")
        if "window" in context and prior_assignment and (
            residual or (task.get("assignee") and prior_assignment.get("strategy") == "explicit"
                         and task["assignee"]["evidence"] == prior_assignment.get("evidence")
                         and not (assignment and assignment["strategy"] == "explicit"))
        ):
            evidence = prior_assignment.get("evidence")
            original_messages = {**context.get("duty_sources", {}), **messages}
            if current_citation(evidence, original_messages) and evidence["message_id"] not in context["window"]["changed_message_ids"]:
                assignment = prior_assignment
            elif not assignment:
                assignment = {
                    "topic_key": source["key"], "strategy": "unresolved", "duty_id": None,
                    "person": None, "evidence": None, "duty_version": None,
                    "reason": "原分派的证据已变更，等待重新核实",
                    "blockers": ["当前没有可核验的分派依据"], "status": "needs_confirmation",
                }
        if assignment:
            oral.fields["delegation"] = deepcopy(assignment)
        source_hash = digest(
            {
                "task_facts_version": context.get("task_facts_version", 0),
                "messages": [messages[k] for k in oral.fields["source_message_ids"]],
                "feedback": context["feedback_versions"],
                "delegation": {
                    k: v
                    for k, v in oral.fields.get("delegation", {}).items()
                    if k not in ("reason", "topic_key")
                },
            }
        )
        if source_hash != oral.chat_source_hash:
            status = {
                "announced": "待开始",
                "in_progress": "进行中",
                "testing": "进行中",
                "completed": "已完成",
                "cancelled": None,
                "unclear": None,
            }[task["reported_status"]]
            note = (
                "口头任务（模型整理，保留原话供核对）\n口头代号："
                + (task["label"] or "未指定")
                + "\n发布者ID："
                + oral.fields["publisher_id"]
                + "\n口述进展："
                + task["reported_status"]
            )
            note += "\n" + "\n".join(
                k + "：" + messages[k]["text"]
                for k in oral.fields["source_message_ids"]
            )
            stable_key = (
                oral.base_fields.get("任务编号")
                or oral.desired_fields.get("任务编号")
                or "ORAL-" + oral.id.hex[:16]
            )
            oral.desired_fields = {
                "任务编号": stable_key,
                "任务名称": source["title"],
                "状态": status,
                "来源群ID": context["chat_id"],
                "说明": note[:12000],
            }
            if status is None:
                oral.desired_fields.pop("状态")
            oral.chat_source_hash = source_hash
            if oral.sync_state not in ("conflict", "needs_confirmation"):
                oral.sync_state = "pending"
        # 首次明确匹配外部任务时复用记录；自身登记记录可通过稳定编号确认。
        links = payload["binding"]["links"]
        if not oral.remote_record_id and len(links) == 1:
            record_id = links[0]["record_id"]
            fields = next((t["fields"] for t in context["tasks"] if t["record_id"] == record_id), None)
            if fields is None and "window" in context:
                candidate = session.get(ProjectTask, (context["scope"], record_id))
                if candidate and not candidate.deleted and candidate.fields.get("来源群ID") == context["chat_id"]:
                    fields = candidate.fields
            if fields:
                oral.remote_record_id = record_id
                oral.base_fields = deepcopy(fields)
                oral.desired_fields = {
                    **oral.desired_fields,
                    "任务编号": fields["任务编号"],
                }
        from app.services.task_lifecycle import reconcile

        if not oral.remote_record_id and context.get("task_candidates_truncated"):
            oral.fields = {
                **oral.fields,
                "catalog_review": digest({
                    "source": oral.chat_source_hash, "goal": oral.fields["goal"],
                    "candidates": [[t["record_id"], t["version"]] for t in context["tasks"]],
                }),
            }
        reconcile(session, oral)
    for topic in previous:
        if topic.id in retired:
            topic.active = False
            topic.version += 1
            topic.current_run_id = run.id
            retired_payload = {
                **topic.payload,
                "withdrawn": True,
                "reason": "当前原始对话重组或来源撤回，历史保留，停止自动写表",
            }
            session.add(
                TopicVersion(
                    topic_id=topic.id,
                    version=topic.version,
                    run_id=run.id,
                    payload=retired_payload,
                )
            )
            oral = session.scalar(select(OralTask).where(OralTask.topic_id == topic.id))
            if oral:
                oral.active = False
                oral.sync_state = "source_retracted"


def current_topics(session, scope, chat):
    return session.scalars(
        select(ConversationTopic)
        .where(
            ConversationTopic.scope == scope,
            ConversationTopic.chat_id == chat,
            ConversationTopic.active.is_(True),
        )
        .order_by(ConversationTopic.created_at, ConversationTopic.id)
    ).all()
