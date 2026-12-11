"""话题先形成、任务再对照。这里只校验来源与协议，不把措辞好坏当成任务判据。"""

from typing import Literal
from datetime import date
from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Citation(StrictModel):
    message_id: str
    quote: str = Field(min_length=1, max_length=500)


class Contribution(Citation):
    role: Literal[
        "announcement",
        "clarification",
        "progress",
        "question",
        "reply",
        "chitchat",
        "unresolved",
        "assignment",
        "deadline",
        "delivery",
        "responsibility",
    ]
    reason: str = Field(min_length=3, max_length=300)


class TaskFact(StrictModel):
    value: str = Field(min_length=1, max_length=1000)
    evidence: Citation


class TaskEvent(StrictModel):
    kind: Literal["assignment", "deadline", "delivery"]
    value: str = Field(min_length=1, max_length=1000)
    evidence: Citation


class TaskDraft(StrictModel):
    label: str | None = Field(max_length=100)
    goal: str = Field(min_length=1, max_length=500)
    declaration: Citation
    reported_status: Literal[
        "announced", "in_progress", "testing", "completed", "cancelled", "unclear"
    ]
    status_evidence: Citation | None
    assignee: TaskFact | None = None
    due_date: TaskFact | None = None
    completion: TaskFact | None = None
    events: list[TaskEvent] = Field(default_factory=list, max_length=100)


class ResponsibilityEvent(StrictModel):
    """群/项目范围的持续分工；单个任务的临时指派仍使用 TaskEvent。"""

    work_type: str = Field(
        min_length=1,
        max_length=100,
        description="原文明示的工作类别，必须出现在 evidence.quote 中；不要推测或概括出原文没有的类别",
    )
    subject: str = Field(min_length=1, max_length=100)
    subject_id: str | None = None
    identity_basis: Literal["direct", "remaining"] = "direct"
    action: Literal["assign", "revoke"]
    evidence: Citation


class Topic(StrictModel):
    key: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,50}$")
    previous_topic_id: str | None
    anchor: Citation
    kind: Literal["task", "responsibility", "coordination", "chitchat", "uncertain"]
    title: str = Field(min_length=1, max_length=120)
    summary: str = Field(min_length=5, max_length=700)
    reason: str = Field(min_length=5, max_length=500)
    contributions: list[Contribution] = Field(min_length=1, max_length=100)
    task: TaskDraft | None
    responsibilities: list[ResponsibilityEvent] = Field(
        default_factory=list, max_length=20
    )


class TopicReport(StrictModel):
    topics: list[Topic] = Field(max_length=50)


class CheckedTaskDraft(StrictModel):
    """模型只提交事实事件；负责人、期限和交付字段由程序投影，禁止双写。"""

    label: str | None = Field(max_length=100)
    goal: str = Field(min_length=1, max_length=500)
    declaration: Citation
    reported_status: Literal[
        "announced", "in_progress", "testing", "completed", "cancelled", "unclear"
    ]
    status_evidence: Citation | None
    events: list[TaskEvent] = Field(max_length=100)


class CheckedTopic(Topic):
    previous_topic_id: None = None
    task: CheckedTaskDraft | None


class CheckedTopicReport(StrictModel):
    topics: list[CheckedTopic] = Field(max_length=50)


class BoardLink(StrictModel):
    record_id: str
    field: str
    quote: str = Field(min_length=1, max_length=300)
    conversation_evidence: Citation
    reason: str = Field(min_length=5, max_length=400)


class TopicBinding(StrictModel):
    topic_key: str
    links: list[BoardLink] = Field(max_length=5)
    reason: str = Field(min_length=5, max_length=400)


class BindingReport(StrictModel):
    bindings: list[TopicBinding] = Field(max_length=50)


def check_citation(cite, messages):
    if (
        cite.message_id not in messages
        or cite.quote not in messages[cite.message_id]["text"]
    ):
        raise ValueError("引用必须来自本群当前未撤回消息原文")


def overlaps(left, right):
    return left["message_id"] == right["message_id"] and (
        left["quote"] in right["quote"] or right["quote"] in left["quote"]
    )


