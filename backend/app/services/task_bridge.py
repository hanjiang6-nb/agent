"""双向同步：消息事实生成任务投影；表格变化生成群通知；发送意图先持久化。"""

from functools import partial
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from uuid import UUID, uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update, func, or_
from sqlalchemy.dialects.postgresql import insert

from app.db.session import SessionLocal
from app.integrations.feishu.bitable import BoardSettings, ProjectBoard, text_value
from app.integrations.feishu.client import FeishuClient, FeishuAPIError
from app.integrations.feishu.settings import FeishuSettings
from app.models.topic import OralTask
from app.models.sync_operation import SyncOperation, SyncBridge
from app.models.task_sync import ProjectTask, TaskChange, TaskSyncState
from app.models.feishu import FeishuMessage
from app.repositories.analysis_reviews import digest
from app.repositories.task_sync import normalize, scope_for
from app.services.project_board import BoardProblem
from app.models.task_workflow import TaskWorkflow, TaskDecision
from app.services.task_lifecycle import (
    reconcile,
    projection,
    needs_catalog_review,
    LABELS,
    ACTIONS,
)
from app.services.task_evidence import require_current_task_evidence


def three_way_merge(base, previous_chat, desired, remote):
    """只写群侧实际改变的字段；同字段的双边变化保留冲突，不按最后到达覆盖。"""
    patch, conflicts = {}, {}
    for key, value in desired.items():
        if value == previous_chat.get(key):
            continue
        if remote.get(key) == value:
            continue
        # 说明中的人工追加内容不是群同步器拥有的文本；更新自动部分时保留追加段。
        if (
            key == "说明"
            and previous_chat.get(key)
            and remote.get(key) != previous_chat[key]
        ):
            if str(remote.get(key, "")).startswith(previous_chat[key]):
                patch[key] = value + remote[key][len(previous_chat[key]) :]
            else:
                conflicts[key] = {
                    "base": previous_chat[key],
                    "chat": value,
                    "table": remote.get(key),
                }
            continue
        if remote.get(key) != base.get(key):
            conflicts[key] = {
                "base": base.get(key),
                "chat": value,
                "table": remote.get(key),
            }
        else:
            patch[key] = value
    return patch, conflicts


def add_operation(
    session,
    *,
    key,
    scope,
    chat,
    kind,
    payload,
    before=None,
    subject=None,
    record=None,
    state="ready",
):
    session.execute(
        insert(SyncOperation)
        .values(
            key=key,
            scope=scope,
            chat_id=chat,
            kind=kind,
            payload=payload,
            before=before,
            subject_id=subject,
            record_id=record,
            state=state,
            attempts=0,
            client_token=str(uuid4()),
        )
        .on_conflict_do_update(
            index_elements=[SyncOperation.key],
            where=SyncOperation.state == "superseded",
            set_={
                "payload": payload,
                "before": before,
                "state": "ready",
                "error_code": None,
                "next_attempt_at": datetime.now(timezone.utc),
            },
        )
    )


def plan_oral_sync(session, oral, settings):
    from app.repositories.conversations import current_associations

    if (
        not oral.active
        or oral.pending_key
        or oral.sync_state
        in ("needs_confirmation", "source_retracted", "remote_deleted")
    ):
        return
    # 新消息尚未理解、授权变化或采集过期时，不把旧理解写入外部。
    if oral.remote_record_id:
        require_current_task_evidence(session, oral, settings)
    else:
        current_associations(session, oral.scope, oral.chat_id, settings)
    workflow = reconcile(session, oral)
    if workflow.data.get("issues") or needs_catalog_review(oral, workflow):
        return
    assignment = oral.fields.get("delegation")
    if (
        not oral.remote_record_id
        and assignment
        and assignment["status"] != "ready"
        and not workflow.data.get("publication_confirmed")
    ):
        return
    desired = projection(oral, workflow)
    remote = (
        session.get(ProjectTask, (oral.scope, oral.remote_record_id))
        if oral.remote_record_id
        else None
    )
    if oral.remote_record_id and (not remote or remote.deleted):
        oral.sync_state = "remote_deleted" if remote else "waiting_snapshot"
        return
    if not oral.remote_record_id:
        key = "oral-create:" + oral.id.hex
        payload = {
            "fields": deepcopy(desired),
            "chat_hash": oral.chat_source_hash,
            "chat_fields": deepcopy(desired),
            "workflow_revision": workflow.revision,
        }
        add_operation(
            session,
            key=key,
            scope=oral.scope,
            chat=oral.chat_id,
            kind="create_task",
            payload=payload,
            subject=oral.id,
        )
        oral.pending_key, oral.sync_state = key, "queued"
        return
    remote_fields = remote.fields
    patch, conflicts = three_way_merge(
        oral.base_fields, oral.applied_chat_fields, desired, remote_fields
    )
    if conflicts:
        oral.conflicts = {
            "fields": conflicts,
            "base": deepcopy(oral.base_fields),
            "remote": deepcopy(remote_fields),
            "chat": deepcopy(desired),
            "chat_hash": oral.chat_source_hash,
        }
        oral.sync_state = "conflict"
        return
    if not patch:
        oral.base_fields = deepcopy(remote_fields)
        oral.applied_chat_fields = deepcopy(desired)
        oral.applied_chat_hash = oral.chat_source_hash
        oral.sync_state = "synced"
        oral.conflicts = {}
        queue_decision_notice(session, oral, workflow)
        return
    key = (
        "oral-update:"
        + oral.id.hex
        + ":"
        + digest(
            {
                "chat": oral.chat_source_hash,
                "base": remote_fields,
                "patch": patch,
                "workflow_revision": workflow.revision,
            }
        )[:40]
    )
    add_operation(
        session,
        key=key,
        scope=oral.scope,
        chat=oral.chat_id,
        kind="update_task",
        payload={
            "fields": patch,
            "chat_hash": oral.chat_source_hash,
            "chat_fields": deepcopy(desired),
            "workflow_revision": workflow.revision,
        },
        before=deepcopy(remote_fields),
        subject=oral.id,
        record=oral.remote_record_id,
    )
    oral.pending_key, oral.sync_state = key, "queued"


