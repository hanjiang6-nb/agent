"""Create a single, addressed project-group reminder in the existing Feishu outbox."""

from html import escape
from uuid import UUID

from sqlalchemy import func, select

from app.db.session import SessionLocal
from app.models.dialogue import QuestionTurn
from app.models.feishu import FeishuMessage
from app.models.responsibility import Responsibility
from app.models.run import Run
from app.models.sync_operation import SyncOperation
from app.models.task_sync import ProjectTask
from app.models.task_workflow import TaskWorkflow
from app.models.topic import OralTask
from app.repositories.analysis_reviews import digest
from app.repositories.conversations import current_associations
from app.repositories.run_lease import active_lease_conditions, lock_run
from app.repositories.task_sync import lock_key
from app.services.feishu_directory import display_directory
from app.services.project_board import BoardProblem
from app.services.project_questions import authorized_chat

ROLES = {"development": "开发", "testing": "测试"}


def _key(scope, chat, actor, request_id, session_id):
    return "task-nudge:" + digest([scope, chat, actor, str(request_id), str(session_id or "")])


def _view(op):
    action = op.payload["task_nudge"]
    if op.kind == "nudge_decision":
        return action["result"]
    recipient = action["receiver"]["name"]
    title = action["title"]
    state = op.state
    if state == "succeeded" and op.message_id:
        status = "delivered"
        message = f"已在项目群核验「{title}」的催办消息，并确认 @ 了{recipient}。目前只确认送达。"
    elif state in {"sending", "verifying", "needs_confirmation", "succeeded"}:
        status = "needs_confirmation"
        message = f"「{title}」的催办正在核对飞书回执，暂时无法确认已送达。"
    elif state in {"ready", "preparing"}:
        status = "queued"
        message = f"已登记「{title}」的催办，收件人是{recipient}。后台将向项目群发送并核对 @ 回执。"
    else:
        status = "blocked"
        message = f"「{title}」的催办未能投递，请重新核对任务、收件人和授权。"
    return {"status": status, "message": message, "task_title": title, "record_id": op.record_id,
            "recipient": recipient, "target_role": action["target_role"], "operation_key": op.key,
            "message_id": op.message_id if status == "delivered" else None}


def lookup_task_nudge(session, *, scope, chat_id, actor, request_id, session_id=None):
    op = session.get(SyncOperation, _key(scope, chat_id, actor, request_id, session_id))
    if op and op.scope == scope and op.chat_id == chat_id and op.payload.get("task_nudge"):
        return _view(op)
    return None


def _check_source(session, settings, chat, actor, session_id, request_id,
                  expected_observation, history_request_id):
    if not session_id:
        if not actor.startswith("operator:"):
            raise BoardProblem(403, "ACTOR_DENIED", "此操作需要已登录的工作台身份")
        return None
    from app.services.project_questions import require_session

    row = require_session(session, UUID(str(session_id)), actor)
    turn = session.get(QuestionTurn, (row.id, UUID(str(request_id))))
    if not turn or row.chat_id != chat:
        raise BoardProblem(403, "SOURCE_DENIED", "提问未绑定到当前项目")
    run = session.get(Run, turn.run_id)
    if not run or run.kind != "project_question" or run.goal != turn.question:
        raise BoardProblem(409, "QUESTION_SOURCE_CHANGED", "提问来源已变化")
    if row.channel == "web" and actor.startswith("operator:"):
        return None
    source = session.get(FeishuMessage, (settings.app_id, turn.source_message_id)) if turn.source_message_id else None
    if (row.channel not in {"feishu", "feishu_private"} or not source or source.deleted
            or source.sender_type != "user" or actor != "feishu:" + source.sender_id
            or source.chat_id != (row.delivery_chat_id or chat) or source.text != turn.question
            or expected_observation is not None and source.last_observation_id != expected_observation):
        raise BoardProblem(409, "QUESTION_SOURCE_CHANGED", "原始指令已修改、撤回或无法核实")
    if history_request_id:
        _check_prior_delivery(session, settings, row, turn, source, history_request_id)
    return source.last_observation_id


def _check_prior_delivery(session, settings, row, turn, incoming, history_request_id):
    from app.services.private_chats import answer_delivered_before

    prior = session.get(QuestionTurn, (row.id, UUID(str(history_request_id))))
    if not prior or prior.sequence >= turn.sequence:
        raise BoardProblem(409, "HISTORY_CHANGED", "催办引用的上一轮不在当前会话")
    original = session.get(FeishuMessage, (settings.app_id, prior.source_message_id))
    if (not original or original.deleted or original.sender_type != "user" or original.text != prior.question
            or original.chat_id != incoming.chat_id or original.sender_id != incoming.sender_id
            or (original.create_time_ms, original.message_id) >= (incoming.create_time_ms, incoming.message_id)
            or not answer_delivered_before(session, settings, row, original, incoming.create_time_ms, prior.run_id)):
        raise BoardProblem(409, "HISTORY_CHANGED", "无法核对催办引用的历史消息或其送达回执")


