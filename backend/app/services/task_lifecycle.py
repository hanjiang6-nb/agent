"""任务状态机：模型提供有出处的提议，人工决定验收，写表沿用持久化同步账本。"""

from copy import deepcopy
from datetime import date, datetime, time, timedelta, timezone
from typing import Literal
from uuid import UUID, uuid4, uuid5, NAMESPACE_URL

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select

from app.db.session import SessionLocal
from app.models.task_workflow import TaskWorkflow, TaskDecision
from app.models.topic import ConversationTopic, OralTask
from app.models.task_sync import ProjectTask
from app.repositories.analysis_reviews import digest
from app.services.project_board import BoardProblem
from app.services.task_evidence import require_current_task_evidence

TZ = timezone(timedelta(hours=8))
GOAL_ISSUE = "任务目标出现新解释，请核对是否仍为同一项工作"
PROGRESS_ISSUES = {
    "群里提出取消，需确认",
    "群里的任务进展不明确，需确认",
    "表格改变了待验收任务的状态，请确认进展",
}
LABELS = {
    "needs_confirmation": "待确认",
    "planned": "待开始",
    "in_progress": "进行中",
    "blocked": "受阻",
    "awaiting_acceptance": "待验收",
    "completed": "已完成",
    "cancelled": "已取消",
}
ACTIONS = {
    "confirm_new_record": "已核对完整任务表，确认新建",
    "confirm_goal": "确认是同一项任务",
    "confirm_assignment": "确认负责人",
    "update_plan": "补全 / 调整计划",
    "confirm_progress": "确认进展",
    "submit_completion": "提交完成",
    "accept": "验收通过",
    "return": "验收退回",
    "cancel": "取消任务",
    "reopen": "重新打开",
    "table_update": "飞书表格变更",
    "resolve_table": "冲突处理中采用表格事实",
}


def accept_table_resolution(session, oral, fields, reason):
    """选择保留表格时同步业务投影；表格报告完成仍不能替代验收。"""
    row = session.get(TaskWorkflow, oral.id)
    if not row:
        return
    before = snapshot(row)
    data = deepcopy(row.data)
    data["owner"] = fields.get("负责人") or None
    due = fields.get("截止日期")
    data["due_date"] = (
        datetime.fromtimestamp(due / 1000, TZ).date().isoformat() if due else None
    )
    data["confirmed_fields"] = ["owner", "due_date"]
    data["issues"] = [i for i in data.get("issues", []) if "任务目标" in i]
    status = fields.get("状态")
    row.state = {
        "待开始": "planned",
        "进行中": "in_progress",
        "受阻": "blocked",
        "待验收": "awaiting_acceptance",
        "已完成": "awaiting_acceptance",
        "已取消": "cancelled",
    }.get(status, "needs_confirmation")
    if before["state"] == "completed" and status == "已完成":
        row.state = "completed"
    if row.state == "awaiting_acceptance" and not data.get("completion"):
        data["completion"] = fields.get("说明") or None
    row.data, row.revision, row.updated_at = (
        data,
        row.revision + 1,
        datetime.now(timezone.utc),
    )
    session.add(
        TaskDecision(
            task_id=oral.id,
            request_id=uuid4(),
            request_hash=digest({"fields": fields, "reason": reason}),
            revision=row.revision,
            action="resolve_table",
            actor="local_operator",
            reason=reason,
            before=before,
            after=snapshot(row),
        )
    )


