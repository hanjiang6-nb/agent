"""人工决定不可覆盖；同一分析串行提交，反馈追加保存。"""
import hashlib
import json
from datetime import datetime, timezone
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select

from app.db.session import SessionLocal
from app.integrations.feishu.bitable import BoardSettings, ProjectBoard
from app.models.analysis_review import AnalysisReview, ReviewEvent
from app.models.project_analysis import ProjectAnalysis
from app.models.run import Run
from app.models.task_sync import ProjectTask, TaskSyncState
from app.models.investigation import Investigation
from app.services.project_board import BoardProblem


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


class ReviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    decision: Literal["confirmed", "rejected"]
    expected_report_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    expected_task_version: int = Field(ge=1)
    feedback: str = Field(min_length=5, max_length=1500)
    selected_findings: list[int] = Field(default_factory=list, max_length=4)
    summary: str = Field(default="", max_length=1800)
    level: Literal["低", "中", "高"] = "低"

    @model_validator(mode="after")
    def decision_fields(self):
        self.selected_findings = sorted(set(self.selected_findings))
        if self.decision == "confirmed" and (not self.selected_findings or len(self.summary) < 5):
            raise ValueError("确认时必须选择发现并填写至少五字的风险说明")
        if self.decision == "rejected" and (self.selected_findings or self.summary):
            raise ValueError("驳回不包含写入内容")
        return self


class FeedbackInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    request_id: UUID
    text: str = Field(min_length=2, max_length=1500)


def event(session, review, kind, detail, *, actor="system", request_id=None):
    session.add(ReviewEvent(run_id=review.run_id, kind=kind, actor=actor, detail=detail,
        request_id=request_id, created_at=datetime.now(timezone.utc)))


def authorized_run(session, run_id, *, lock=True):
    from app.repositories.project_analyses import config_scope
    settings, scope = config_scope()
    query = select(ProjectAnalysis).where(ProjectAnalysis.run_id == run_id, ProjectAnalysis.scope == scope)
    metadata = session.scalar(query)
    if lock and metadata and metadata.investigation_id:
        session.scalar(select(Investigation).where(Investigation.id == metadata.investigation_id).with_for_update())
    item = session.scalar(query.with_for_update() if lock else query)
    if not item:
        raise BoardProblem(404, "ANALYSIS_NOT_FOUND", "分析不存在")
    run = session.get(Run, run_id)
    chat = run.input_data["task"]["fields"].get("来源群ID")
    if chat and chat not in settings.allowed_chat_ids:
        raise BoardProblem(403, "SOURCE_DENIED", "分析来源群已不在授权范围")
    return run, settings, scope


def validate_current(session, run, scope):
    from app.repositories.project_analyses import fresh_state
    frozen = run.input_data["task"]
    task = session.get(ProjectTask, (scope, frozen["record_id"]))
    if not task or task.deleted or task.version != frozen["version"]:
        raise BoardProblem(409, "SUPERSEDED", "任务已变化，请分析并审核最新版本")
    if not fresh_state(session.get(TaskSyncState, scope)):
        raise BoardProblem(409, "STALE_SNAPSHOT", "任务同步已过期，请恢复同步后再操作")
    from app.repositories.investigations import assert_current_evidence
    assert_current_evidence(session, run)


def view(session, review):
    if not review:
        return None
    events = session.scalars(select(ReviewEvent).where(ReviewEvent.run_id == review.run_id)
        .order_by(ReviewEvent.created_at, ReviewEvent.id)).all()
    config = BoardSettings.from_env()
    current_target = config.app_token + "/" + config.risks_table
    url = ProjectBoard(None, config).url(config.risks_table) + "&record=" + review.record_id if review.record_id and review.target == current_target else None
    return {name: getattr(review, name) for name in ("run_id", "decision", "feedback", "actor",
        "selected_findings", "risk_key", "write_state", "write_attempts", "record_id", "error_code",
        "error_message", "created_at", "updated_at")} | {"risk_url": url, "risk_fields": review.risk_fields,
        "events": [{"id": str(e.id), "kind": e.kind, "actor": e.actor, "detail": e.detail,
                    "created_at": e.created_at} for e in events]}