def queue_decision_notice(session, oral, workflow):
    """只有业务决定对应的表格投影核验完成，才回传群聊；每项决定一个发送意图。"""
    if not oral.active or workflow.data.get("issues"):
        return
    assignment = oral.fields.get("delegation")
    if (
        assignment
        and assignment["status"] == "ready"
        and not workflow.data.get("confirmed_fields")
        and workflow.state not in {"completed", "cancelled", "awaiting_acceptance"}
    ):
        if assignment["person"].get("kind") == "bot":
            from app.services.bot_dispatch import queue_bot_dispatch

            queue_bot_dispatch(session, oral, workflow, assignment)
        else:
            key = "task-publication:" + oral.id.hex
            text = (
                f"任务安排｜{oral.fields['title']}\n负责人：{workflow.data.get('owner') or '待明确'}"
                f"\n工作内容：{workflow.data.get('confirmed_goal') or oral.fields['goal']}\n分派依据：{assignment['reason']}"
                f"\n任务表已核验。任务登记不代表已开始执行。\n[同步:{digest(key)[:24]}]"
            )
            add_operation(
                session,
                key=key,
                scope=oral.scope,
                chat=oral.chat_id,
                kind="notify_chat",
                payload={
                    "text": text,
                    "publication_task_id": str(oral.id),
                    "revision": workflow.revision,
                    "chat_hash": oral.chat_source_hash,
                },
                record=oral.remote_record_id,
            )
    decision = session.scalar(
        select(TaskDecision).where(
            TaskDecision.task_id == oral.id, TaskDecision.revision == workflow.revision
        )
    )
    if not decision:
        return
    if decision.actor != "local_operator" or decision.action == "resolve_table":
        return
    key = "task-decision:" + str(oral.id) + ":" + str(decision.revision)
    confirmed_goal = workflow.data.get("confirmed_goal")
    goal_line = f"\n已确认目标：{confirmed_goal}" if confirmed_goal else ""
    text = (
        f"任务处理｜{oral.fields['title']}\n工作台操作员：{ACTIONS[decision.action]}"
        f"\n状态：{LABELS[workflow.state]}\n负责人：{workflow.data.get('owner') or '待明确'}"
        f"\n截止日期：{workflow.data.get('due_date') or '待明确'}"
        f"{goal_line}\n处理依据：{decision.reason}\n飞书任务表已核验一致。\n[同步:{digest(key)[:24]}]"
    )
    add_operation(
        session,
        key=key,
        scope=oral.scope,
        chat=oral.chat_id,
        kind="notify_chat",
        payload={
            "text": text,
            "task_id": str(oral.id),
            "revision": decision.revision,
            "chat_hash": oral.chat_source_hash,
        },
        record=oral.remote_record_id,
    )