def apply_table_change(session, change):
    """仅消费已排除本系统写回回声的变化。外部报完成同样先进入待验收。"""
    if not change.after:
        return
    oral = session.scalar(
        select(OralTask)
        .where(
            OralTask.scope == change.scope,
            OralTask.remote_record_id == change.record_id,
        )
        .with_for_update()
    )
    if not oral or not oral.active:
        return
    row = reconcile(session, oral)
    event_id = uuid5(NAMESPACE_URL, str(oral.id) + "/table/" + str(change.version))
    if session.get(TaskDecision, (oral.id, event_id)):
        return
    before = snapshot(row)
    data = deepcopy(row.data)
    for field, key in (("负责人", "owner"), ("截止日期", "due_date")):
        if field not in change.changed_fields:
            continue
        value = change.after.get(field) or None
        if key == "due_date" and value is not None:
            value = datetime.fromtimestamp(value / 1000, TZ).date().isoformat()
        old_value = (change.before or {}).get(field)
        if key == "due_date" and old_value:
            old_value = datetime.fromtimestamp(old_value / 1000, TZ).date().isoformat()
        if data.get(key) not in (old_value or None, value):
            data["issues"].append("表格和工作台同时修改了" + field + "，请核对计划")
        else:
            data[key] = value
            data["confirmed_fields"] = list(
                set(data.get("confirmed_fields", [])) | {key}
            )
    if "状态" in change.changed_fields:
        incoming = {
            "待开始": "planned",
            "进行中": "in_progress",
            "受阻": "blocked",
            "待验收": "awaiting_acceptance",
            "已完成": "awaiting_acceptance",
        }.get(change.after.get("状态"))
        if incoming and row.state not in ("completed", "cancelled"):
            if row.state == "awaiting_acceptance" and incoming != "awaiting_acceptance":
                data["issues"].append("表格改变了待验收任务的状态，请确认进展")
            else:
                row.state = incoming
                if incoming == "awaiting_acceptance":
                    data["completion"] = change.after.get("说明") or None
        elif change.after.get("状态") != LABELS.get(row.state):
            data["issues"].append("表格改变了关闭状态，请确认取消或重新打开")
    data["issues"] = list(dict.fromkeys(data["issues"]))
    data["last_table_version"] = change.version
    row.data, row.revision, row.updated_at = (
        data,
        row.revision + 1,
        datetime.now(timezone.utc),
    )
    session.add(
        TaskDecision(
            task_id=oral.id,
            request_id=event_id,
            request_hash=digest(change.after),
            revision=row.revision,
            action="table_update",
            actor="feishu_table",
            reason="来自飞书任务表的外部变更，记录版本 " + str(change.version),
            before=before,
            after=snapshot(row),
        )
    )


def snapshot(row):
    return {"revision": row.revision, "state": row.state, **deepcopy(row.data)}


def proposal(fields):
    return {
        k: deepcopy(fields.get(k))
        for k in (
            "goal",
            "reported_status",
            "status_evidence",
            "assignee",
            "due_date",
            "completion",
            "delegation",
        )
    }


