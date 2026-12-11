"""调查协调器：发现证据变化、合并忙碌期间变化、发布当前版本结果。

锁顺序：调查行 → 分析行。模型调用不在此事务内，Run 的租约/检查点继续由原执行器负责。
"""
from copy import deepcopy
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.db.session import SessionLocal
from app.models.analysis_review import AnalysisReview, ReviewEvent
from app.models.investigation import Investigation, InvestigationEvidence, InvestigationEvent
from app.models.project_analysis import ProjectAnalysis
from app.models.run import Run
from app.models.task_sync import ProjectTask, TaskChange, TaskSyncState
from app.services.investigation_evidence import collect_evidence
from app.services.project_board import BoardProblem


def record_event(session, case, kind, detail):
    session.add(InvestigationEvent(investigation_id=case.id, evidence_version=case.evidence_version,
        kind=kind, detail=detail, created_at=datetime.now(timezone.utc)))
    case.updated_at = datetime.now(timezone.utc)


def ensure_case(session, scope, record_id):
    session.execute(insert(Investigation).values(id=uuid4(), scope=scope, task_record_id=record_id,
        status="waiting_evidence", evidence_version=0, published_version=0).on_conflict_do_nothing(
            index_elements=[Investigation.scope, Investigation.task_record_id]))
    return session.scalar(select(Investigation).where(Investigation.scope == scope,
        Investigation.task_record_id == record_id).with_for_update())


def validate_source(session, case, settings):
    from app.repositories.project_analyses import fresh_state
    task = session.get(ProjectTask, (case.scope, case.task_record_id))
    if not task or task.deleted:
        raise BoardProblem(409, "TASK_REMOVED", "任务已删除或不在本地快照中")
    chat = task.fields.get("来源群ID")
    if chat and chat not in settings.allowed_chat_ids:
        raise BoardProblem(403, "SOURCE_DENIED", "来源群不在授权范围内")
    if not fresh_state(session.get(TaskSyncState, case.scope)):
        raise BoardProblem(409, "TASKS_STALE", "任务同步过期，暂停续查")
    return task


def observe(session, case, settings):
    task = validate_source(session, case, settings)
    context, fingerprint, delta = collect_evidence(session, case, task, settings)
    case.observed_at, case.error_code = datetime.now(timezone.utc), None
    if case.evidence_hash != fingerprint:
        case.evidence_version += 1
        case.evidence_hash = fingerprint
        session.add(InvestigationEvidence(investigation_id=case.id, version=case.evidence_version,
            fingerprint=fingerprint, context=context, delta=delta))
        record_event(session, case, "evidence_changed", delta)
        session.flush()
        return True
    return False


def settle(session, case):
    """过期执行仍保留原结果，但只有证据版本相同的结果能成为事项当前结论。"""
    if not case.active_run_id:
        return
    run = session.get(Run, case.active_run_id)
    if run.status in ("pending", "running"):
        case.status = "investigating"
        return
    analysis = session.get(ProjectAnalysis, run.id)
    if analysis.evidence_version != case.evidence_version:
        record_event(session, case, "result_superseded", {"run_id": str(run.id), "run_evidence_version": analysis.evidence_version})
    elif run.status == "succeeded":
        follow_up = (run.result or {}).get("report", {}).get("follow_up")
        if not follow_up:
            case.status = "needs_attention"
            record_event(session, case, "result_invalid", {"run_id": str(run.id)})
        else:
            case.published_version, case.published_run_id = case.evidence_version, run.id
            case.status = "waiting_evidence" if session.get(AnalysisReview, run.id) else follow_up["disposition"]
            record_event(session, case, "result_published", {"run_id": str(run.id), "status": case.status})
    else:
        case.status = "needs_attention"
        record_event(session, case, "execution_failed", {"run_id": str(run.id), "status": run.status})
    case.active_run_id = None


def previous_context(session, case, current):
    previous = session.scalar(select(Run).join(ProjectAnalysis, ProjectAnalysis.run_id == Run.id)
        .where(ProjectAnalysis.investigation_id == case.id, Run.status == "succeeded")
        .order_by(Run.created_at.desc()).limit(1))
    if not previous or previous.input_data["task"]["fields"].get("来源群ID") != current["task"]["fields"].get("来源群ID"):
        return None
    # 最近一轮可能尚未审核；人工决定应从事项历史查找，不能在自动续查后丢失。
    review = session.scalar(select(AnalysisReview).join(ProjectAnalysis, ProjectAnalysis.run_id == AnalysisReview.run_id)
        .join(Run, Run.id == AnalysisReview.run_id).where(ProjectAnalysis.investigation_id == case.id,
            Run.input_data["task"]["fields"]["来源群ID"].as_string() == (current["task"]["fields"].get("来源群ID") or ""))
        .order_by(ProjectAnalysis.created_at.desc()).limit(1))
    events = session.scalars(select(ReviewEvent).where(ReviewEvent.run_id == review.run_id,
        ReviewEvent.kind == "feedback").order_by(ReviewEvent.created_at.desc()).limit(5)).all() if review else []
    return {"run_id": str(previous.id), "report": previous.result.get("report"),
        "review": {"run_id": str(review.run_id), "decision": review.decision, "feedback": review.feedback} if review else None,
        "feedback": [e.detail for e in reversed(events)]}


