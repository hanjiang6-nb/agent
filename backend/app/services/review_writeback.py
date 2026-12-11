"""Worker 消费确认记录。审核事务与外部写入分离，数据库账本约束发送次数。"""
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import select

from app.db.session import SessionLocal
from app.integrations.feishu.bitable import BoardSettings, ProjectBoard
from app.integrations.feishu.client import FeishuAPIError, FeishuClient
from app.integrations.feishu.settings import FeishuSettings
from app.models.analysis_review import AnalysisReview
from app.models.board_write import BoardWrite
from app.models.feishu import FeishuMessage, FeishuSyncCursor
from app.models.run import Run
from app.repositories.analysis_reviews import event, validate_current
from app.repositories.task_sync import normalize, scope_for
from app.services.project_board import BoardProblem, deliver_risk


def preflight(session, run, review, board, settings):
    scope = scope_for(settings.app_id, board.settings)
    if run.input_data["scope"] != scope or review.target != board.settings.app_token + "/" + board.settings.risks_table:
        raise BoardProblem(409, "TARGET_CHANGED", "授权表格发生变化，停止旧目标写入")
    task = run.input_data["task"]
    chat = task["fields"].get("来源群ID")
    if chat and chat not in settings.allowed_chat_ids:
        raise BoardProblem(403, "SOURCE_DENIED", "来源群授权已撤销")
    validate_current(session, run, scope)
    remote = board.task(task["record_id"])
    if not remote or normalize(remote["fields"]) != task["fields"]:
        raise BoardProblem(409, "SOURCE_CHANGED", "飞书任务已变化，请同步后重新分析和审核")
    ids = set(review.risk_fields["证据标识"].splitlines()[1:])
    if ids:
        cursor = session.get(FeishuSyncCursor, (settings.app_id, chat))
        if not cursor or (datetime.now(timezone.utc) - cursor.last_success_at).total_seconds() > 120:
            raise BoardProblem(409, "EVIDENCE_STALE", "群消息同步过期，请恢复同步并重新核对证据")
        frozen = {m["message_id"]: m for m in run.input_data["messages"]}
        for identifier in ids:
            row = session.get(FeishuMessage, (settings.app_id, identifier))
            old = frozen.get(identifier)
            if not row or not old or row.deleted or row.chat_id != chat or row.update_time_ms != old["update_time_ms"] or (row.text or "")[:1000] != old["text"]:
                raise BoardProblem(409, "EVIDENCE_CHANGED", "引用消息已变化或撤回，停止写入")


def process_next_writeback():
    try:
        config, settings = BoardSettings.from_env(), FeishuSettings.from_env()
    except ValueError:
        return False
    with SessionLocal.begin() as session:
        row = session.scalar(select(AnalysisReview).where(AnalysisReview.write_state == "pending",
            AnalysisReview.next_attempt_at <= datetime.now(timezone.utc)).order_by(AnalysisReview.created_at)
            .limit(1).with_for_update(skip_locked=True))
        if not row:
            return False
        row.write_attempts += 1
        client = FeishuClient(settings)
        try:
            board = ProjectBoard(client, config)
            if row.target != config.app_token + "/" + config.risks_table:
                raise BoardProblem(409, "TARGET_CHANGED", "授权表格发生变化，停止旧目标写入")
            ledger = session.get(BoardWrite, (row.target, row.risk_key))
            # 发送意图已落库时优先核验既有写入；不得因任务变化忽略已发生的业务效果。
            may_have_sent = ledger is not None and ledger.state != "ready"
            run = session.get(Run, row.run_id)
            if not may_have_sent and not row.reconcile_only:
                preflight(session, run, row, board, settings)
            result = deliver_risk(board, row.risk_fields, {"run_id": str(row.run_id), "report_hash": row.report_hash},
                                  allow_send=not row.reconcile_only and not may_have_sent)
            row.write_state, row.record_id = "written", result["record_id"]
            row.error_code, row.error_message = None, None
            event(session, row, "written", {"record_id": row.record_id, "reused": result["reused"]})
        except BoardProblem as exc:
            row.write_state = "needs_confirmation" if exc.code in ("WRITE_UNCONFIRMED", "WRITE_IN_PROGRESS") else "blocked"
            row.error_code, row.error_message = exc.code, exc.message
            event(session, row, row.write_state, {"code": exc.code, "message": exc.message})
        except (httpx.HTTPError, FeishuAPIError) as exc:
            # 此处仅为发送前读取/核验失败；POST 的不确定结果由 deliver_risk 单独处理。
            row.error_code = exc.code if isinstance(exc, FeishuAPIError) else type(exc).__name__
            row.error_message = "飞书读取或核验暂不可用，审核决定已保存"
            row.write_state = "failed" if row.write_attempts >= 3 else "pending"
            row.next_attempt_at = datetime.now(timezone.utc) + timedelta(seconds=30)
            event(session, row, "read_failed", {"code": row.error_code, "attempt": row.write_attempts})
        finally:
            client.close()
        row.updated_at = datetime.now(timezone.utc)
        return True
