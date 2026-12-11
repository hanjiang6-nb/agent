"""分析 API 的查询与重试；新执行统一由调查协调器创建。"""
from datetime import datetime, timezone

from sqlalchemy import select

from app.db.session import SessionLocal
from app.integrations.feishu.bitable import BoardSettings
from app.integrations.feishu.settings import FeishuSettings
from app.models.project_analysis import ProjectAnalysis
from app.models.run import Run
from app.models.task_sync import ProjectTask
from app.models.investigation import Investigation
from app.repositories.task_sync import scope_for
from app.services.project_board import BoardProblem


def config_scope():
    settings = FeishuSettings.from_env()
    return settings, scope_for(settings.app_id, BoardSettings.from_env())


def fresh_state(state):
    return bool(state and state.last_success_at and not state.error_code
                and (datetime.now(timezone.utc) - state.last_success_at).total_seconds() <= 90)


def request_analysis(record_id):
    from app.repositories.investigations import start_investigation
    return start_investigation(record_id)


def dispatch_changes(limit=5):
    """兼容原入口；任务变化和消息变化统一交给调查协调器。"""
    from app.repositories.investigations import coordinate
    return coordinate()


def list_analyses(limit=30):
    from app.models.analysis_review import AnalysisReview
    from app.repositories.analysis_reviews import digest, view
    settings, scope = config_scope()
    with SessionLocal() as session:
        pairs = session.execute(select(ProjectAnalysis, Run).join(Run, Run.id == ProjectAnalysis.run_id)
            .where(ProjectAnalysis.scope == scope).order_by(ProjectAnalysis.created_at.desc()).limit(limit)).all()
        result = []
        for item, run in pairs:
            context = run.input_data
            chat = context["task"]["fields"].get("来源群ID")
            if chat and chat not in settings.allowed_chat_ids:
                continue
            current = session.get(ProjectTask, (scope, context["task"]["record_id"]))
            review = session.get(AnalysisReview, run.id)
            case = session.get(Investigation, item.investigation_id) if item.investigation_id else None
            result.append({"run_id": str(run.id), "change_id": item.change_id, "trigger": item.trigger,
                "attempts": item.attempts, "status": run.status, "error": run.error,
                "created_at": item.created_at, "finished_at": run.finished_at,
                "task": context["task"], "coverage": context["coverage"],
                "evidence": {"task": context["task"], "messages": context["messages"],
                    "associations": context.get("associations", []), "association_run_id": context.get("association_run_id")},
                "investigation_id": str(case.id) if case else None, "evidence_version": item.evidence_version,
                "superseded": not current or current.deleted or current.version != context["task"]["version"] or bool(case and (item.evidence_version != case.evidence_version or case.error_code)),
                "report": run.result.get("report") if run.result else None,
                "rounds": run.result.get("rounds") if run.result else None,
                "tools": [t["name"] for t in run.result.get("tool_trace", [])] if run.result else [],
                "report_hash": digest(run.result["report"]) if run.result and run.result.get("report") else None,
                "review": view(session, review),
                "review_status": review.decision if review else "pending_review" if run.status == "succeeded" else None})
        return result


def retry_analysis(run_id):
    from app.repositories.analysis_reviews import authorized_run
    from app.repositories.investigations import assert_current_evidence, record_event
    settings, scope = config_scope()
    with SessionLocal.begin() as session:
        authorized_run(session, run_id)
        item = session.scalar(select(ProjectAnalysis).where(ProjectAnalysis.scope == scope,
                    ProjectAnalysis.run_id == run_id).with_for_update())
        if not item:
            raise BoardProblem(404, "ANALYSIS_NOT_FOUND", "分析不存在")
        run = session.scalar(select(Run).where(Run.id == run_id).with_for_update())
        chat = run.input_data["task"]["fields"].get("来源群ID")
        if chat and chat not in settings.allowed_chat_ids:
            raise BoardProblem(403, "SOURCE_DENIED", "分析来源群已不在授权范围内")
        if run.status not in ("failed", "needs_attention") or item.attempts >= 3:
            raise BoardProblem(409, "RETRY_DENIED", "仅失败或待处理分析允许重试，最多执行三次")
        task = session.get(ProjectTask, (scope, run.input_data["task"]["record_id"]))
        if not task or task.deleted or task.version != run.input_data["task"]["version"]:
            raise BoardProblem(409, "SUPERSEDED", "任务已变化，请分析最新版本")
        assert_current_evidence(session, run)
        if item.investigation_id:
            case = session.get(Investigation, item.investigation_id)
            if case.active_run_id and case.active_run_id != run_id:
                raise BoardProblem(409, "INVESTIGATION_BUSY", "该事项正在执行另一轮调查")
            case.active_run_id, case.status = run_id, "investigating"
            record_event(session, case, "execution_retried", {"run_id": str(run_id)})
        # 此类型只拥有读取冻结证据的工具，清空检查点重跑不会产生外部写入。
        run.status, run.error, run.result, run.checkpoint = "pending", None, None, None
        run.worker_id, run.lease_expires_at, run.finished_at = None, None, None
        item.attempts += 1
        return {"run_id": str(run.id), "attempts": item.attempts, "status": "pending"}