def observe_table_changes(session, scope, settings):
    bridge = session.scalar(
        select(SyncBridge).where(SyncBridge.scope == scope).with_for_update()
    )
    if not bridge:
        # 首次启用不重放旧历史；后续只消费持久化游标后的变化。
        session.add(
            SyncBridge(
                scope=scope,
                last_change_id=session.scalar(
                    select(func.max(TaskChange.id)).where(TaskChange.scope == scope)
                )
                or 0,
            )
        )
        return
    changes = session.scalars(
        select(TaskChange)
        .where(TaskChange.scope == scope, TaskChange.id > bridge.last_change_id)
        .order_by(TaskChange.id)
        .limit(100)
    ).all()
    for change in changes:
        fields = change.after or change.before or {}
        chat = fields.get("来源群ID", "")
        if chat not in settings.allowed_chat_ids or change.kind == "baseline":
            bridge.last_change_id = change.id
            continue
        # 对照发送账本核验自写回声，绝不只凭时间或文本相似过滤。
        writes = session.scalars(
            select(SyncOperation).where(
                SyncOperation.scope == scope,
                or_(
                    SyncOperation.record_id == change.record_id,
                    (SyncOperation.record_id.is_(None))
                    & (SyncOperation.kind == "create_task"),
                ),
                SyncOperation.observed_change_id.is_(None),
                SyncOperation.kind.in_(["create_task", "update_task"]),
                SyncOperation.state.in_(
                    ["sending", "verifying", "succeeded", "needs_confirmation"]
                ),
            )
        ).all()
        writes = [
            w
            for w in writes
            if w.attempted_at
            and 0 <= (change.observed_at - w.attempted_at).total_seconds() < 180
            and (
                w.record_id == change.record_id
                or (
                    change.kind == "created"
                    and change.after
                    and change.after.get("任务编号")
                    == w.payload["fields"].get("任务编号")
                )
            )
        ]
        echo_writes = [
            w
            for w in writes
            if change.after
            and (
                change.kind == "created"
                or set(change.changed_fields) <= set(w.payload["fields"])
            )
            and all(change.after.get(k) == v for k, v in w.payload["fields"].items())
        ]
        echo = bool(echo_writes)
        if echo:
            echo_writes[-1].observed_change_id = change.id
            echo_writes[-1].record_id = change.record_id
        if not echo:
            from app.services.task_lifecycle import apply_table_change

            apply_table_change(session, change)
            key = "table-event:" + scope + ":" + str(change.id)
            details = "\n".join(
                f"{k}：{(change.before or {}).get(k,'空')} → {(change.after or {}).get(k,'已删除')}"
                for k in change.changed_fields
            )
            token = digest(key)[:24]
            text = f"任务表更新｜{fields.get('任务编号','')} · {fields.get('任务名称','')}\n{details[:6000]}\n来源：任务表人工/外部变更，观测版本 {change.version}\n[同步:{token}]"
            add_operation(
                session,
                key=key,
                scope=scope,
                chat=chat,
                kind="notify_chat",
                payload={
                    "text": text,
                    "change_id": change.id,
                    "record_id": change.record_id,
                    "table_version": change.version,
                },
                record=change.record_id,
            )
        bridge.last_change_id = change.id


def plan_bridge(*, session_factory=SessionLocal):
    from app.repositories.project_analyses import config_scope, fresh_state

    settings, scope = config_scope()
    with session_factory.begin() as session:
        if not fresh_state(session.get(TaskSyncState, scope)):
            return
        from app.services.bot_dispatch import queue_role_notices

        queue_role_notices(session, scope, settings)
        observe_table_changes(session, scope, settings)
    with session_factory() as session:
        ids = session.scalars(
            select(OralTask.id).where(
                OralTask.scope == scope, OralTask.active.is_(True)
            )
        ).all()
    for identifier in ids:
        with session_factory.begin() as session:
            oral = session.scalar(
                select(OralTask)
                .where(OralTask.id == identifier)
                .with_for_update(skip_locked=True)
            )
            if oral:
                try:
                    plan_oral_sync(session, oral, settings)
                except BoardProblem:
                    pass  # 来源尚未形成新理解；会话页面显示具体原因。


