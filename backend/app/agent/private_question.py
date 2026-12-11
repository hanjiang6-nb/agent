"""Let the model disambiguate a DM before it receives unrelated project facts."""

from typing import Literal
from difflib import SequenceMatcher
import re
import unicodedata
from pydantic import Field
from app.agent.topic_contracts import StrictModel


class PrivateQuestionIntent(StrictModel):
    kind: Literal["project_question", "reminder_question", "clarification"] = Field(
        description="用户提出了明确的普通问题、唯一可定位的提醒问题，或还缺少具体业务问题/指代"
    )
    request_quote: str = Field(
        min_length=1, max_length=500, description="逐字引用当前来信中支持本判断的片段"
    )
    requested_fact_quote: str | None = Field(
        max_length=300,
        description="直接回答前，逐字引用用户表达想查什么的片段，例如询问状态或负责人。只提供姓名、身份、任务名而未提出问题时填 null。若在回答上一轮澄清，可引用上一条用户来信中尚未回答的信息需求。",
    )
    reminder_id: str | None = Field(
        description="仅唯一提醒问题填候选的 alert_id，其余为 null"
    )
    subject_quote: str | None = Field(
        max_length=180,
        description="从本次来信逐字复制能与候选编号或业务名称对上的独有片段；沿用已确认焦点或没有线索时为 null",
    )
    clarification: str | None = Field(
        max_length=150, description="仅需澄清时填一句自然、简短的具体追问，其余为 null"
    )


class TaskAwarePrivateIntent(PrivateQuestionIntent):
    task_fact: Literal["owner", "acceptance", "owner_and_acceptance"] | None = Field(
        description="只有完整问题询问一条具体任务的负责人或接单情况时选择对应项。通用职责、如何开发、多项任务或更复杂的问题填 null。"
    )


def named_reminder(quote, question, reminders):
    return next(
        (
            r
            for r in reminders
            if uniquely_names(quote, question, reminders, r["alert_id"])
        ),
        None,
    )


def grounded_task_request(payload, question, context):
    """Independently resolve the named subject and requested field before granting evidence."""
    reminders = context["recent_reminders"]
    selected = (context.get("previously_selected_reminder") or {}).get("alert_id")
    matches = {}
    for reminder in reminders:
        for field in ("title", "task_code"):
            match = SequenceMatcher(
                None, question, reminder.get(field) or "", autojunk=False
            ).find_longest_match()
            if match.size >= 4:
                cue = question[match.a : match.a + match.size]
                if uniquely_names(cue, question, reminders, reminder["alert_id"]):
                    matches[reminder["alert_id"]] = (reminder, cue)
    if len(matches) > 1:
        return payload
    named = named_reminder(payload.subject_quote, question, reminders)
    cue = payload.subject_quote
    if matches:
        named, cue = next(iter(matches.values()))
    target = named["alert_id"] if named else None
    referential = named and (
        payload.kind == "reminder_question"
        or cue in (named.get("task_code"), named["title"])
        or re.search(
            r"(?:这|那)(?:一)?(?:条|项|个任务)|刚(?:刚|才).{0,8}(?:发|提|通知)",
            question,
        )
    )
    if not referential:
        if (
            not named
            and selected
            and re.match(
                r"^\s*(?:那(?:么)?[，, ]*)?(?:他|她|对方|这项任务|这个任务|这件事)",
                question,
            )
        ):
            target, cue = selected, None
        else:
            return payload
    # The user's literal question about a field is stronger evidence than a mutually
    # inconsistent model label. A more complex request still goes through the model.
    owner = re.search(
        r"(?:谁(?:来|在)?负责(?:的)?|负责人(?:是|有)?谁|负责人(?:是谁)?[呢吗])\s*[？?。！! ]*$",
        question,
    )
    acceptance = re.search(
        r"(?:接单|接下|接受(?:了)?(?:这个|这项)?任务)(?:了没(?:有)?|没有|[了吗呢]{1,3})\s*[？?。！! ]*$",
        question,
    )
    task_fact = payload.task_fact
    # A multi-clause question must not be reduced to its last requested field.
    if not re.search(r"[；;。？！?!，,].+|以及|同时|还想", question):
        task_fact = "owner" if owner else "acceptance" if acceptance else task_fact
    if not task_fact:
        return payload
    fact = owner or acceptance
    requested = fact.group().strip() if fact else payload.requested_fact_quote
    if not requested or requested not in question:
        return payload
    return payload.model_copy(
        update={
            "kind": "reminder_question",
            "task_fact": task_fact,
            "request_quote": question[:500],
            "reminder_id": target,
            "subject_quote": cue,
            "requested_fact_quote": requested,
            "clarification": None,
        }
    )


