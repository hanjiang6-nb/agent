"""模型解释指代与问答关系，程序验证出处、时序和状态迁移。"""

from typing import Literal
from pydantic import Field
from app.agent.topic_contracts import StrictModel, Citation, check_citation


class OpenQuestion(StrictModel):
    previous_question_id: str | None = Field(
        default=None, description="延续业务记忆中的未决问题时复制其id；新问题为null"
    )
    depends_on_work_type: str | None = Field(
        default=None,
        description="若问题是在确认某项持续职责由谁承担，填写该职责的原文工作类别，例如测试；其他问题为null",
    )
    question: str = Field(min_length=2, max_length=500)
    evidence: Citation
    topic_key: str | None
    status: Literal["open", "resolved", "superseded"]
    resolution: Citation | None
    interpretation: str = Field(min_length=2, max_length=500)


class Inquiry(StrictModel):
    evidence: Citation
    addressed_to_assistant: bool
    interpretation: str = Field(min_length=2, max_length=500)


class DialogueReport(StrictModel):
    focus_topic_keys: list[str] = Field(max_length=5)
    questions: list[OpenQuestion] = Field(max_length=30)
    inquiries: list[Inquiry] = Field(max_length=30)


class CoordinationBlocker(StrictModel):
    topic_key: str
    positions: list[Citation] = Field(min_length=2, max_length=4)
    impact: Citation = Field(description="群中明确说明哪项工作受阻的逐字引文")
    summary: str = Field(min_length=5, max_length=300)
    decision_needed: str = Field(min_length=3, max_length=200)


class AttentionDialogueReport(DialogueReport):
    coordination_blockers: list[CoordinationBlocker] = Field(max_length=6)


def check_coordination(blockers, topics, messages):
    by_key = {t["key"]: t for t in topics["topics"]}
    seen = set()
    for blocker in blockers:
        topic = by_key.get(blocker.topic_key)
        if not topic or topic["kind"] not in {"task", "coordination", "uncertain"}:
            raise ValueError("协作阻塞须关联本轮具体工作或协调话题")
        if blocker.topic_key in seen:
            raise ValueError("同一话题只提交一次当前协作阻塞")
        seen.add(blocker.topic_key)
        contributions = {c["message_id"] for c in topic["contributions"]}
        authors = set()
        for cite in [*blocker.positions, blocker.impact]:
            check_citation(cite, messages)
            message = messages[cite.message_id]
            if cite.message_id not in contributions or message["sender_type"] != "user" or not message["sender_id"]:
                raise ValueError("阻塞依据必须来自该话题中真实人员的原话")
        for cite in blocker.positions:
            authors.add(messages[cite.message_id]["sender_id"])
        if len(authors) < 2:
            raise ValueError("协调分歧需要至少两名不同成员的原话")


def validate_dialogue(value, context, topics):
    report = (
        AttentionDialogueReport.model_validate(value)
        if context.get("coordination_signal_version")
        else DialogueReport.model_validate(value)
    )
    messages = {m["message_id"]: m for m in context["messages"] if not m["deleted"]}
    keys = {t["key"] for t in topics["topics"]}
    if isinstance(report, AttentionDialogueReport):
        check_coordination(report.coordination_blockers, topics, messages)
    if not set(report.focus_topic_keys) <= keys:
        raise ValueError("当前讨论焦点必须属于本轮会话")
    seen = set()
    previous_ids = set()
    for q in report.questions:
        check_citation(q.evidence, messages)
        if q.previous_question_id:
            if q.previous_question_id in previous_ids:
                raise ValueError("同一个历史问题不能重复更新")
            previous_ids.add(q.previous_question_id)
            previous = {
                p["id"]: p
                for p in context.get("business_context", {})
                .get("last_interpretation", {})
                .get("questions", [])
            }
            old = previous.get(q.previous_question_id)
            if not old or old["evidence"]["message_id"] != q.evidence.message_id:
                raise ValueError("延续的问题必须存在于当前项目记忆并保留问题来源")
        identity = (q.evidence.message_id, q.question)
        if identity in seen:
            raise ValueError("待澄清事项重复")
        seen.add(identity)
        if q.topic_key is not None and q.topic_key not in keys:
            raise ValueError("待澄清事项指向未知话题")
        if (q.status == "open") != (q.resolution is None):
            raise ValueError(
                "关闭问题必须提供新的解决或撤销原文，未解决不得填写解决依据"
            )
        if q.resolution:
            check_citation(q.resolution, messages)
            if (
                messages[q.resolution.message_id]["create_time_ms"]
                <= messages[q.evidence.message_id]["create_time_ms"]
            ):
                raise ValueError("不能用问题自身或更早的消息证明它后来已解决")
    inquiry_ids = set()
    for q in report.inquiries:
        check_citation(q.evidence, messages)
        m = messages[q.evidence.message_id]
        if m["sender_type"] != "user" or not m["sender_id"]:
            raise ValueError(
                "只有真实用户消息可进入用户问答，机器人发言不能形成自问自答"
            )
        if m["message_id"] in inquiry_ids:
            raise ValueError("同一用户消息不能重复生成问答")
        inquiry_ids.add(m["message_id"])
    return report.model_dump()