def reconcile(session, oral):
    """调用方先锁定 OralTask；模型重复解释不撤销人工决定，新的矛盾提议停在待确认。"""
    proposed = proposal(oral.fields)
    fingerprint = digest(proposed)
    row = session.get(TaskWorkflow, oral.id)
    if row and row.data.get("lifecycle_policy_version") == 2:
        if row.proposal_hash == fingerprint:
            return row
        if row.data.get("source_hash") == oral.chat_source_hash:
            # 同一批消息被重新解释时，只核对变化的目标，保留人工执行决定。
            data = deepcopy(row.data)
            if data["proposal"].get("goal") != proposed.get("goal"):
                data["proposal"]["goal"] = proposed["goal"]
                if GOAL_ISSUE not in data["issues"]:
                    data["issues"].append(GOAL_ISSUE)
                row.data, row.proposal_hash = data, fingerprint
                row.revision += 1
                row.updated_at = datetime.now(timezone.utc)
                session.flush()
            return row
    if row is None:
        row = TaskWorkflow(
            task_id=oral.id,
            revision=0,
            state="needs_confirmation",
            data={
                "owner": None,
                "due_date": None,
                "completion": None,
                "issues": [],
                "confirmed_fields": [],
                "proposal": {},
            },
            proposal_hash="",
        )
        session.add(row)
    data = deepcopy(row.data)
    old = data.get("proposal", {})
    issues = list(data.get("issues", []))
    assignment = proposed.get("delegation")
    if (
        assignment
        and not proposed.get("assignee")
        and assignment.get("status") != "ready"
        and data.get("owner")
        and "owner" not in data.get("confirmed_fields", [])
    ):
        issues.append(
            "现有负责人在本轮理解中缺少明确的单次指派依据；保留原负责人，请确认指派范围"
        )
    if (
        assignment
        and assignment.get("status") == "ready"
        and not proposed.get("assignee")
    ):
        person = assignment["person"]
        if (
            "owner" in data.get("confirmed_fields", [])
            and data.get("owner") != person["name"]
        ):
            issues.append("职责分派与人工确认的负责人不一致，请核对计划")
        elif row.state not in ("completed", "cancelled"):
            data["owner"] = person["name"]
            data["owner_id"] = person["id"]
    for source, target in (("assignee", "owner"), ("due_date", "due_date")):
        fact = proposed.get(source)
        if fact and fact != old.get(source):
            value = fact["value"]
            if (
                source == "assignee"
                and assignment
                and assignment.get("status") == "ready"
            ):
                value = assignment["person"]["name"]
                data["owner_id"] = assignment["person"]["id"]
            if target in data.get("confirmed_fields", []) and data.get(target) != value:
                issues.append(
                    "新的群消息与已确认的"
                    + ("负责人" if target == "owner" else "截止日期")
                    + "不一致，请核对计划"
                )
            else:
                data[target] = value
    status = proposed.get("reported_status")
    progress_changed = (
        status,
        proposed.get("status_evidence"),
        proposed.get("completion"),
    ) != (old.get("reported_status"), old.get("status_evidence"), old.get("completion"))
    if old.get("goal") and old["goal"] != proposed.get("goal"):
        issues.append(GOAL_ISSUE)
    if progress_changed:
        if row.state in ("completed", "cancelled"):
            if status not in (
                "completed" if row.state == "completed" else "cancelled",
            ):
                issues.append("已关闭任务出现新的进展，请确认是否重新打开")
        elif status == "completed":
            row.state = "awaiting_acceptance"
            data["completion"] = (
                proposed.get("completion") or proposed.get("status_evidence") or {}
            ).get("value") or (proposed.get("status_evidence") or {}).get("quote")
        elif status in ("cancelled", "unclear"):
            issues.append(
                "群里提出取消，需确认"
                if status == "cancelled"
                else "群里的任务进展不明确，需确认"
            )
        else:
            row.state = {
                "announced": "planned",
                "in_progress": "in_progress",
                "testing": "in_progress",
            }.get(status, "needs_confirmation")
    data["issues"] = list(dict.fromkeys(issues))
    data["proposal"] = proposed
    data["source_hash"] = oral.chat_source_hash
    data["lifecycle_policy_version"] = 2
    row.data, row.proposal_hash = data, fingerprint
    row.revision += 1
    row.updated_at = datetime.now(timezone.utc)
    session.flush()
    return row


def projection(oral, row):
    """只投影可确认的事实。缺失不是空值更新，未知进展不能写成待开始。"""
    fields = deepcopy(oral.desired_fields)
    fields.pop("状态", None)
    if row.state != "needs_confirmation":
        fields["状态"] = LABELS[row.state]
    if row.data.get("owner"):
        fields["负责人"] = row.data["owner"]
    if row.data.get("due_date"):
        deadline = date.fromisoformat(row.data["due_date"])
        fields["截止日期"] = int(
            datetime.combine(deadline, time.min, TZ).timestamp() * 1000
        )
    confirmed_goal = row.data.get("confirmed_goal")
    fields["说明"] = (
        fields.get("说明", "")
        + ("\n经人工确认的任务目标：" + confirmed_goal if confirmed_goal else "")
        + "\n\n任务跟进："
        + LABELS[row.state]
        + "\n负责人："
        + (row.data.get("owner") or "待明确")
        + "\n截止日期："
        + (row.data.get("due_date") or "待明确")
        + "\n交付结果："
        + (row.data.get("completion") or "尚未提交")
    )[:18000]
    return fields