def schedule(session, case, trigger):
    if case.active_run_id or not case.evidence_version:
        return None
    existing = session.scalar(select(ProjectAnalysis).where(ProjectAnalysis.investigation_id == case.id,
        ProjectAnalysis.evidence_version == case.evidence_version))
    if existing:
        # 失败版本不无限自动重试；保留原手工重试入口。
        if session.get(Run, existing.run_id).status in ("failed", "needs_attention"):
            case.status = "needs_attention"
        return existing.run_id
    evidence = session.get(InvestigationEvidence, (case.id, case.evidence_version))
    context = deepcopy(evidence.context)
    context["investigation"] = {"id": str(case.id), "evidence_version": case.evidence_version,
        "delta": evidence.delta, "previous": previous_context(session, case, context)}
    run = Run(id=uuid4(), title=f"持续调查 {context['task']['fields'].get('任务编号', '')} · 证据{case.evidence_version}"[:120],
        goal="读取当前调查证据和历史背景，判断新证据是否回答了之前的问题；提交当前结论、后续状态和仍需澄清的问题。",
        kind="project_analysis", input_data=context)
    session.add(run)
    session.flush()
    session.add(ProjectAnalysis(run_id=run.id, change_id=context["change"]["id"], scope=case.scope,
        investigation_id=case.id, evidence_version=case.evidence_version, trigger=trigger, attempts=1))
    case.active_run_id, case.status = run.id, "investigating"
    record_event(session, case, "execution_queued", {"run_id": str(run.id), "trigger": trigger})
    session.flush()
    return run.id


def advance(session, case, settings, trigger="evidence"):
    try:
        observe(session, case, settings)
    except (BoardProblem, ValueError) as exc:
        code = exc.code if isinstance(exc, BoardProblem) else "SOURCE_DENIED"
        if case.error_code != code:
            record_event(session, case, "source_unavailable", {"code": code})
        case.error_code, case.status = code, "source_unavailable"
        return None
    # 恢复同步时由当前 Run/报告重新派生状态，不永久停留在 source_unavailable。
    if case.status == "source_unavailable":
        case.status = "waiting_evidence"
        if case.published_run_id and case.published_version == case.evidence_version:
            published = session.get(Run, case.published_run_id)
            case.status = "waiting_evidence" if session.get(AnalysisReview, published.id) else (published.result or {}).get("report", {}).get("follow_up", {}).get("disposition", "waiting_evidence")
    settle(session, case)
    return schedule(session, case, trigger)


def start_investigation(record_id, *, session_factory=SessionLocal):
    from app.repositories.project_analyses import config_scope
    settings, scope = config_scope()
    with session_factory.begin() as session:
        task = session.get(ProjectTask, (scope, record_id))
        if not task or task.deleted:
            raise BoardProblem(404, "TASK_NOT_FOUND", "任务不存在")
        chat = task.fields.get("来源群ID")
        if chat and chat not in settings.allowed_chat_ids:
            raise BoardProblem(403, "SOURCE_DENIED", "来源群不在授权范围")
        case = ensure_case(session, scope, record_id)
        before = case.evidence_version
        run_id = advance(session, case, settings, "manual" if before == 0 else "evidence")
        if case.error_code:
            raise BoardProblem(409, case.error_code, "来源数据尚不可用，请检查采集器")
        selected_id = run_id or case.active_run_id
        if selected_id is None:
            raise BoardProblem(503, "EXECUTION_MISSING", "调查缺少对应执行，请检查事项状态")
        execution = session.get(ProjectAnalysis, selected_id)
        return {"investigation_id": str(case.id), "evidence_version": case.evidence_version,
            "run_id": str(selected_id), "change_id": execution.change_id,
            "run_evidence_version": execution.evidence_version, "reused": before == case.evidence_version,
            "status": case.status}


