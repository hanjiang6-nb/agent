"""Bind a requested Feishu reminder to the current user's words and a verified task."""

import asyncio
import re
import unicodedata
from typing import Literal
from uuid import UUID

from pydantic import Field

from app.agent.topic_contracts import StrictModel
from app.services.project_board import BoardProblem
from app.tools.base import ToolSpec

NAME = "request_task_reminder"


class ReminderDecision(StrictModel):
    requested: bool = Field(description="当前用户明确委托助理现在实际催办，或正在回答助理刚才的催办对象澄清时为 true。询问、建议、引用、例子、否定、条件和未授权的角色一律不执行。")
    task_quote: str | None = Field(max_length=180, description="逐字摘录当前来信中的具体任务名称、任务号或清单序号；承接上一轮时为 null。不要从资料或你的回答摘抄。")
    target_role: Literal["owner", "development", "testing", "unspecified_person"] = Field(description="用户要催任务负责人、项目开发、测试或另一个具体人。未指定接收人时选 owner。任务名中的角色不能当作催办对象。")


class ReminderArguments(StrictModel):
    record_id: str = Field(min_length=1, max_length=200, description="从 get_project_context 返回的 reminder_target 原样复制已核验的表格记录。")


# These checks only restrict the model's authority. They cannot select a recipient or
# authorize a reminder on their own. Quoted project evidence never reaches this gate.
VERB = r"(?:催(?:促|办)?|崔|提醒|敦促|督促)"
MENTION = re.compile(VERB)
INSTRUCTION = re.compile(
    rf"(?:请|麻烦|帮我|帮忙|替我|劳烦|帮我们|替我们|给我|帮|再|直接|现在|务必|记得|能不能帮我|可以帮我|能否帮我)\s*.{{0,30}}?{VERB}"
    rf"|^\s*(?:(?:那|然后|再|你)[，,\s]*)?{VERB}"
    rf"|{VERB}(?:一?下|一催|一崔|一声|一遍|一下子)"
)
NON_ACTION = re.compile(
    r"不要|别.{0,5}(?:催|崔|提醒|发)|不用|不必|暂不|暂缓|先不|取消|别再|别真|无需|不许|不需要"
    r"|能不能不|可以不|能否不|不催|不发|不提醒|如果|假[如设]|假装|假使|举例|例如|示例|打比方"
    r"|[“「『\"‘《][^”」』\n]*?(?:催|崔|提醒|敦促|督促)|(?:他说|她说|别人说|上面说|有人说|要求我|让我|原话是|写着|写的是|翻译|改写|草稿|拟一|怎么说|写[一条个段份封]*催)"
    r"|如何|怎么(?:去|样|才能)?(?:催|崔|提醒)|怎样|是否(?:要|需要|应该|已经)|该不该|要不要|有必要|什么时候|建议.{0,12}(?:催|提醒)"
    r"|(?:催|崔|提醒)(?:过|了吗|了没|过没|了谁)|(?:催|崔|提醒).{0,6}(?:了吗|了没|过吗|过没|过谁)"
    r"|以后|明天|下周|过[一两几\d]+[天时分]|等.{1,12}(?:再催|再提醒)|仅测试|模拟|只.{0,4}(?:测试|展示|演示|看看)"
)
ORDINAL = re.compile(r"第\s*([0-9一二两三四五六七八九十百]+)\s*(?:[个项条件号]|(?=\s|[，,。]|$))")
LINE_NUMBER = re.compile(r"^\s*(?:[-*]\s+)?(?:\*\*)?(\d{1,3})\s*[.、)）．]\s*(.+)$")
ROLE_WORDS = {"development": ("开发", "研发"), "testing": ("测试", "测验", "QA", "qa")}
IMPLICIT_SUBJECT = re.compile(
    r"^(?:(?:刚才|上次|刚刚|上面|前面|上一轮)(?:说的|提到的|的)?|(?:这|那)(?:一)?(?:个|项|条|件)?(?:任务|项目|事)?(?:的)?|它|他|她|负责人|项目(?:的)?开发|项目(?:的)?测试|开发|研发|测试|QA)+$", re.I
)
ROLE_FOLLOWUP = re.compile(
    rf"^\s*(?:(?:那|请|再|麻烦|你|帮忙|帮我|替我|直接|现在|能不能|可以|也)[，,\s]*)*{VERB}"
    r"(?:一下|下|一催|一声)?\s*(?:(?:这个|这项|那个|那项)?(?:任务|项目)(?:的)?)?"
    r"(?:开发|研发|测试|QA|负责人|他|她|对方)?(?:同学|同事|人员)?(?:汇报进度|跟进一下)?[？?!！。\s]*$", re.I
)