def submit_review(run_id, payload):
    payload_hash = digest(payload.model_dump(mode="json"))
    with SessionLocal.begin() as session:
        run, settings, scope = authorized_run(session, run_id)
        existing = session.get(AnalysisReview, run_id)
        if existing:
            if existing.payload_hash != payload_hash:
                raise BoardProblem(409, "REVIEW_CONFLICT", "该分析已有审核决定，不能覆盖；可追加反馈")
            return {"review": view(session, existing), "reused": True}
        report = (run.result or {}).get("report")
        if run.status != "succeeded" or not report:
            raise BoardProblem(409, "NOT_REVIEWABLE", "只有成功的分析可以审核")
        if digest(report) != payload.expected_report_hash or run.input_data["task"]["version"] != payload.expected_task_version:
            raise BoardProblem(409, "REVIEW_VERSION_CONFLICT", "所见结果与服务端不同，请刷新后重新核对")
        fields, target, key = None, None, None
        if payload.decision == "confirmed":
            validate_current(session, run, scope)
            if any(i < 0 or i >= len(report["findings"]) for i in payload.selected_findings):
                raise BoardProblem(422, "INVALID_FINDING", "所选发现不存在")
            task = run.input_data["task"]
            project = task["fields"].get("项目编号")
            if not project:
                raise BoardProblem(422, "PROJECT_REQUIRED", "任务必须填写项目编号")
            ids = sorted({e["id"] for i in payload.selected_findings for e in report["findings"][i]["evidence"] if e["source"] == "message"})
            config = BoardSettings.from_env()
            target, key = config.app_token + "/" + config.risks_table, "REVIEW-" + run_id.hex
            fields = {"风险编号": key, "项目编号": project, "关联任务记录ID": task["record_id"],
                "风险说明": payload.summary, "风险等级": payload.level,
                "证据来源": "任务表与群消息" if ids else "任务表",
                "证据标识": "\n".join([task["record_id"], *ids]), "处理状态": "已确认",
                "人工反馈": "工作台审核（local_operator）：" + payload.feedback}
        row = AnalysisReview(run_id=run_id, decision=payload.decision, payload_hash=payload_hash,
            report_hash=payload.expected_report_hash, feedback=payload.feedback, actor="local_operator",
            selected_findings=payload.selected_findings, target=target, risk_key=key, risk_fields=fields,
            write_state="pending" if fields else "not_required", write_attempts=0, reconcile_only=False)
        session.add(row)
        session.flush()
        event(session, row, payload.decision, {"feedback": payload.feedback, "selected_findings": payload.selected_findings}, actor="local_operator")
        analysis = session.get(ProjectAnalysis, run_id)
        if analysis.investigation_id:
            case = session.get(Investigation, analysis.investigation_id)
            if case.published_run_id == run_id and case.published_version == case.evidence_version:
                from app.repositories.investigations import record_event
                case.status = "waiting_evidence"
                record_event(session, case, "human_reviewed", {"run_id": str(run_id), "decision": payload.decision})
        session.flush()
        return {"review": view(session, row), "reused": False}


def append_feedback(run_id, payload):
    with SessionLocal.begin() as session:
        authorized_run(session, run_id)
        row = session.scalar(select(AnalysisReview).where(AnalysisReview.run_id == run_id).with_for_update())
        if not row:
            raise BoardProblem(409, "REVIEW_REQUIRED", "请先确认或驳回，再追加反馈")
        prior = session.scalar(select(ReviewEvent).where(ReviewEvent.run_id == run_id, ReviewEvent.request_id == payload.request_id))
        if prior:
            if prior.detail != {"text": payload.text}:
                raise BoardProblem(409, "FEEDBACK_CONFLICT", "同一反馈请求标识不能用于不同内容")
        else:
            event(session, row, "feedback", {"text": payload.text}, actor="local_operator", request_id=payload.request_id)
            row.updated_at = datetime.now(timezone.utc)
            session.flush()
        return {"review": view(session, row), "reused": bool(prior)}


def retry_writeback(run_id):
    with SessionLocal.begin() as session:
        authorized_run(session, run_id)
        row = session.scalar(select(AnalysisReview).where(AnalysisReview.run_id == run_id).with_for_update())
        if not row or row.decision != "confirmed" or row.write_state not in ("failed", "needs_confirmation"):
            raise BoardProblem(409, "WRITE_RETRY_DENIED", "当前状态无需重试；被阻止的旧结论需重新分析")
        row.reconcile_only = row.write_state == "needs_confirmation"
        row.write_state, row.write_attempts = "pending", 0
        row.next_attempt_at = row.updated_at = datetime.now(timezone.utc)
        event(session, row, "requeued", {"reconcile_only": row.reconcile_only}, actor="local_operator")
        session.flush()
        return {"review": view(session, row)}
