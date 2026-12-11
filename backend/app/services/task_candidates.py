"""同项目大任务表按当前问题检索；最终关联仍需模型提供群聊与表格证据。"""

import re

from sqlalchemy import and_, case, func, select

from app.models.task_sync import ProjectTask


def select_task_candidates(session, scope, chat_id, *, texts=(), linked_ids=(), limit=100):
    base = select(ProjectTask).where(
        ProjectTask.scope == scope, ProjectTask.deleted.is_(False),
        ProjectTask.fields["来源群ID"].as_string() == chat_id,
    )
    sample = session.scalars(base.order_by(ProjectTask.record_id).limit(limit + 1)).all()
    if len(sample) <= limit:
        return sample, False
    discussion = "\n".join(t for t in texts if t).casefold()
    codes = set(re.findall(r"[a-z0-9]+(?:[-_][a-z0-9]+)*", discussion))
    code = func.lower(ProjectTask.fields["任务编号"].as_string())
    title = func.lower(ProjectTask.fields["任务名称"].as_string())
    priority = case(
        (code.in_(codes), 0),
        (ProjectTask.record_id.in_(set(linked_ids)), 1),
        (and_(func.length(title) > 1, func.strpos(discussion, title) > 0), 2),
        (and_(func.length(code) > 1, func.strpos(discussion, code) > 0), 3),
        else_=4,
    )
    ranked = base.order_by(priority, ProjectTask.changed_at.desc().nulls_last(), ProjectTask.record_id)
    return session.scalars(ranked.limit(limit)).all(), True