def normalize(value):
    return "".join(c for c in unicodedata.normalize("NFKC", value).casefold() if c.isalnum())


def number(value):
    if value.isdigit():
        return int(value)
    units = "零一二三四五六七八九"
    value = value.replace("两", "二")
    if value in units and len(value) == 1:
        return units.index(value)
    left, sep, right = value.partition("十")
    if sep and left in units and right in units and len(left) <= 1 and len(right) <= 1:
        return (units.index(left) if left else 1) * 10 + (units.index(right) if right else 0)
    return None


def previous_answer(context):
    history = context.get("history") or []
    return (history[-1].get("answer") or {}) if history else {}


def is_candidate(goal, context):
    if not context.get("reminder_request") or NON_ACTION.search(goal):
        return False
    if MENTION.search(goal):
        return bool(INSTRUCTION.search(goal))
    # A bare task name/role can complete our outstanding action. An unrelated new
    # question starts an ordinary turn, even if it happens to mention that same task.
    pending = previous_answer(context).get("pending_task_reminder")
    return bool(pending and not re.search(r"[?？]|谁|多少|什么|为什么|怎么|吗|呢|是否|如何", goal))


def task_rows(context):
    return {key[6:]: source["fields"] for key, source in context["sources"].items()
            if key.startswith("table:") and source.get("fields")}


def named_rows(text, rows, quote=None):
    named = set()
    for rid, fields in rows.items():
        code, title = fields.get("任务编号") or "", fields.get("任务名称") or ""
        if title and normalize(title) in normalize(text):
            named.add(rid)
        if code and re.search(r"(?<![\w-])" + re.escape(code) + r"(?![\w-])", text, re.I | re.ASCII):
            named.add(rid)
    if not named and quote and quote in text and len(normalize(quote)) >= 3:
        named = {rid for rid, fields in rows.items() if normalize(quote) in normalize(fields.get("任务名称") or "")}
    return named


def target_record(goal, context, quote):
    rows = task_rows(context)
    # A model may copy the previous subject into task_quote in an elliptical
    # command. For a role-only command, the verified dialogue supplies the target.
    if ROLE_FOLLOWUP.fullmatch(goal) or (quote and IMPLICIT_SUBJECT.fullmatch(quote)):
        quote = None
    prior = previous_answer(context)
    cited = {key[6:] for key in prior.get("source_ids", []) if key.startswith("table:") and key[6:] in rows}
    named = named_rows(goal, rows, quote)
    indices = ORDINAL.findall(goal)
    if indices:
        if len(indices) != 1:
            return None
        index = number(indices[0])
        lines = [m[2] for line in prior.get("answer", "").splitlines() if (m := LINE_NUMBER.match(line)) and int(m[1]) == index]
        if len(lines) != 1:
            return None
        displayed = named_rows(lines[0], {rid: rows[rid] for rid in cited})
        return next(iter(displayed)) if len(displayed) == 1 and (not named or named == displayed) else None
    if named:
        return next(iter(named)) if len(named) == 1 else None
    # Never silently substitute an old task for an unrecognized explicit task or code.
    if quote or re.search(r"(?i)\b(?:agent|oral)-[a-z0-9]", goal, re.ASCII):
        return None
    if not ROLE_FOLLOWUP.fullmatch(goal) and not re.search(
        r"(?:这|那)(?:个|项|条|件)(?:任务|项目|事)|上(?:一轮|面)那(?:个|项)|刚才(?:那|说的|提到的)",
        goal,
    ):
        return None
    if prior.get("action_tool") == NAME:
        return next(iter(cited)) if len(cited) == 1 else None
    alert = context.get("alert_context") or {}
    if not alert and (selected := context.get("previously_selected_reminder")):
        alert = next((a for a in context.get("recent_reminders", []) if a["alert_id"] == selected["alert_id"]), {})
    if alert.get("task_code") and alert.get("state") != "unavailable":
        matches = {rid for rid, f in rows.items() if f.get("任务编号") == alert["task_code"]}
        return next(iter(matches)) if len(matches) == 1 else None
    return next(iter(cited)) if len(cited) == 1 else None