def needs_catalog_review(oral, row):
    key = oral.fields.get("catalog_review")
    return bool(key and not oral.remote_record_id and row and row.data.get("confirmed_catalog") != key)


def review_blocks_sync(oral, row):
    # synced 记录上一次已核验的写入；后续发生的业务争议仍会挡住下一次写入。
    return bool(
        row and (row.data.get("issues") or needs_catalog_review(oral, row)) and oral.active
        and oral.sync_state in ("pending", "synced") and not oral.pending_key
    )


def goal_evidence(session, oral, current):
    topic = session.get(ConversationTopic, oral.topic_id)
    if (
        not topic or not topic.active or topic.scope != oral.scope
        or topic.chat_id != oral.chat_id or topic.current_run_id != oral.current_run_id
    ):
        return []
    messages = {
        m["message_id"]: m["text"] for m in current["messages"] if not m.get("deleted")
    }
    evidence = []
    for item in topic.payload.get("contributions", []):
        quote = item.get("quote")
        if quote and quote in messages.get(item.get("message_id"), ""):
            evidence.append({"quote": quote, "role": item["role"]})
    return evidence


def view(row, oral, remote=None):
    state = snapshot(row)
    goal_review = None
    if GOAL_ISSUE in state.get("issues", []):
        goal_review = {
            "proposed_goal": state["proposal"].get("goal"),
            "registered_title": remote.fields.get("任务名称") if remote else None,
            "previously_confirmed": state.get("confirmed_goal"),
            "evidence": [],
        }
    gaps = []
    if not state.get("owner"):
        gaps.append("负责人未明确")
    if not state.get("due_date"):
        gaps.append("截止日期未明确")
    overdue = bool(
        state.get("due_date")
        and date.fromisoformat(state["due_date"]) < datetime.now(TZ).date()
        and row.state not in ("completed", "cancelled")
    )
    actions = (
        ["reopen"]
        if row.state in ("completed", "cancelled")
        else ["confirm_assignment", "update_plan", "confirm_progress", "cancel"]
    )
    if row.state == "awaiting_acceptance":
        actions += ["accept", "return"]
    elif row.state not in ("completed", "cancelled"):
        actions += ["submit_completion"]
    if state.get("issues"):
        actions = [a for a in actions if a not in ("accept", "return", "submit_completion")]
    if goal_review:
        actions = ["confirm_goal"] + [a for a in actions if a not in ("cancel", "reopen")]
    catalog_review = needs_catalog_review(oral, row)
    if catalog_review and not state.get("issues") and row.state not in ("completed", "cancelled"):
        actions.insert(0, "confirm_new_record")
    if (
        not oral.active
        or oral.pending_key
        or oral.sync_state in ("conflict", "needs_confirmation", "remote_deleted")
    ):
        actions = []
    if not actions:
        next_action = "先处理同步异常"
    elif goal_review:
        next_action = "请对照群内原话，核实本轮解释是否属于这项任务"
    elif state.get("issues"):
        next_action = "核对新的群消息"
    elif catalog_review:
        next_action = "请在完整飞书任务表中核对是否已有这项工作"
    elif row.state in ("completed", "cancelled"):
        next_action = "任务已关闭，可查阅处理记录"
    elif gaps:
        next_action = "补全负责人和期限"
    elif row.state == "awaiting_acceptance":
        next_action = "核验交付结果，选择通过或退回"
    elif overdue:
        next_action = "已逾期，需要跟进进展或调整计划"
    else:
        next_action = "继续执行，完成后提交交付结果"
    return {
        **state,
        "confirmed_goal": state.get("confirmed_goal"),
        "goal_review": goal_review,
        "catalog_review": oral.fields.get("catalog_review") if catalog_review else None,
        "sync_blocked_by_review": review_blocks_sync(oral, row),
        "delegation": deepcopy(oral.fields.get("delegation")),
        "publication_pending": bool(
            not oral.remote_record_id
            and oral.fields.get("delegation", {}).get("status") != "ready"
            and not state.get("publication_confirmed")
        ),
        "label": LABELS[row.state],
        "gaps": gaps,
        "overdue": overdue,
        "actions": actions,
        "action_labels": ACTIONS,
        "source_hash": oral.chat_source_hash,
        "table_version": remote.version if remote else None,
        "next_action": next_action,
    }


class DecisionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    request_id: UUID
    expected_revision: int = Field(ge=1)
    source_hash: str = Field(pattern="^[a-f0-9]{64}$")
    table_version: int | None = None
    action: Literal[
        "confirm_new_record",
        "confirm_goal",
        "confirm_assignment",
        "update_plan",
        "confirm_progress",
        "submit_completion",
        "accept",
        "return",
        "cancel",
        "reopen",
    ]
    reason: str = Field(min_length=5, max_length=1000)
    owner: str | None = Field(default=None, min_length=1, max_length=100)
    due_date: str | None = None
    progress: Literal["planned", "in_progress", "blocked"] | None = None
    completion: str | None = Field(default=None, min_length=5, max_length=2000)
    goal: str | None = Field(default=None, min_length=1, max_length=500)
    catalog_hash: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")

    @field_validator("due_date")
    @classmethod
    def valid_date(cls, value):
        if value is not None and date.fromisoformat(value).isoformat() != value:
            raise ValueError("日期须为 YYYY-MM-DD")
        return value

    @model_validator(mode="after")
    def action_fields(self):
        allowed = {
            "confirm_new_record": {"catalog_hash"},
            "confirm_goal": {"goal"},
            "confirm_assignment": {"owner"},
            "update_plan": {"owner", "due_date"},
            "confirm_progress": {"progress"},
            "submit_completion": {"completion"},
        }.get(self.action, set())
        supplied = {
            key
            for key in ("owner", "due_date", "progress", "completion", "goal", "catalog_hash")
            if getattr(self, key) is not None
        }
        if supplied - allowed:
            raise ValueError("当前操作包含无关的任务字段")
        if self.action == "confirm_goal" and not self.goal:
            raise ValueError("请提交当前核实的完整目标")
        if self.action == "confirm_new_record" and not self.catalog_hash:
            raise ValueError("请提交当前核对的候选版本")
        return self


