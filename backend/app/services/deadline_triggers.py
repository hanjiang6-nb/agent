"""Evaluate task deadlines against the database clock, including when no business row changes."""

from datetime import datetime, timedelta, timezone

from sqlalchemy import Numeric, case, cast, func, select

from app.models.task_sync import ProjectTask, TaskSyncState
from app.repositories.analysis_reviews import digest


PROJECT_TIME = timezone(timedelta(hours=8))
CLOSED = {"已完成", "已取消", "已关闭", "已归档"}
# Leave room for Shanghai time conversion and both adjacent-day milestones.
LAST_TIMESTAMP_MS = int(datetime(9999, 12, 28, tzinfo=timezone.utc).timestamp()) * 1000
PHASE_LABELS = {
    "deadline_approaching": "截止前提醒",
    "deadline_due": "截止节点提醒",
    "deadline_overdue": "逾期跟进",
}
POLICY_DESCRIPTION = (
    "带时刻的任务在截止前 24 小时、截止时、超期 24 小时分别提醒一次。"
    "仅填日期时，按北京时间在前一天、当天、次日的 09:00 提醒。"
    "服务恢复时只补当前阶段。已完成、已取消或没有截止日期的任务不触发。"
)


def deadline_item(record_id, fields, chat, now, *, mode):
    raw = fields.get("截止日期")
    if (
        fields.get("来源群ID") != chat or fields.get("状态") in CLOSED
        or mode not in {"date", "datetime"} or isinstance(raw, bool)
        or not isinstance(raw, (float, int)) or not 1 <= raw <= LAST_TIMESTAMP_MS
    ):
        return None
    due = datetime.fromtimestamp(raw / 1000, PROJECT_TIME)
    date_only = mode == "date"
    milestone = due.replace(hour=9, minute=0, second=0, microsecond=0) if date_only else due
    day = timedelta(days=1)
    if now >= milestone + day:
        kind, fired_at = "deadline_overdue", milestone + day
        summary = "截止时间已过，任务表仍未标记完成。"
        question = "需要跟进谁，或调整截止日期吗？"
    elif now >= milestone:
        kind, fired_at = "deadline_due", milestone
        summary = "已到这项任务的截止提醒节点。"
        question = "目前进展如何，有阻塞需要协调吗？"
    elif now >= milestone - day:
        kind, fired_at = "deadline_approaching", milestone - day
        summary = "这项任务已进入截止前的提醒窗口。"
        question = "能按期交付吗，需要谁协助？"
    else:
        return None

    formatted = due.strftime("%Y-%m-%d" if date_only else "%Y-%m-%d %H:%M")
    return {
        "attention_id": "deadline:" + record_id,
        "project_chat_id": chat,
        "task_code": fields.get("任务编号"),
        "title": fields.get("任务名称") or "未命名任务",
        "kind": kind,
        "priority": "high" if kind == "deadline_overdue" else "medium",
        "summary": f"{summary}登记的截止时间为 {formatted}。",
        "evidence": [{"source": "task", "id": record_id, "label": "截止日期", "quote": formatted}],
        "questions": [question],
        # Changes to unrelated columns must never repeat an already sent milestone.
        "evidence_version": int(digest([milestone.isoformat(), mode, kind])[:12], 16),
        "updated_at": fired_at.isoformat(),
    }


def current_deadlines(session, scope, chat, *, record_id=None):
    now = session.scalar(select(func.now()))
    sync = session.get(TaskSyncState, scope)
    if not sync or sync.error_code or not sync.last_success_at or now - sync.last_success_at > timedelta(seconds=90):
        return []
    query = select(ProjectTask).where(
        ProjectTask.scope == scope, ProjectTask.deleted.is_(False), ProjectTask.missing_scans == 0,
        ProjectTask.fields["来源群ID"].as_string() == chat,
        ProjectTask.fields["截止日期"].as_string().is_not(None),
    )
    if record_id is not None:
        query = query.where(ProjectTask.record_id == record_id)
    return [
        item for task in session.scalars(query)
        if (item := deadline_item(task.record_id, task.fields, chat, now, mode=sync.deadline_mode))
    ]


def deadline_coverage(session, scope, chats):
    """Explain when a clock trigger can actually fire for each authorized project."""
    state = session.get(TaskSyncState, scope)
    now = session.scalar(select(func.now()))
    fresh = bool(state and state.last_success_at and not state.error_code
                 and now - state.last_success_at <= timedelta(seconds=90))
    group = ProjectTask.fields["来源群ID"].as_string()
    status = ProjectTask.fields["状态"].as_string()
    due = ProjectTask.fields["截止日期"]
    valid_due = case(
        (func.jsonb_typeof(due) == "number", cast(due.as_string(), Numeric).between(1, LAST_TIMESTAMP_MS)),
        else_=False,
    )
    counts = session.execute(
        select(group, func.count(), func.count().filter(valid_due))
        .where(ProjectTask.scope == scope, ProjectTask.deleted.is_(False), ProjectTask.missing_scans == 0,
               group.in_(chats), func.coalesce(status, "").not_in(sorted(CLOSED)))
        .group_by(group)
    )
    result = {chat: {"current": fresh, "mode": state.deadline_mode if state else "unknown",
                     "open_tasks": 0, "with_deadline": 0} for chat in chats}
    for chat, open_tasks, with_deadline in counts:
        result[chat].update(open_tasks=open_tasks, with_deadline=with_deadline)
    return result