def reminder_plan(payload, goal, context):
    if not payload.requested or not is_candidate(goal, context):
        return {"requested": False}
    prior = previous_answer(context).get("pending_task_reminder") or {}
    role = payload.target_role
    record_id = target_record(goal, context, payload.task_quote)
    if prior and not MENTION.search(goal):
        if prior.get("record_id") and prior["record_id"] in task_rows(context):
            record_id = prior["record_id"]
        elif not named_rows(goal, task_rows(context), payload.task_quote) and not ORDINAL.search(goal):
            return {"requested": False}
    fields = task_rows(context).get(record_id, {})
    recipient_clause = goal.replace(fields.get("任务名称") or "\0", "")
    mentioned = [key for key, words in ROLE_WORDS.items() if any(word in recipient_clause for word in words)]
    if prior and not MENTION.search(goal) and not mentioned and role == "owner":
        role = prior["target_role"]
    elif len(mentioned) == 1 and role in ("testing", "development") and role not in mentioned:
        role = "unspecified_person"
    elif role in ROLE_WORDS and role not in mentioned:
        role = "unspecified_person"
    if (len(mentioned) > 1 and re.search(r"都|一起|和|以及|、|分别", recipient_clause)
            or role == "unspecified_person"):
        return {"requested": True, "clarify": "你要催这项任务的负责人、项目开发，还是项目测试？", "target_role": "owner",
                "pending_record_id": record_id}
    if mentioned and role == "owner" and re.search(r"(?:催|崔|提醒)(?:一?下|一催|一声)?\s*(?:项目的?|我们的?)?(?:开发|研发|测试|QA)\s*[。！!？?]*$", recipient_clause, re.I):
        role = mentioned[0]
    if not record_id:
        return {"requested": True, "clarify": "你想催哪一项任务？可以告诉我任务名称或编号。", "target_role": role}
    result = {"requested": True, "record_id": record_id, "task_title": fields.get("任务名称"), "target_role": role}
    if context.get("history") and (prior or ORDINAL.search(goal) or
            (not named_rows(goal, task_rows(context), payload.task_quote) and not context.get("alert_context"))):
        result["history_request_id"] = context["history"][-1]["request_id"]
    return result


def reminder_tool(context, plan, record, lease):
    async def invoke(args):
        selected = plan() or {}
        if not selected.get("requested") or not selected.get("record_id") or args.record_id != selected["record_id"]:
            return {"ok": False, "error": {"code": "UNVERIFIED_REMINDER_TARGET", "message": "当前来信与任务来源不能授权这项催办。"}}
        from app.services.task_nudges import request_task_nudge
        from sqlalchemy.exc import SQLAlchemyError
        try:
            result = await asyncio.to_thread(
                request_task_nudge, chat_id=context["chat_id"], actor=context["actor"],
                record_id=args.record_id, request_id=UUID(context["reminder_request"]["request_id"]),
                session_id=UUID(context["session_id"]), target_role=selected["target_role"],
                expected_observation=context["reminder_request"].get("source_observation"),
                history_request_id=selected.get("history_request_id"),
                execution_lease=lease,
            )
        except BoardProblem as exc:
            result = {"status": "blocked", "message": str(exc.message), "record_id": args.record_id, "task_title": selected.get("task_title")}
        except SQLAlchemyError:
            result = {"status": "needs_confirmation", "message": "暂时无法核对这次催办的登记结果，需查验后再处理。", "record_id": args.record_id, "task_title": selected.get("task_title")}
        value = {"ok": True, "result": result}
        record.append({"name": NAME, "result": value})
        return value

    return ToolSpec(NAME, "向已核验角色发起本次任务的飞书催办；身份和接收方由服务端核验，只传已核验的 record_id。答复须引用真实操作结果。", ReminderArguments, invoke)