def coordinate(*, session_factory=SessionLocal):
    from app.repositories.project_analyses import config_scope
    try:
        settings, scope = config_scope()
    except ValueError:
        return 0
    with session_factory.begin() as session:
        # 语义关联也可为基线任务开启调查，无需先改任务表。
        from app.repositories.conversations import current_associations
        for chat in sorted(settings.allowed_chat_ids):
            try:
                _, _, decisions = current_associations(session, scope, chat, settings)
            except BoardProblem:
                continue
            linked = {link["record_id"] for topic in decisions for link in topic["binding"]["links"]}
            for record_id in sorted(linked):
                session.execute(insert(Investigation).values(id=uuid4(), scope=scope, task_record_id=record_id,
                    status="waiting_evidence", evidence_version=0, published_version=0).on_conflict_do_nothing())
        # 新任务首次基线不自动调查；已发生真实任务变化的对象自动建立事项。
        records = session.scalars(select(ProjectTask.record_id).join(TaskChange,
            (TaskChange.scope == ProjectTask.scope) & (TaskChange.record_id == ProjectTask.record_id)
            & (TaskChange.version == ProjectTask.version)).where(ProjectTask.scope == scope,
                ProjectTask.deleted.is_(False), TaskChange.kind != "baseline",
                ProjectTask.fields["来源群ID"].as_string().in_(["", *settings.allowed_chat_ids]),
                ~select(Investigation.id).where(Investigation.scope == scope,
                    Investigation.task_record_id == ProjectTask.record_id).exists()).limit(20)).all()
        for record_id in records:
            session.execute(insert(Investigation).values(id=uuid4(), scope=scope, task_record_id=record_id,
                status="waiting_evidence", evidence_version=0, published_version=0).on_conflict_do_nothing())
    with session_factory() as session:
        ids = session.scalars(select(Investigation.id).where(Investigation.scope == scope)).all()
    count = 0
    for identifier in ids:
        # 每个事项独立事务，避免一个坏来源阻塞其他事项。
        with session_factory.begin() as session:
            case = session.scalar(select(Investigation).where(Investigation.id == identifier).with_for_update(skip_locked=True))
            if case:
                before = case.evidence_version
                advance(session, case, settings)
                count += case.evidence_version != before
    return count


def assert_current_evidence(session, run):
    """审核与写回再次检查真实本地观测，不能只依赖协调器上次轮询的版本。"""
    from app.repositories.project_analyses import config_scope
    analysis = session.get(ProjectAnalysis, run.id)
    if not analysis or not analysis.investigation_id:
        return
    case = session.get(Investigation, analysis.investigation_id)
    if analysis.evidence_version is None or analysis.evidence_version != case.evidence_version:
        raise BoardProblem(409, "EVIDENCE_SUPERSEDED", "调查已有新证据，请审核最新结论")
    settings, _ = config_scope()
    task = validate_source(session, case, settings)
    _, fingerprint, _ = collect_evidence(session, case, task, settings)
    if fingerprint != case.evidence_hash:
        raise BoardProblem(409, "EVIDENCE_SUPERSEDED", "新证据尚在处理，旧结论不可确认或写回")


def list_investigations(*, session_factory=SessionLocal):
    from app.repositories.project_analyses import config_scope, fresh_state
    settings, scope = config_scope()
    with session_factory() as session:
        cases = session.scalars(select(Investigation).where(Investigation.scope == scope).order_by(Investigation.updated_at.desc()).limit(50)).all()
        result = []
        for case in cases:
            task = session.get(ProjectTask, (scope, case.task_record_id))
            if not task or task.fields.get("来源群ID") and task.fields["来源群ID"] not in settings.allowed_chat_ids:
                continue
            evidence = session.get(InvestigationEvidence, (case.id, case.evidence_version))
            published = session.get(Run, case.published_run_id) if case.published_run_id else None
            if published and published.input_data["task"]["fields"].get("来源群ID") != task.fields.get("来源群ID"):
                published = None
            active = session.get(Run, case.active_run_id) if case.active_run_id else None
            history = session.scalars(select(ProjectAnalysis).where(ProjectAnalysis.investigation_id == case.id).order_by(ProjectAnalysis.created_at.desc()).limit(20)).all()
            events = session.scalars(select(InvestigationEvent).where(InvestigationEvent.investigation_id == case.id).order_by(InvestigationEvent.id.desc()).limit(30)).all()
            result.append({"id": str(case.id), "task_record_id": case.task_record_id, "task": task.fields,
                "status": case.status, "error_code": case.error_code, "evidence_version": case.evidence_version,
                "published_version": case.published_version, "active_run_id": str(active.id) if active else None,
                "active_run_status": active.status if active else None,
                "published_run_id": str(published.id) if published else None,
                "report": (published.result or {}).get("report") if published else None,
                "result_current": bool(published and case.published_version == case.evidence_version and not case.error_code),
                "source_current": fresh_state(session.get(TaskSyncState, scope)),
                "delta": evidence.delta if evidence else None,
                "message_count": len(evidence.context["messages"]) if evidence else 0,
                "observed_at": case.observed_at, "created_at": case.created_at,
                "history": [{"run_id": str(h.run_id), "evidence_version": h.evidence_version, "trigger": h.trigger} for h in history],
                "events": [{"id": e.id, "kind": e.kind, "evidence_version": e.evidence_version,
                            "detail": e.detail, "created_at": e.created_at} for e in events]})
        return result