def validate_topics(value, context):
    report = TopicReport.model_validate(value)
    messages = {m["message_id"]: m for m in context["messages"] if not m["deleted"]}
    previous = {p["id"]: p for p in context.get("previous_topics", [])}
    covered = set()
    keys = set()
    anchors = set()
    prior_ids = set()
    for topic in report.topics:
        if topic.key in keys:
            raise ValueError("会话 key 重复")
        keys.add(topic.key)
        anchor = (topic.anchor.message_id, topic.anchor.quote)
        if anchor in anchors:
            raise ValueError("同一锚点片段不能重复建立会话")
        anchors.add(anchor)
        if topic.previous_topic_id:
            if (
                topic.previous_topic_id not in previous
                or topic.previous_topic_id in prior_ids
            ):
                raise ValueError("历史会话不存在或重复复用")
            prior_ids.add(topic.previous_topic_id)
            old = previous[topic.previous_topic_id]["payload"]
            if not {c.message_id for c in topic.contributions} & {
                c["message_id"] for c in old["contributions"]
            }:
                raise ValueError("延续会话必须保留共同来源，不能借用无关会话身份")
        local = {c.message_id for c in topic.contributions}
        if topic.anchor.message_id not in local:
            raise ValueError("锚点必须属于本会话")
        check_citation(topic.anchor, messages)
        seen = set()
        for contribution in topic.contributions:
            check_citation(contribution, messages)
            pair = (contribution.message_id, contribution.quote)
            if pair in seen:
                raise ValueError("会话内引用重复")
            seen.add(pair)
            covered.add(contribution.message_id)
        if (topic.kind == "task") != bool(topic.task):
            raise ValueError("只有任务会话需要完整口头任务信息")
        if (topic.kind == "responsibility") != bool(topic.responsibilities):
            raise ValueError(
                "持续职责须单独成 responsibility 会话并提供分工事件，不能登记为待办任务"
            )
        for duty in topic.responsibilities:
            check_citation(duty.evidence, messages)
            if duty.work_type not in duty.evidence.quote:
                raise ValueError(
                    "长期职责必须引用原文明示的工作类别，work_type 须保留引文里的类别词。没有类别的‘由某人负责’不能扩展成长期职责，请结合原话追溯具体任务。"
                )
            if (
                duty.evidence.message_id not in local
                or duty.subject not in duty.evidence.quote
            ):
                raise ValueError("职责主体必须保留本会话原文称呼，不能猜测剩下的人是谁")
            if not any(
                c.role == "responsibility" and c.message_id == duty.evidence.message_id
                for c in topic.contributions
            ):
                raise ValueError("职责事件必须对应 responsibility 角色的原文贡献")
        if topic.task:
            task = topic.task
            if context.get("task_facts_version", 0) >= 3:
                from app.agent.task_events import verify_projection

                verify_projection(topic.model_dump(), context)
            for fact in (task.assignee, task.due_date, task.completion):
                if fact:
                    check_citation(fact.evidence, messages)
                    if fact.evidence.message_id not in local:
                        raise ValueError("任务事实必须引用本会话证据")
            if (
                task.assignee
                and task.assignee.value not in task.assignee.evidence.quote
            ):
                raise ValueError("负责人须保留原文称呼，不能把发布者猜成负责人")
            if task.due_date:
                if (
                    date.fromisoformat(task.due_date.value).isoformat()
                    != task.due_date.value
                ):
                    raise ValueError("截止日期须为 YYYY-MM-DD；无法确定则保留 null")
            check_citation(task.declaration, messages)
            if task.declaration.message_id not in local:
                raise ValueError("任务发布来源必须属于会话")
            if task.label and not any(
                task.label.casefold() in c.quote.casefold() for c in topic.contributions
            ):
                raise ValueError("口头任务代号必须出现在会话原文中")
            if task.reported_status != "unclear" and not task.status_evidence:
                raise ValueError(
                    f"topics[{topic.key}].task.status_evidence 缺失，reported_status={task.reported_status}。请引用本会话原文；没有依据时改为 unclear。"
                )
            if task.status_evidence:
                check_citation(task.status_evidence, messages)
                if task.status_evidence.message_id not in local:
                    raise ValueError(
                        f"topics[{topic.key}].task.status_evidence 引用了本会话以外的消息；请修正引用或将相应原文贡献归入该任务"
                    )
    if covered != set(messages):
        raise ValueError("全部消息都应进入会话或未决话题，不能静默丢弃")
    duty_cites = [
        d.evidence.model_dump() for t in report.topics for d in t.responsibilities
    ]
    task_assignments = [
        e.evidence.model_dump()
        for t in report.topics
        if t.task
        for e in t.task.events
        if e.kind == "assignment"
    ]
    if any(overlaps(d, a) for d in duty_cites for a in task_assignments):
        raise ValueError(
            "同一原话片段不能同时作为长期职责和单次任务指派；若同一消息包含两类安排，须分别引用不重叠的原文片段"
        )
    return report.model_dump()


def validate_bindings(value, topics, context):
    report = BindingReport.model_validate(value)
    subjects = {t["key"]: t for t in topics["topics"] if t["kind"] == "task"}
    keys = [b.topic_key for b in report.bindings]
    if len(set(keys)) != len(keys):
        raise ValueError("topic_key 不得重复")
    if set(keys) != set(subjects):
        raise ValueError(
            f"只提交 kind=task 的话题。允许的 topic_key={sorted(subjects)}；删除多余项={sorted(set(keys)-set(subjects))}；补全缺失项={sorted(set(subjects)-set(keys))}"
        )
    candidates = {t["record_id"]: t for t in context["tasks"]}
    messages = {m["message_id"]: m for m in context["messages"] if not m["deleted"]}
    for binding in report.bindings:
        if len({l.record_id for l in binding.links}) != len(binding.links):
            raise ValueError("任务对照重复")
        local = {c["message_id"] for c in subjects[binding.topic_key]["contributions"]}
        for link in binding.links:
            candidate = candidates.get(link.record_id)
            if (
                not candidate
                or link.field not in candidate["fields"]
                or link.quote not in str(candidate["fields"][link.field] or "")
            ):
                raise ValueError("表格引用必须是授权候选的真实字段")
            check_citation(link.conversation_evidence, messages)
            if link.conversation_evidence.message_id not in local:
                raise ValueError("表格对照必须引用本会话证据")
    return report.model_dump()