def interpret(payload, question, context):
    if isinstance(payload, TaskAwarePrivateIntent):
        payload = grounded_task_request(payload, question, context)
    if payload.request_quote not in question:
        raise ValueError("必须逐字引用本次用户来信，不能用历史回答替用户提出新问题")
    if payload.kind == "clarification":
        if payload.reminder_id is not None or not (payload.clarification or "").strip():
            raise ValueError("指代不明时请直接提出一个具体问题，不要绑定提醒")
    elif payload.clarification is not None:
        raise ValueError("已有明确问题时无需填写澄清")
    if payload.kind != "clarification":
        fact = (payload.requested_fact_quote or "").strip()
        utterances = [question]
        if context.get("pending_follow_up") and context.get("history"):
            utterances.append(context["history"][-1]["question"])
        if (
            not fact
            or not any(fact in text for text in utterances)
            or (payload.subject_quote and fact in payload.subject_quote)
        ):
            return needs_clarification(payload, "missing_information_request")
    if payload.kind == "reminder_question":
        reminders = context["recent_reminders"]
        if payload.reminder_id not in {n["alert_id"] for n in reminders}:
            raise ValueError("请选择本收件人当前可见的具体提醒")
        selected = (context.get("previously_selected_reminder") or {}).get("alert_id")
        if payload.reminder_id != selected and not uniquely_names(
            payload.subject_quote, question, reminders, payload.reminder_id
        ):
            return needs_clarification(payload, "no_unique_reference")
    elif payload.reminder_id is not None:
        raise ValueError("普通问题或请求澄清不能附带一个猜测的提醒")
    return payload.model_dump()


def needs_clarification(payload, reason):
    return {
        **payload.model_dump(),
        "kind": "clarification",
        "reminder_id": None,
        "subject_quote": None,
        "requested_fact_quote": None,
        "clarification": "你指的是刚才哪一条提醒，还是想确认其他事情？",
        "basis": reason,
    }


def uniquely_names(quote, question, reminders, chosen):
    if not quote or quote not in question:
        return False

    def normalize(value):
        return "".join(
            c
            for c in unicodedata.normalize("NFKC", value or "").casefold()
            if c.isalnum()
        )

    cue = normalize(quote)
    if len(cue) < 2:
        return False
    matches = {
        item["alert_id"]
        for item in reminders
        if any(cue in normalize(item.get(field)) for field in ("title", "task_code"))
    }
    return matches == {chosen}


def selected_context(context, intent):
    if not intent or intent["kind"] != "reminder_question":
        return context
    alert = next(
        n for n in context["recent_reminders"] if n["alert_id"] == intent["reminder_id"]
    )
    return {
        **context,
        "alert_context": alert,
        "direct_task_fact": intent.get("task_fact"),
    }


def recorded_task_answer(intent, context):
    if (
        not intent
        or intent["kind"] != "reminder_question"
        or not intent.get("task_fact")
    ):
        return None
    alert = context.get("alert_context") or {}
    facts = alert.get("task_assignment")
    if not facts or not alert.get("assignment_source_id"):
        return None
    owner = facts["owner"]
    request = intent["task_fact"]
    sentences = [f"你问的是「{alert['title']}」。"]
    if request in {"owner", "owner_and_acceptance"} or not owner:
        sentences.append(
            f"任务表登记的负责人是{owner}。"
            if owner
            else "任务表的负责人还没填写，目前无法确认由谁负责。"
        )
    if request in {"acceptance", "owner_and_acceptance"}:
        sentences.append(facts["dispatch"])
    return {
        "answer": "".join(sentences),
        "source_ids": [alert["assignment_source_id"]],
        "follow_up": None,
    }


def clarification_answer(intent):
    return {
        "answer": "我还不确定你想确认哪件事。",
        "source_ids": [],
        "follow_up": intent["clarification"],
    }