def _check_actor(directory, chat, actor):
    if actor.startswith("operator:"):
        return
    from app.agent.delegation import publisher_ids

    user = actor.removeprefix("feishu:")
    if (not actor.startswith("feishu:") or user not in directory["members"].get(chat, {})
            or user not in publisher_ids() and user != directory["groups"].get(chat, {}).get("owner_id")):
        raise BoardProblem(403, "ACTOR_DENIED", "只有项目群负责人或获授权的任务发布者可以代为催办")


def _task(session, scope, chat, record):
    task = session.get(ProjectTask, (scope, record))
    if not task or task.deleted or task.fields.get("来源群ID") != chat:
        raise BoardProblem(404, "TASK_NOT_FOUND", "当前项目找不到这项任务")
    return task


def _open_task(session, task, chat, role):
    flows = session.execute(select(OralTask, TaskWorkflow).join(
        TaskWorkflow, TaskWorkflow.task_id == OralTask.id).where(
            OralTask.scope == task.scope, OralTask.chat_id == chat, OralTask.active.is_(True),
            OralTask.remote_record_id == task.record_id)).all()
    if (task.fields.get("状态") in {"已完成", "已取消", "待验收"}
            or any(flow.state in {"completed", "cancelled", "awaiting_acceptance"} for _, flow in flows)):
        raise BoardProblem(409, "TASK_CLOSED", "该任务已完成、取消或进入验收，无需再催进度")
    if task.missing_scans or any(oral.sync_state == "conflict" for oral, _ in flows):
        raise BoardProblem(409, "TASK_CONFLICT", "任务表有待核对的变更，暂缓催办")
    if role == "owner":
        owner = task.fields.get("负责人")
        if not owner:
            raise BoardProblem(409, "OWNER_MISSING", "任务表尚未填写负责人，不能确定催办收件人")
        if any(flow.data.get("owner") not in (None, owner) for _, flow in flows):
            raise BoardProblem(409, "OWNER_CONFLICT", "表格和工作流的负责人不一致，请先核对")
        return owner


def _assignment(session, settings, task, chat, role, owner):
    if role == "owner":
        return owner, None, None
    current_associations(session, task.scope, chat, settings)
    rows = session.scalars(select(Responsibility).where(
        Responsibility.scope == task.scope, Responsibility.chat_id == chat,
        Responsibility.active.is_(True),
        Responsibility.data["work_type"].as_string() == ROLES[role])).all()
    if rows:
        latest = max(row.data["source_time"] for row in rows)
        rows = [row for row in rows if row.data["source_time"] == latest]
    if len(rows) != 1:
        raise BoardProblem(409, "ROLE_UNRESOLVED", f"当前项目没有唯一可核实的{ROLES[role]}职责人")
    row = rows[0]
    data = row.data
    if data["action"] != "assign" or not data["authorized"] or data["status"] != "eligible" or not data.get("person"):
        raise BoardProblem(409, "ROLE_UNRESOLVED", f"{ROLES[role]}职责尚未确认，请先核对该项目的分工")
    return data["person"]["name"], data["person"]["id"], [row.id, row.revision]


def _resolve(session, settings, task, chat, role, directory):
    owner = _open_task(session, task, chat, role)
    name, expected_id, duty = _assignment(session, settings, task, chat, role, owner)
    group = directory["groups"].get(chat, {})
    bots = directory["bots"].get(chat, [])
    if not group.get("members_complete") or not any(b.get("source") == "current_app" for b in bots):
        raise BoardProblem(409, "ROSTER_INCOMPLETE", "群成员清单或应用身份尚未核实")
    members = [{"name": n, "id": i, "kind": "member"} for i, n in directory["members"].get(chat, {}).items()]
    matches = [p for p in members + bots if p["name"] == name and (not expected_id or p["id"] == expected_id)]
    if len(matches) != 1:
        raise BoardProblem(409, "OWNER_UNRESOLVED", f"无法将“{name}”唯一对应到项目群内可接收催办的成员")
    if matches[0].get("source") == "current_app":
        raise BoardProblem(409, "SELF_TARGET", f"这项工作的{ROLES.get(role, '负责')}人是我（{name}），没有向自己发送群催办")
    return matches[0], duty