def claim_operation(*, session_factory=SessionLocal):
    now = datetime.now(timezone.utc)
    with session_factory.begin() as session:
        row = session.scalar(
            select(SyncOperation)
            .where(
                SyncOperation.state.in_(
                    ["ready", "preparing", "sending", "verifying", "needs_confirmation"]
                ),
                SyncOperation.next_attempt_at <= now,
            )
            .order_by(SyncOperation.created_at)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if not row:
            return None
        # 旧版发送中的记录也可能已提交给飞书，一律只核验。
        may_send = row.state in {"ready", "preparing"}
        row.state = "preparing" if may_send else "verifying"
        row.attempts += 1
        row.next_attempt_at = now + timedelta(seconds=60)
        row.updated_at = now
        return {
            c.name: deepcopy(getattr(row, c.name)) for c in row.__table__.columns
        } | {"may_send": may_send}


def finish_operation(
    op,
    *,
    state,
    record_id=None,
    message_id=None,
    error=None,
    remote=None,
    if_preparing=None,
    session_factory=SessionLocal,
):
    with session_factory.begin() as session:
        row = session.get(SyncOperation, op["key"], with_for_update=True)
        # attempts 在领取事务内递增，业务 key 作废重用时也不重置。
        if (
            not row
            or row.state not in {"preparing", "sending", "verifying"}
            or row.attempts != op["attempts"]
            or row.client_token != op["client_token"]
        ):
            return
        if row.state == "preparing" and if_preparing is not None:
            state = if_preparing
        if row.state in {"sending", "verifying"} and state in {"ready", "superseded"}:
            # 已经过发送边界，后续失败无法证明飞书没有收到。
            state = "needs_confirmation"
        row.state, row.error_code = state, error
        row.updated_at = datetime.now(timezone.utc)
        row.record_id = record_id or row.record_id
        row.message_id = message_id or row.message_id
        row.next_attempt_at = datetime.now(timezone.utc) + timedelta(
            seconds=min(300, 30 * row.attempts)
        )
        oral = (
            session.get(OralTask, row.subject_id, with_for_update=True)
            if row.subject_id
            else None
        )
        # 延迟回执只结算本操作；已经被新操作接管的任务不能被旧回执改写。
        if oral and oral.pending_key == row.key:
            oral.sync_state = "synced" if state == "succeeded" else state
            if state == "succeeded":
                oral.remote_record_id = row.record_id
                oral.base_fields = remote or {
                    **(op["before"] or {}),
                    **op["payload"]["fields"],
                }
                oral.applied_chat_fields = op["payload"]["chat_fields"]
                oral.applied_chat_hash = op["payload"]["chat_hash"]
                oral.pending_key = None
                oral.conflicts = {}
                workflow = session.get(TaskWorkflow, oral.id)
                if workflow and (
                    workflow.revision != op["payload"].get("workflow_revision")
                    or oral.chat_source_hash != op["payload"]["chat_hash"]
                ):
                    oral.sync_state = "pending"
                elif workflow:
                    queue_decision_notice(session, oral, workflow)
            elif state == "conflict":
                oral.pending_key = None
                oral.conflicts = {
                    "fields": {
                        k: {
                            "base": (op["before"] or {}).get(k),
                            "chat": v,
                            "table": (remote or {}).get(k),
                        }
                        for k, v in op["payload"]["fields"].items()
                    },
                    "base": op["before"] or {},
                    "remote": remote or {},
                    "chat": oral.desired_fields,
                    "chat_hash": oral.chat_source_hash,
                }
            elif state == "superseded":
                oral.pending_key = None
                oral.sync_state = "pending" if oral.active else "source_retracted"


def finish_transport_failure(op, exc, *, session_factory=SessionLocal):
    finish_operation(
        op,
        state="needs_confirmation",
        if_preparing="ready",
        error=exc.code if isinstance(exc, FeishuAPIError) else type(exc).__name__,
        session_factory=session_factory,
    )


def reserve_external_write(op, *, settings=None, session_factory=SessionLocal, nudge_directory=None):
    """预检可能跨越领取期限；只有最新、允许发送的领取者能延长发送窗口。"""
    if not op["may_send"]:
        return False
    with session_factory.begin() as session:
        now = datetime.now(timezone.utc)
        result = session.execute(
            update(SyncOperation)
            .where(
                SyncOperation.key == op["key"],
                SyncOperation.state == "preparing",
                SyncOperation.attempts == op["attempts"],
                SyncOperation.client_token == op["client_token"],
            )
            .values(
                state="sending",
                attempted_at=now,
                next_attempt_at=now + timedelta(seconds=60),
                updated_at=now,
            )
        )
        if result.rowcount != 1:
            return False
        if op["payload"].get("task_nudge"):
            from app.services.task_nudges import validate_nudge_delivery
            if nudge_directory is None:
                raise BoardProblem(409, "RECIPIENT_UNVERIFIED", "未核验催办收件人")
            validate_nudge_delivery(session, op, settings, directory=nudge_directory)
        if op["payload"].get("attention_id"):
            from app.services.project_attention import validate_attention_delivery

            # 与撤销订阅争用同一行锁，授权与发送资格按同一个事务确认。
            validate_attention_delivery(
                session, op, settings or FeishuSettings.from_env()
            )
        return True


def same_fields(remote, expected):
    return all(remote.get(k) == v for k, v in expected.items())


def validate_task_notice(session, op, settings):
    """通知只引用当前仍有效的业务决定和最后核验的任务表快照。"""
    payload = op["payload"]
    try:
        identifier = UUID(payload.get("publication_task_id") or payload["task_id"])
    except (KeyError, TypeError, ValueError, AttributeError):
        raise BoardProblem(
            409, "TASK_NOTICE_CHANGED", "任务通知缺少有效的来源"
        ) from None
    oral = session.get(OralTask, identifier)
    workflow = session.get(TaskWorkflow, identifier)
    if (
        not oral
        or not oral.active
        or not workflow
        or workflow.data.get("issues")
        or oral.scope != op["scope"]
        or oral.chat_id != op["chat_id"]
        or oral.sync_state != "synced"
        or oral.pending_key
        or not oral.remote_record_id
        or oral.remote_record_id != op["record_id"]
        or not oral.base_fields
        or workflow.revision != payload.get("revision")
        or oral.applied_chat_hash != oral.chat_source_hash
    ):
        raise BoardProblem(
            409, "TASK_NOTICE_CHANGED", "任务、审核状态或表格关联已变化，请重新核对通知"
        )
    source_hash = payload.get("chat_hash")
    if "task_id" in payload:
        decision = session.scalar(
            select(TaskDecision).where(
                TaskDecision.task_id == identifier,
                TaskDecision.revision == workflow.revision,
                TaskDecision.actor == "local_operator",
            )
        )
        if not decision or decision.after.get("source_hash") != oral.chat_source_hash:
            raise BoardProblem(409, "DECISION_CHANGED", "操作决定已变化")
        # 旧通知没有单独保存来源摘要，从不可变的人工决定恢复。
        source_hash = source_hash or decision.after.get("source_hash")
    if not source_hash or source_hash != oral.chat_source_hash:
        raise BoardProblem(409, "TASK_EVIDENCE_CHANGED", "通知依据已变化")
    require_current_task_evidence(session, oral, settings)
    if "publication_task_id" in payload:
        assignment = oral.fields.get("delegation") or {}
        if (
            assignment.get("status") != "ready"
            or workflow.state in {"completed", "cancelled", "awaiting_acceptance"}
            or workflow.data.get("confirmed_fields")
        ):
            raise BoardProblem(409, "ASSIGNMENT_CHANGED", "任务分派条件已变化")
        person = assignment["person"]
        receiver = (payload.get("bot_dispatch") or {}).get("receiver")
        if (person.get("kind") == "bot" or receiver) and (
            not receiver
            or receiver.get("id") != person.get("id")
            or receiver.get("receiver_revision") != person.get("receiver_revision")
        ):
            raise BoardProblem(409, "ASSIGNMENT_CHANGED", "通知中的机器人接收方已变化")
        require_assignment_member(oral)
    return oral.base_fields


def require_assignment_member(oral):
    assignment = oral.fields.get("delegation")
    if not assignment or assignment["status"] != "ready":
        return
    from app.services.feishu_directory import display_directory

    current = display_directory(force_refresh=True)
    person = assignment["person"]
    if person.get("kind") == "bot":
        from app.services.bot_receivers import verify_mention

        bot = next(
            (
                b
                for b in current.get("bots", {}).get(oral.chat_id, [])
                if b["id"] == person["id"]
            ),
            {},
        )
        if (
            bot.get("transport") != "group_mention"
            or bot.get("receiver_revision") != person.get("receiver_revision")
            or bot.get("name") != person["name"]
        ):
            raise BoardProblem(
                409, "BOT_RECEIVER_CHANGED", "机器人接收登记已变化，请重新分派"
            )
        client = FeishuClient(FeishuSettings.from_env())
        try:
            verify_mention(
                client, oral.chat_id, bot["evidence_message_id"], person["id"]
            )
        finally:
            client.close()
        return
    if (
        current.get("members", {}).get(oral.chat_id, {}).get(person["id"])
        != person["name"]
    ):
        raise BoardProblem(
            409, "ASSIGNEE_CHANGED", "负责人身份或群成员范围已变化，请重新核对分派"
        )


# 两端时间只用于查找候选；是否送达始终由飞书原始消息本身决定。
DELIVERY_CLOCK_SKEW = timedelta(minutes=5)


def history_identity_proven(session, op):
    """只有能把同一收件人的不同投递区分开的标识，才能从历史确认本次发送。"""
    key, payload = op["key"], op["payload"]
    reply = payload.get("reply_message_id")
    if reply:
        other = session.scalar(
            select(SyncOperation.key)
            .where(
                SyncOperation.scope == op["scope"],
                SyncOperation.chat_id == op["chat_id"],
                SyncOperation.key != key,
                SyncOperation.kind == "notify_chat",
                SyncOperation.payload["reply_message_id"].as_string() == reply,
                SyncOperation.payload["private_user_id"]
                .as_string()
                .is_not_distinct_from(payload.get("private_user_id")),
                SyncOperation.payload["text"].as_string() == payload["text"],
            )
            .limit(1)
        )
        return other is None
    if key.startswith("attention:"):
        marker = "[事项:" + key[-20:] + "]"
    elif key.startswith(("task-publication:", "task-decision:", "table-event:")):
        marker = "[同步:" + digest(key)[:24] + "]"
    elif key.startswith(("bot-dispatch:", "role-dispatch:")):
        tag = "派单" if key.startswith("bot-dispatch:") else "职责"
        marker = f"[{tag}:{digest(key)[:24]}]"
        if payload.get("marker") != marker:
            return False
    elif key.startswith("task-nudge:") and payload.get("task_nudge"):
        marker = "[催办:" + digest(key)[:24] + "]"
        if payload.get("marker") != marker:
            return False
    else:
        return False
    return payload["text"].endswith(marker)


def reconcile_chat_delivery(
    op, client, settings, chat, *, session_factory=SessionLocal
):
    """只读接管。核验已登记 ID 或唯一匹配的飞书原始消息，不进入投递入口。"""
    from app.services.bot_dispatch import matches_outgoing, verify_delivery
    from app.services.private_chats import activate_delivery

    if op["may_send"]:
        raise ValueError("只允许核验中的领取进入回执恢复")
    finish = partial(finish_operation, op, session_factory=session_factory)
    if not chat:
        finish(state="needs_confirmation", error="PRIVATE_RESULT_UNKNOWN")
        return
    message_id = op.get("message_id")
    if not message_id:
        with session_factory() as session:
            if not history_identity_proven(session, op):
                finish(state="needs_confirmation", error="MESSAGE_IDENTITY_UNPROVEN")
                return
        # 新账本在发起业务 HTTP 请求前记录 attempted_at。旧账本可能只有创建时间。
        # 飞书与本机的钟都可能领先，左右两侧留出相同余量，按秒取整时包含上界。
        anchor = op.get("attempted_at") or op["created_at"]
        start = max(0, int((anchor - DELIVERY_CLOCK_SKEW).timestamp()))
        end = (
            int(
                (
                    max(anchor, datetime.now(timezone.utc)) + DELIVERY_CLOCK_SKEW
                ).timestamp()
            )
            + 1
        )
        matches = set()
        for message in client.messages(chat, start, end):
            if (
                message.get("chat_id") == chat
                and message.get("message_id")
                and matches_outgoing(message, op["payload"], settings.app_id)
            ):
                matches.add(message["message_id"])
                if len(matches) > 1:
                    break
        if len(matches) != 1:
            finish(state="needs_confirmation", error="MESSAGE_RESULT_UNKNOWN")
            return
        message_id = matches.pop()
    with session_factory() as session:
        if session.scalar(
            select(SyncOperation.key)
            .where(
                SyncOperation.scope == op["scope"],
                SyncOperation.key != op["key"],
                SyncOperation.message_id == message_id,
            )
            .limit(1)
        ):
            finish(state="needs_confirmation", error="MESSAGE_RECEIPT_ALREADY_USED")
            return
    verify_delivery(client, message_id, chat, op["payload"], settings.app_id)
    if op["payload"].get("private_user_id"):
        activate_delivery(settings, op, session_factory=session_factory)
    finish(state="succeeded", message_id=message_id)


class ObsoleteClaim(Exception):
    """当前领取已失效，发送入口不得发起请求或覆盖新领取者。"""


def process_bridge_operation(*, session_factory=SessionLocal, settings=None):
    op = claim_operation(session_factory=session_factory)
    if not op:
        return False
    finish = partial(finish_operation, op, session_factory=session_factory)
    settings = settings or FeishuSettings.from_env()
    config = BoardSettings.from_env()
    if (
        op["scope"] != scope_for(settings.app_id, config)
        or op["chat_id"] not in settings.allowed_chat_ids
    ):
        finish(state="blocked", error="SOURCE_DENIED")
        return True
    client = FeishuClient(settings)
    board = ProjectBoard(client, config)
    nudge_directory = None

    def begin_write():
        if not reserve_external_write(
            op, settings=settings, session_factory=session_factory, nudge_directory=nudge_directory
        ):
            raise ObsoleteClaim

    try:
        if op["kind"] == "notify_chat":
            from app.services.bot_dispatch import verify_delivery

            if op["may_send"] and op["payload"].get("attention_id", "").startswith("deadline:"):
                from app.repositories.task_sync import read_deadline_field
                from app.services.deadline_triggers import deadline_item

                record = op["payload"]["attention_id"].removeprefix("deadline:")
                remote = board.task(record)
                mode, _ = read_deadline_field(board)
                current = deadline_item(
                    record, normalize(remote["fields"]), op["chat_id"], datetime.now(timezone.utc), mode=mode
                ) if remote else None
                if (not current or current["evidence_version"] != op["payload"]["attention_version"]
                        or current["title"] != op["payload"].get("deadline_title")):
                    raise BoardProblem(409, "ATTENTION_SUPERSEDED", "飞书任务的截止日期、状态或名称已改变")
            private_user = op["payload"].get("private_user_id")
            delivery_chat = op["chat_id"]
            if op["may_send"] and op["payload"].get("task_nudge"):
                from app.services.bot_receivers import verify_mention
                from app.services.feishu_directory import display_directory
                from app.services.task_nudges import validate_nudge_delivery
                nudge_directory = display_directory(force_refresh=True)
                with session_factory() as session:
                    expected = validate_nudge_delivery(session, op, settings, directory=nudge_directory)
                remote = board.task(op["record_id"])
                if not remote or not same_fields(normalize(remote["fields"]), expected):
                    raise BoardProblem(409, "TASK_CHANGED", "飞书任务已变化，请核对后重新催办")
                recipient = op["payload"]["task_nudge"]["receiver"]
                if recipient.get("kind") == "bot":
                    verify_mention(client, delivery_chat, recipient["evidence_message_id"], recipient["id"])
            if private_user:
                from app.services.private_chats import (
                    private_delivery_target,
                    bind_delivery,
                    activate_delivery,
                )

                delivery_chat = private_delivery_target(
                    client, settings, op, session_factory=session_factory
                )

            if op["may_send"] and op["payload"].get("question_run_id"):
                from app.services.project_questions import validate_answer_delivery

                with session_factory() as session:
                    validate_answer_delivery(session, op, settings)

            if op["may_send"] and op["payload"].get("responsibility_id"):
                from app.services.bot_dispatch import validate_role_notice
                from app.services.bot_receivers import require_receiver

                with session_factory() as session:
                    validate_role_notice(session, op, settings)
                require_receiver(
                    client,
                    settings,
                    op["chat_id"],
                    op["payload"]["bot_dispatch"]["receiver"],
                )

            if op["may_send"] and (
                op["payload"].get("publication_task_id") or op["payload"].get("task_id")
            ):
                remote_record = board.task(op["record_id"]) if op["record_id"] else None
                with session_factory() as session:
                    expected = validate_task_notice(session, op, settings)
                    if not remote_record or not same_fields(
                        normalize(remote_record["fields"]), expected
                    ):
                        raise BoardProblem(
                            409,
                            "TASK_TABLE_CHANGED",
                            "飞书记录已变化，请同步后再发通知",
                        )
            if not op["may_send"]:
                reconcile_chat_delivery(
                    op, client, settings, delivery_chat, session_factory=session_factory
                )
                return True
            reply_id = op["payload"].get("reply_message_id")
            data = client.request(
                "POST",
                f"im/v1/messages/{reply_id}/reply" if reply_id else "im/v1/messages",
                before_send=begin_write,
                params=(
                    {}
                    if reply_id
                    else {"receive_id_type": "open_id" if private_user else "chat_id"}
                ),
                json={
                    **(
                        {}
                        if reply_id
                        else {"receive_id": private_user or op["chat_id"]}
                    ),
                    "msg_type": "text",
                    "content": json.dumps(
                        {"text": op["payload"]["text"]}, ensure_ascii=False
                    ),
                    "uuid": op["client_token"],
                },
            )
            if not data.get("message_id"):
                raise FeishuAPIError("missing_message_id")
            if private_user:
                delivery_chat = bind_delivery(
                    client, settings, op, data, session_factory=session_factory
                )
            if (
                op["payload"].get("bot_dispatch")
                or op["payload"].get("task_nudge")
                or op["payload"].get("question_run_id")
                or private_user
            ):
                verify_delivery(
                    client,
                    data["message_id"],
                    delivery_chat,
                    op["payload"],
                    settings.app_id,
                )
            if private_user:
                activate_delivery(settings, op, session_factory=session_factory)
            finish(state="succeeded", message_id=data["message_id"])
            return True
        # 先核验远端，再决定是否允许发送；不确定的请求永远不盲目重复 POST/PUT。
        records = board.records(config.tasks_table)
        if op["kind"] == "create_task":
            found = [
                r
                for r in records
                if text_value(r["fields"].get("任务编号"))
                == op["payload"]["fields"]["任务编号"]
            ]
            remote = normalize(found[0]["fields"]) if len(found) == 1 else None
            if len(found) == 1 and same_fields(remote, op["payload"]["fields"]):
                finish(
                    state="succeeded",
                    record_id=found[0]["record_id"],
                    remote=remote,
                )
                return True
            if found:
                finish(
                    state="needs_confirmation",
                    error="REMOTE_KEY_CONFLICT",
                    remote=remote,
                )
                return True
        else:
            found = [r for r in records if r["record_id"] == op["record_id"]]
            if not found:
                finish(state="remote_deleted", error="REMOTE_DELETED")
                return True
            remote = normalize(found[0]["fields"])
            if same_fields(remote, op["payload"]["fields"]):
                finish(state="succeeded", record_id=op["record_id"], remote=remote)
                return True
            if any(
                remote.get(k) != (op["before"] or {}).get(k)
                for k in op["payload"]["fields"]
            ):
                finish(state="conflict", error="REMOTE_CHANGED", remote=remote)
                return True
        if not op["may_send"]:
            finish(state="needs_confirmation", error="WRITE_RESULT_UNKNOWN")
            return True
        # 发出之前再次校验群证据与当前任务身份。
        from app.repositories.conversations import current_associations

        with session_factory() as session:
            oral = session.get(OralTask, op["subject_id"])
            workflow = session.get(TaskWorkflow, op["subject_id"])
            if (
                not oral
                or not oral.active
                or not workflow
                or oral.scope != op["scope"]
                or oral.chat_id != op["chat_id"]
                or oral.pending_key != op["key"]
                or oral.remote_record_id != op["record_id"]
                or oral.chat_source_hash != op["payload"]["chat_hash"]
                or workflow.revision != op["payload"].get("workflow_revision")
                or workflow.data.get("issues")
                or needs_catalog_review(oral, workflow)
            ):
                finish(state="superseded", error="CHAT_CHANGED")
                return True
            assignment = oral.fields.get("delegation")
            if (
                not oral.remote_record_id
                and assignment
                and assignment["status"] != "ready"
                and not workflow.data.get("publication_confirmed")
            ):
                finish(state="superseded", error="PUBLICATION_UNCONFIRMED")
                return True
            if oral.remote_record_id:
                require_current_task_evidence(session, oral, settings)
            else:
                current_associations(session, oral.scope, oral.chat_id, settings)
            require_assignment_member(oral)
        record = (
            board.create_task(
                op["payload"]["fields"], op["client_token"], before_send=begin_write
            )
            if op["kind"] == "create_task"
            else board.update_task(
                op["record_id"], op["payload"]["fields"], before_send=begin_write
            )
        )
        verified = board.task(record["record_id"])
        if not verified or not same_fields(
            normalize(verified["fields"]), op["payload"]["fields"]
        ):
            finish(
                state="needs_confirmation",
                record_id=record["record_id"],
                error="WRITE_VERIFY_FAILED",
            )
            return True
        finish(
            state="succeeded",
            record_id=record["record_id"],
            remote=normalize(verified["fields"]),
        )
    except ObsoleteClaim:
        return True
    except BoardProblem as exc:
        # 尚未发出外部写入的来源校验失败：该旧发送计划作废，待新理解重新规划。
        finish(
            state="needs_confirmation",
            if_preparing="superseded",
            error=exc.code,
        )
    except (httpx.HTTPError, FeishuAPIError) as exc:
        finish_transport_failure(op, exc, session_factory=session_factory)
    finally:
        client.close()
    return True


class ConflictResolution(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_conflict_hash: str = Field(min_length=64, max_length=64)
    choice: str = Field(pattern="^(chat|table)$")
    reason: str = Field(min_length=5, max_length=500)


def resolve_conflict(identifier, payload, *, session_factory=SessionLocal):
    from app.repositories.project_analyses import config_scope

    settings, scope = config_scope()
    with session_factory.begin() as session:
        oral = session.get(OralTask, identifier, with_for_update=True)
        if (
            not oral
            or oral.scope != scope
            or oral.chat_id not in settings.allowed_chat_ids
        ):
            raise BoardProblem(404, "TASK_NOT_FOUND", "口头任务不可用")
        if (
            oral.sync_state != "conflict"
            or digest(oral.conflicts) != payload.expected_conflict_hash
        ):
            raise BoardProblem(409, "CONFLICT_CHANGED", "冲突已变化，请刷新")
        remote = session.get(ProjectTask, (scope, oral.remote_record_id))
        if not remote or remote.deleted or remote.fields != oral.conflicts["remote"]:
            raise BoardProblem(409, "SOURCE_CHANGED", "任务表已再次变化，请重新核对")
        require_current_task_evidence(session, oral, settings)
        if (
            oral.conflicts.get("chat_hash", oral.chat_source_hash)
            != oral.chat_source_hash
        ):
            raise BoardProblem(
                409, "SOURCE_CHANGED", "群任务理解已变化，请重新核对冲突"
            )
        before = deepcopy(oral.conflicts)
        oral.base_fields = deepcopy(remote.fields)
        oral.conflicts = {}
        oral.sync_state = "pending"
        if payload.choice == "table":
            from app.services.task_lifecycle import accept_table_resolution

            accept_table_resolution(session, oral, remote.fields, payload.reason)
            workflow = session.get(TaskWorkflow, oral.id)
            oral.applied_chat_fields = (
                projection(oral, workflow)
                if workflow
                else deepcopy(oral.desired_fields)
            )
            oral.applied_chat_hash = oral.chat_source_hash
            oral.sync_state = "synced"
        else:
            # 明确的人工决定更新冲突字段的基线，下一次合并不再次拒绝同一决定。
            oral.applied_chat_fields = {
                **oral.applied_chat_fields,
                **{k: remote.fields.get(k) for k in before["fields"]},
            }
        add_operation(
            session,
            key="resolution:" + uuid4().hex,
            scope=scope,
            chat=oral.chat_id,
            kind="resolution",
            payload={"choice": payload.choice, "reason": payload.reason},
            before=before,
            subject=oral.id,
            record=oral.remote_record_id,
            state="succeeded",
        )
        return {
            "id": str(oral.id),
            "sync_state": oral.sync_state,
            "choice": payload.choice,
        }
