"""同步事务和本地只读查询。一个表的拉取及提交受同一数据库锁保护。"""
import hashlib
import re
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import func, select

from app.db.session import SessionLocal
from app.integrations.feishu.bitable import text_value
from app.integrations.feishu.client import FeishuAPIError
from app.models.task_sync import ProjectTask, TaskChange, TaskSyncState

TEXT_FIELDS = ("任务编号", "项目编号", "任务名称", "负责人", "状态", "来源群ID", "说明")
FIELD_REFRESH_INTERVAL = timedelta(minutes=1)


def scope_for(app_id, config):
    return f"{app_id}/{config.app_token}/{config.tasks_table}"


def normalize(fields):
    """只比较已约定的八个业务字段，忽略接口元数据和空值表示差异。"""
    result = {}
    for key in TEXT_FIELDS:
        value = fields.get(key)
        if value is not None and not isinstance(value, (str, list)):
            raise FeishuAPIError("unexpected_task_field_type")
        if isinstance(value, list) and any(not isinstance(v, dict) or "text" not in v for v in value):
            raise FeishuAPIError("unexpected_task_field_type")
        result[key] = text_value(value)
    deadline = fields.get("截止日期")
    if deadline is not None and (isinstance(deadline, bool) or not isinstance(deadline, (int, float))):
        raise FeishuAPIError("unexpected_deadline_type")
    result["截止日期"] = deadline
    return result


def lock_key(scope):
    return int.from_bytes(hashlib.sha256(scope.encode()).digest()[:8], "big", signed=True)


def read_deadline_field(board):
    """Read the actual field metadata. Unknown or missing date formats cannot schedule a reminder."""
    path = board.path(board.settings.tasks_table) + "/fields"
    token = None
    seen = set()
    while True:
        params = {"page_size": 100}
        if token:
            params["page_token"] = token
        page = board.client.get(path, params)
        if not isinstance(page.get("items"), list) or not isinstance(page.get("has_more"), bool):
            raise FeishuAPIError("invalid_fields_page")
        for field in page["items"]:
            if field.get("field_name") != "截止日期":
                continue
            formatter = (field.get("property") or {}).get("date_formatter")
            if field.get("type") != 5 or not isinstance(formatter, str) or not 0 < len(formatter) <= 100:
                return "unknown", None
            if re.search(r"[Hh]{1,2}:m{1,2}", formatter):
                return "datetime", formatter
            if re.fullmatch(r"[yYMdD年月日./\s-]+", formatter) and re.search(r"[dD]", formatter):
                return "date", formatter
            return "unknown", formatter
        if not page["has_more"]:
            return "unknown", None
        token = page.get("page_token")
        if not token or token in seen:
            raise FeishuAPIError("invalid_pagination")
        seen.add(token)


def refresh_deadline_field(board, state, now):
    if state.deadline_format_checked_at and now - state.deadline_format_checked_at < FIELD_REFRESH_INTERVAL:
        return
    try:
        state.deadline_mode, state.deadline_formatter = read_deadline_field(board)
    except (FeishuAPIError, httpx.HTTPError):
        # Field metadata can have different permissions from records. Continue syncing the task table.
        state.deadline_mode, state.deadline_formatter = "unknown", None
    state.deadline_format_checked_at = now


