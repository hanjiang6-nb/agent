"""原文事件是唯一事实输入，任务字段与任务摘要由同一个投影生成。"""

from copy import deepcopy
from datetime import date

EVENT_FIELDS = {
    "assignment": "assignee",
    "deadline": "due_date",
    "delivery": "completion",
}
STATUS_LABELS = {
    "announced": "已发布",
    "in_progress": "进行中",
    "testing": "测试中",
    "completed": "已报完成，待验收",
    "cancelled": "已报取消，待确认",
    "unclear": "进展待明确",
}


def project_events(topic, context):
    messages = {m["message_id"]: m for m in context["messages"] if not m["deleted"]}
    contributions = topic["contributions"]
    events = topic["task"].get("events", [])
    by_kind, seen = {}, set()
    for event in events:
        kind, value, cite = event["kind"], event["value"], event["evidence"]
        message = messages.get(cite["message_id"])
        if not message or cite["quote"] not in message["text"]:
            raise ValueError("事实事件必须引用当前未撤回的消息原文")
        matching = [
            c
            for c in contributions
            if c["message_id"] == cite["message_id"]
            and c["role"] == kind
            and (cite["quote"] in c["quote"] or c["quote"] in cite["quote"])
        ]
        if not matching:
            raise ValueError(
                "事实事件必须属于本任务的相应分派、期限或交付消息，不能借用其他会话"
            )
        key = (kind, cite["message_id"])
        if key in seen:
            raise ValueError("同一消息的同类事实不能提交互相矛盾的多个值")
        seen.add(key)
        if kind == "assignment" and value not in cite["quote"]:
            raise ValueError("责任主体保留原文称呼，不猜实名或机器人账号")
        if kind == "deadline" and date.fromisoformat(value).isoformat() != value:
            raise ValueError("明确期限的事件值必须为 YYYY-MM-DD")
        by_kind.setdefault(kind, []).append(
            (message["create_time_ms"], cite["message_id"], event)
        )
    for contribution in contributions:
        if (
            contribution["role"] in EVENT_FIELDS
            and (contribution["role"], contribution["message_id"]) not in seen
        ):
            raise ValueError(
                "已识别为分派、期限或交付的消息，必须提交相应事件，不能静默丢弃"
            )
    facts = {field: None for field in EVENT_FIELDS.values()}
    for kind, candidates in by_kind.items():
        event = sorted(candidates, key=lambda item: (item[0], item[1]))[-1][2]
        facts[EVENT_FIELDS[kind]] = {
            "value": event["value"],
            "evidence": deepcopy(event["evidence"]),
        }
    return facts


def task_summary(task):
    owner = (task.get("assignee") or {}).get("value", "未指定")
    deadline = (task.get("due_date") or {}).get("value", "未指定")
    completion = (task.get("completion") or {}).get("value", "尚未提交")
    return (
        f"目标：{task['goal']}；进展：{STATUS_LABELS[task['reported_status']]}；"
        f"责任主体：{owner}；截止日期：{deadline}；交付：{completion}"
    )[:700]


def normalize_events(report, context):
    result = deepcopy(report)
    for topic in result["topics"]:
        if topic["kind"] == "task" and topic.get("task"):
            # “已发布”的依据就是发布事件，不要求模型重复填写同一份引用。
            # 进行中、测试、完成等额外状态仍必须提供独立证据。
            if topic["task"]["reported_status"] == "announced" and not topic[
                "task"
            ].get("status_evidence"):
                topic["task"]["status_evidence"] = deepcopy(
                    topic["task"]["declaration"]
                )
            topic["task"].update(project_events(topic, context))
            topic["summary"] = task_summary(topic["task"])
    return result


def verify_projection(topic, context):
    facts = project_events(topic, context)
    if any(topic["task"].get(field) != value for field, value in facts.items()):
        raise ValueError("任务字段与原文事件投影不一致，拒绝发布或恢复")
    if topic["summary"] != task_summary(topic["task"]):
        raise ValueError("任务摘要与事实投影不一致，拒绝发布或恢复")