def _fence_worker(session, session_id, request_id, lease):
    if lease is None:
        return
    run_id, worker, version = lease
    turn = session.get(QuestionTurn, (UUID(str(session_id)), UUID(str(request_id)))) if session_id else None
    if turn and turn.run_id == run_id and lock_run(session, run_id):
        active = session.scalar(select(Run.id).where(*active_lease_conditions(run_id, worker, version)))
        if active:
            return
    raise BoardProblem(409, "LEASE_LOST", "执行权已改变，旧执行者不能登记催办")


def request_task_nudge(*, chat_id, record_id, actor, request_id, target_role="owner",
                       session_id=None, expected_observation=None, history_request_id=None,
                       execution_lease=None, session_factory=SessionLocal):
    settings, scope = authorized_chat(chat_id)
    if target_role not in {"owner", *ROLES}:
        raise BoardProblem(422, "ROLE_INVALID", "催办目标须为负责人、开发或测试")
    key = _key(scope, chat_id, actor, request_id, session_id)
    with session_factory.begin() as session:
        session.execute(select(func.pg_advisory_xact_lock(lock_key(key))))
        observed = _check_source(session, settings, chat_id, actor, session_id, request_id,
                                 expected_observation, history_request_id)
        old = session.get(SyncOperation, key)
        if old:
            if old.record_id != record_id or old.payload["task_nudge"]["target_role"] != target_role:
                raise BoardProblem(409, "IDEMPOTENCY_CONFLICT", "同一条指令不能改变催办任务或目标职责")
            return _view(old)
        task = _task(session, scope, chat_id, record_id)
        title = task.fields.get("任务名称") or task.fields.get("任务编号") or "未命名任务"
        directory = display_directory(force_refresh=True)
        _check_actor(directory, chat_id, actor)
        try:
            receiver, duty = _resolve(session, settings, task, chat_id, target_role, directory)
        except BoardProblem as exc:
            if exc.status != 409:
                raise
            result = {"status": exc.code.lower(), "message": f"「{title}」：{exc.message}。",
                      "task_title": title, "record_id": record_id, "target_role": target_role}
            # A rejected request must not turn into a send when the same call is replayed later.
            # A blocked decision contains no message to deliver and is never claimed by a Worker.
            _fence_worker(session, session_id, request_id, execution_lease)
            session.add(SyncOperation(key=key, scope=scope, chat_id=chat_id, record_id=record_id,
                                      kind="nudge_decision", state="blocked", error_code=exc.code,
                                      payload={"task_nudge": {"target_role": target_role, "result": result}}))
            return result
        marker = "[催办:" + digest(key)[:24] + "]"
        subject = ROLES.get(target_role, "任务")
        text = (f'<at user_id="{escape(receiver["id"], quote=True)}">{escape(receiver["name"])}</at>\n'
                f'任务跟进｜{escape(title)}\n请同步这项工作的{subject}进展、目前的阻碍和下一步安排。\n{marker}')
        action = {"actor": actor, "request_id": str(request_id), "session_id": str(session_id) if session_id else None,
                  "history_request_id": str(history_request_id) if history_request_id else None,
                  "source_observation": observed, "receiver": receiver, "duty": duty, "target_role": target_role,
                  "title": title, "task_version": task.version}
        op = SyncOperation(key=key, scope=scope, chat_id=chat_id, record_id=record_id, kind="notify_chat",
                           state="ready", payload={"task_nudge": action, "marker": marker, "text": text})
        # Feishu identity lookups can outlast a lease. Fence at the last transactional write boundary.
        _fence_worker(session, session_id, request_id, execution_lease)
        session.add(op)
        session.flush()
        return _view(op)


def validate_nudge_delivery(session, op, settings, *, directory=None):
    action = op["payload"]["task_nudge"]
    chat = op["chat_id"]
    _check_source(session, settings, chat, action["actor"], action["session_id"], action["request_id"],
                  action["source_observation"], action.get("history_request_id"))
    task = _task(session, op["scope"], chat, op["record_id"])
    if task.version != action["task_version"]:
        raise BoardProblem(409, "TASK_CHANGED", "催办登记后任务已发生变化")
    if directory is not None:
        _check_actor(directory, chat, action["actor"])
        receiver, duty = _resolve(session, settings, task, chat, action["target_role"], directory)
        if receiver != action["receiver"] or duty != action["duty"]:
            raise BoardProblem(409, "RECIPIENT_CHANGED", "催办对象或职责已发生变化")
    return task.fields