def decide(identifier, payload, *, session_factory=SessionLocal):
    from app.repositories.project_analyses import config_scope

    settings, scope = config_scope()
    with session_factory.begin() as session:
        oral = session.get(OralTask, identifier, with_for_update=True)
        if (
            not oral
            or oral.scope != scope
            or oral.chat_id not in settings.allowed_chat_ids
        ):
            raise BoardProblem(404, "TASK_NOT_FOUND", "任务不存在或不在授权范围")
        # 保留旧版请求的摘要，部署前提交过的同一请求仍能安全重试。
        request_body = payload.model_dump(mode="json")
        if payload.goal is None:
            request_body.pop("goal")
        if payload.catalog_hash is None:
            request_body.pop("catalog_hash")
        request_hash = digest(request_body)
        prior = session.get(TaskDecision, (identifier, payload.request_id))
        if prior:
            if prior.request_hash != request_hash:
                raise BoardProblem(
                    409, "IDEMPOTENCY_CONFLICT", "同一请求标识不能用于不同决定"
                )
            return {
                "reused": True,
                "decision": prior.after,
                "sync_state": oral.sync_state,
            }
        require_current_task_evidence(session, oral, settings)
        row = reconcile(session, oral)
        remote = (
            session.get(ProjectTask, (scope, oral.remote_record_id))
            if oral.remote_record_id
            else None
        )
        if (
            row.revision != payload.expected_revision
            or oral.chat_source_hash != payload.source_hash
            or (remote.version if remote else None) != payload.table_version
        ):
            raise BoardProblem(
                409, "TASK_CHANGED", "任务、来源或表格已经变化，请刷新后核对再提交"
            )
        if (
            not oral.active
            or oral.pending_key
            or oral.sync_state in ("conflict", "needs_confirmation", "remote_deleted")
        ):
            raise BoardProblem(
                409, "TASK_NOT_WRITABLE", "请先等待同步完成或处理同步异常"
            )
        before = snapshot(row)
        data = deepcopy(row.data)
        action = payload.action
        if row.state in ("completed", "cancelled") and action not in (
            "reopen", "confirm_goal"
        ):
            raise BoardProblem(409, "TASK_CLOSED", "已关闭的任务需先重新打开")
        if data.get("issues") and action not in (
            "confirm_goal",
            "confirm_assignment",
            "update_plan",
            "confirm_progress",
            "cancel",
            "reopen",
        ):
            raise BoardProblem(
                409, "EVIDENCE_CONFLICT", "新的群消息尚未核对，不能验收或提交完成"
            )
        if GOAL_ISSUE in data.get("issues", []) and action in ("cancel", "reopen"):
            raise BoardProblem(409, "EVIDENCE_CONFLICT", "请先核实要处理的是哪一项任务")
        if action == "confirm_new_record":
            from app.repositories.conversations import current_associations
            current_associations(session, oral.scope, oral.chat_id, settings)
            if not needs_catalog_review(oral, row) or payload.catalog_hash != oral.fields["catalog_review"]:
                raise BoardProblem(409, "CATALOG_CHANGED", "匹配范围或任务关联已变化，请刷新")
            data["confirmed_catalog"] = payload.catalog_hash
        elif action == "confirm_goal":
            if GOAL_ISSUE not in data.get("issues", []):
                raise BoardProblem(409, "GOAL_NOT_PENDING", "当前没有待核实的任务目标")
            if not (payload.goal == data["proposal"].get("goal") == oral.fields.get("goal")):
                raise BoardProblem(409, "GOAL_CHANGED", "目标与当前提议不一致，请刷新后重新核对")
            data["confirmed_goal"] = payload.goal
            data["issues"] = [i for i in data["issues"] if i != GOAL_ISSUE]
        elif action == "confirm_assignment":
            if not payload.owner:
                raise BoardProblem(422, "ASSIGNEE_REQUIRED", "请明确负责人")
            data.update(
                owner=payload.owner,
                publication_confirmed=True,
                confirmed_fields=sorted(
                    set(data.get("confirmed_fields", [])) | {"owner"}
                ),
            )
            data["issues"] = [i for i in data.get("issues", []) if "负责人" not in i]
        elif action == "update_plan":
            if not payload.owner or not payload.due_date:
                raise BoardProblem(422, "PLAN_REQUIRED", "请同时明确负责人和截止日期")
            data.update(
                owner=payload.owner,
                due_date=payload.due_date,
                confirmed_fields=["owner", "due_date"],
                publication_confirmed=True,
            )
            data["issues"] = [
                i
                for i in data.get("issues", [])
                if "负责人" not in i and "截止日期" not in i
            ]
        elif action == "confirm_progress":
            if not payload.progress:
                raise BoardProblem(422, "PROGRESS_REQUIRED", "请选择已核实的执行状态")
            row.state = payload.progress
            data["issues"] = [
                i for i in data.get("issues", []) if i not in PROGRESS_ISSUES
            ]
            data["completion"] = None
        elif action == "submit_completion":
            if row.state == "awaiting_acceptance":
                raise BoardProblem(409, "ALREADY_SUBMITTED", "该任务已在等待验收")
            if not payload.completion:
                raise BoardProblem(
                    422, "RESULT_REQUIRED", "请提供可核验的交付结果或产物地址"
                )
            row.state, data["completion"] = "awaiting_acceptance", payload.completion
        elif action in ("accept", "return"):
            if row.state != "awaiting_acceptance":
                raise BoardProblem(
                    409, "NOT_AWAITING_ACCEPTANCE", "任务尚未提交完成，不能验收"
                )
            if action == "accept" and (
                not data.get("owner")
                or not data.get("due_date")
                or not data.get("completion")
            ):
                raise BoardProblem(
                    422, "ACCEPTANCE_INCOMPLETE", "负责人、期限和交付结果齐全后才能验收"
                )
            row.state = "completed" if action == "accept" else "in_progress"
            if action == "return":
                data["completion"] = None
        elif action == "cancel":
            row.state, data["issues"] = "cancelled", []
        elif action == "reopen":
            if row.state not in ("completed", "cancelled"):
                raise BoardProblem(409, "NOT_CLOSED", "只有已关闭任务需要重新打开")
            row.state = "in_progress"
            data.update(completion=None, issues=[])
        row.data, row.revision, row.updated_at = (
            data,
            row.revision + 1,
            datetime.now(timezone.utc),
        )
        after = snapshot(row)
        session.add(
            TaskDecision(
                task_id=identifier,
                request_id=payload.request_id,
                request_hash=request_hash,
                revision=row.revision,
                action=action,
                actor="local_operator",
                reason=payload.reason,
                before=before,
                after=after,
            )
        )
        oral.sync_state = "pending"
        return {"reused": False, "decision": after, "sync_state": "pending"}