def sync_once(board, scope):
    # 事务级 advisory lock：进程崩溃/连接断开会释放，远程读取也在锁内，防止迟到快照覆盖新值。
    with SessionLocal.begin() as session:
        if not session.scalar(select(func.pg_try_advisory_xact_lock(lock_key(scope)))):
            return {"state": "busy", "changes": 0}
        state = session.get(TaskSyncState, scope)
        if state is None:
            state = TaskSyncState(scope=scope, scan_count=0)
            session.add(state)
        state.last_attempt_at = datetime.now(timezone.utc)
        refresh_deadline_field(board, state, state.last_attempt_at)
        try:
            records = board.records(board.settings.tasks_table)
            incoming = {}
            for record in records:
                record_id = record.get("record_id")
                if not record_id or record_id in incoming or not isinstance(record.get("fields"), dict):
                    raise FeishuAPIError("invalid_task_snapshot")
                incoming[record_id] = normalize(record["fields"])
        except (FeishuAPIError, httpx.HTTPError) as exc:
            state.error_code = (exc.code if isinstance(exc, FeishuAPIError) else type(exc).__name__)[:100]
            # 未完成整表读取时绝不修改任何任务，也不推进成功时间。
            return {"state": "failed", "error_code": state.error_code, "changes": 0}

        now = datetime.now(timezone.utc)
        existing = {r.record_id: r for r in session.scalars(select(ProjectTask).where(ProjectTask.scope == scope))}
        changes = 0

        def record_change(row, kind, before, after):
            nonlocal changes
            row.changed_at = now
            keys = sorted(k for k in set(before or {}) | set(after or {})
                          if (before or {}).get(k) != (after or {}).get(k))
            session.add(TaskChange(scope=scope, record_id=row.record_id, version=row.version,
                kind=kind, before=before, after=after, changed_fields=keys, observed_at=now))
            changes += 1

        for record_id, fields in incoming.items():
            row = existing.get(record_id)
            if row is None:
                row = ProjectTask(scope=scope, record_id=record_id, fields=fields, version=1,
                                  deleted=False, missing_scans=0, observed_at=now, changed_at=now)
                session.add(row)
                record_change(row, "baseline" if state.last_success_at is None else "created", None, fields)
            elif row.deleted or row.fields != fields:
                before = None if row.deleted else row.fields
                kind = "restored" if row.deleted else "updated"
                row.version += 1
                row.fields = fields
                row.deleted = False
                record_change(row, kind, before, fields)
            row.observed_at, row.missing_scans = now, 0

        for record_id, row in existing.items():
            if record_id not in incoming and not row.deleted:
                row.missing_scans += 1
                # 分页接口不是一致性快照；连续两次完整扫描缺失才标记删除。
                if row.missing_scans >= 2:
                    row.deleted = True
                    row.version += 1
                    record_change(row, "deleted", row.fields, None)
        state.last_success_at, state.error_code = now, None
        state.scan_count += 1
        return {"state": "synced", "tasks": len(incoming), "changes": changes,
                "scan_count": state.scan_count, "deadline_mode": state.deadline_mode}


def read_snapshot(scope, limit=30):
    with SessionLocal.begin() as session:
        # 多条 SELECT 共享一个快照，避免状态时间/任务/变更来自不同提交。
        session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        state = session.get(TaskSyncState, scope)
        tasks = session.scalars(select(ProjectTask).where(
            ProjectTask.scope == scope, ProjectTask.deleted.is_(False)).order_by(ProjectTask.record_id)).all()
        events = session.scalars(select(TaskChange).where(TaskChange.scope == scope)
                                 .order_by(TaskChange.id.desc()).limit(limit)).all()
        last = state.last_success_at if state else None
        age = (datetime.now(timezone.utc) - last).total_seconds() if last else None
        return {
            "tasks": [{"record_id": r.record_id, "fields": r.fields, "version": r.version} for r in tasks],
            "task_sync": {"status": "never_synced" if last is None else
                "error" if state.error_code else "stale" if age > 90 else "current",
                "last_success_at": last, "last_attempt_at": state.last_attempt_at if state else None,
                "error_code": state.error_code if state else None,
                "scan_count": state.scan_count if state else 0,
                "deadline_mode": state.deadline_mode if state else "unknown",
                "deadline_formatter": state.deadline_formatter if state else None,
                "deadline_format_checked_at": state.deadline_format_checked_at if state else None,
                "poll_interval_seconds": 15, "stale_after_seconds": 90},
            "task_changes": [{k: getattr(e, k) for k in (
                "id", "record_id", "version", "kind", "before", "after", "changed_fields", "observed_at")}
                for e in events],
        }