def list_workflows(*, session_factory=SessionLocal):
    from app.services.bot_dispatch import dispatch_view
    from app.repositories.project_analyses import config_scope

    settings, scope = config_scope()
    with session_factory() as session:
        rows = session.execute(
            select(OralTask, TaskWorkflow)
            .join(TaskWorkflow, TaskWorkflow.task_id == OralTask.id)
            .where(
                OralTask.scope == scope, OralTask.chat_id.in_(settings.allowed_chat_ids)
            )
            .order_by(OralTask.created_at)
        ).all()
        items = []
        for oral, row in rows:
            source_problem = None
            current = None
            try:
                current = require_current_task_evidence(session, oral, settings)
            except BoardProblem as exc:
                source_problem = exc.message
            remote = (
                session.get(ProjectTask, (scope, oral.remote_record_id))
                if oral.remote_record_id
                else None
            )
            history = session.scalars(
                select(TaskDecision)
                .where(TaskDecision.task_id == oral.id)
                .order_by(TaskDecision.revision.desc())
                .limit(30)
            ).all()
            workflow_view = view(row, oral, remote)
            if current and workflow_view["goal_review"]:
                workflow_view["goal_review"]["evidence"] = goal_evidence(session, oral, current)
            if source_problem:
                workflow_view["actions"] = []
                workflow_view["next_action"] = source_problem
            items.append(
                {
                    "id": str(oral.id),
                    "topic_id": str(oral.topic_id),
                    "title": oral.fields.get("title"),
                    "goal": oral.fields.get("goal"),
                    "chat_id": oral.chat_id,
                    "active": oral.active,
                    "sync_state": oral.sync_state,
                    "table_fields": remote.fields if remote else {},
                    "workflow": workflow_view,
                    "bot_dispatches": dispatch_view(session, oral),
                    "history": [
                        {
                            "action": ACTIONS[h.action],
                            "reason": h.reason,
                            "actor": (
                                "飞书任务表"
                                if h.actor == "feishu_table"
                                else "工作台操作员"
                            ),
                            "revision": h.revision,
                            "created_at": h.created_at,
                            "before": h.before,
                            "after": h.after,
                        }
                        for h in history
                    ],
                }
            )
        return items
