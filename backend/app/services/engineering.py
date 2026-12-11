"""Engineering workbench: immutable inputs, explicit release gates, real metrics."""

from copy import deepcopy
from datetime import datetime, timezone, timedelta
from uuid import UUID, uuid4, uuid5, NAMESPACE_URL
import re
from sqlalchemy import select, func
from sqlalchemy.dialects.postgresql import insert
from app.db.session import SessionLocal
from app.models.engineering import (
    EngineeringSkill as Skill,
    EngineeringSkillVersion as Version,
    EngineeringDocument as Document,
    EngineeringDocumentVersion as DocumentVersion,
    EngineeringExecution as Execution,
    EngineeringReviewEvent as Review,
)
from app.models.run import Run, RUN_STATUSES
from app.models.feishu import FeishuMessage, FeishuSyncCursor
from app.models.task_sync import ProjectTask, TaskSyncState
from app.integrations.feishu.bitable import text_value
from app.repositories.project_analyses import config_scope
from app.repositories.analysis_reviews import digest
from app.services.business_context import build_business_context
from app.services.project_board import BoardProblem


def scope_for(chat=None):
    settings, scope = config_scope()
    if chat is not None and chat not in settings.allowed_chat_ids:
        raise BoardProblem(403, "SOURCE_DENIED", "该项目群不在授权范围内")
    return settings, scope


def require(session, model, identifier, scope, lock=False):
    row = session.get(model, identifier, with_for_update=lock)
    if not row or row.scope != scope:
        raise BoardProblem(404, "NOT_FOUND", "记录不存在或不可访问")
    return row


def revision_matches(actual, expected):
    if actual != expected:
        raise BoardProblem(409, "VERSION_CONFLICT", "内容已被更新，请刷新后再提交")


def version_data(v):
    return {
        "version": v.version,
        "name": v.name,
        "description": v.description,
        "prompt": v.prompt,
        "sections": v.sections,
        "digest": v.digest,
        "created_at": v.created_at,
    }


def list_skills(*, session_factory=SessionLocal):
    _, scope = scope_for()
    with session_factory() as session:
        result = []
        for row in session.scalars(
            select(Skill)
            .where(Skill.scope == scope)
            .order_by(Skill.created_at)
            .limit(100)
        ):
            versions = session.scalars(
                select(Version)
                .where(Version.skill_id == row.id)
                .order_by(Version.version.desc())
            ).all()
            result.append(
                {
                    "id": row.id,
                    "slug": row.slug,
                    "revision": row.revision,
                    "published_version": row.published_version,
                    "versions": [version_data(v) for v in versions],
                }
            )
        return result


def save_skill(payload, actor, *, session_factory=SessionLocal):
    _, scope = scope_for()
    with session_factory.begin() as session:
        session.execute(
            insert(Skill)
            .values(id=uuid4(), scope=scope, slug=payload.slug, revision=0)
            .on_conflict_do_nothing(index_elements=[Skill.scope, Skill.slug])
        )
        row = session.scalar(
            select(Skill)
            .where(Skill.scope == scope, Skill.slug == payload.slug)
            .with_for_update()
        )
        revision_matches(row.revision, payload.expected_revision)
        spec = payload.model_dump(exclude={"expected_revision", "slug"})
        row.revision += 1
        session.add(
            Version(
                skill_id=row.id,
                version=row.revision,
                **spec,
                digest=digest(spec),
                author=actor,
            )
        )
        session.flush()
        return {"id": row.id, "revision": row.revision}


def publish_skill(identifier, payload, *, session_factory=SessionLocal):
    _, scope = scope_for()
    with session_factory.begin() as session:
        row = require(session, Skill, identifier, scope, True)
        revision_matches(row.revision, payload.expected_revision)
        revision_matches(row.published_version, payload.expected_published_version)
        if not session.get(Version, (row.id, payload.version)):
            raise BoardProblem(404, "VERSION_NOT_FOUND", "Skill 版本不存在")
        accepted = session.scalar(
            select(Execution.run_id)
            .join(Run, Run.id == Execution.run_id)
            .where(
                Execution.scope == scope,
                Execution.skill_id == row.id,
                Execution.skill_version == payload.version,
                Execution.verdict == "accepted",
                Run.status == "succeeded",
            )
            .limit(1)
        )
        if not accepted:
            raise BoardProblem(
                409, "RELEASE_GATE", "发布前需要该版本真实执行成功，并通过人工验收"
            )
        row.published_version = payload.version
        return {"id": row.id, "published_version": row.published_version}


def save_document(identifier, payload, actor, *, session_factory=SessionLocal):
    _, scope = scope_for(payload.chat_id)
    with session_factory.begin() as session:
        session.execute(
            insert(Document)
            .values(
                id=identifier,
                scope=scope,
                chat_id=payload.chat_id,
                revision=0,
                state="active",
            )
            .on_conflict_do_nothing(index_elements=[Document.id])
        )
        row = require(session, Document, identifier, scope, True)
        if row.chat_id != payload.chat_id:
            raise BoardProblem(
                409, "PROJECT_IMMUTABLE", "文档不能跨项目移动，请另建文档"
            )
        revision_matches(row.revision, payload.expected_revision)
        row.revision += 1
        row.state = payload.state
        session.add(
            DocumentVersion(
                document_id=row.id,
                version=row.revision,
                title=payload.title,
                content=payload.content,
                digest=digest(payload.content),
                author=actor,
            )
        )
        return {"id": row.id, "revision": row.revision, "state": row.state}


def list_documents(chat, *, session_factory=SessionLocal):
    _, scope = scope_for(chat)
    with session_factory() as session:
        return [
            {
                "id": d.id,
                "revision": d.revision,
                "state": d.state,
                "title": v.title,
                "characters": len(v.content),
                "digest": v.digest,
                "updated_at": v.created_at,
            }
            for d, v in session.execute(
                select(Document, DocumentVersion)
                .join(
                    DocumentVersion,
                    (DocumentVersion.document_id == Document.id)
                    & (DocumentVersion.version == Document.revision),
                )
                .where(Document.scope == scope, Document.chat_id == chat)
                .order_by(DocumentVersion.created_at.desc())
                .limit(100)
            )
        ]


def get_document(identifier, version=None, *, session_factory=SessionLocal):
    _, scope = scope_for()
    with session_factory() as session:
        d = require(session, Document, identifier, scope)
        scope_for(d.chat_id)
        v = session.get(DocumentVersion, (d.id, version or d.revision))
        if not v:
            raise BoardProblem(404, "VERSION_NOT_FOUND", "知识版本不存在")
        return {
            "id": d.id,
            "chat_id": d.chat_id,
            "revision": d.revision,
            "version": v.version,
            "title": v.title,
            "content": v.content,
            "state": d.state,
            "digest": v.digest,
        }


def terms(text):
    text = text.lower()
    latin = re.findall(r"[a-z0-9_-]{2,}", text)
    chinese = re.findall(r"[\u4e00-\u9fff]+", text)
    return set(latin + [s[i : i + 2] for s in chinese for i in range(len(s) - 1)])


def knowledge_snapshot(session, scope, chat, query):
    tokens = terms(query)
    chunks = []
    for d, v in session.execute(
        select(Document, DocumentVersion)
        .join(
            DocumentVersion,
            (DocumentVersion.document_id == Document.id)
            & (DocumentVersion.version == Document.revision),
        )
        .where(
            Document.scope == scope,
            Document.chat_id == chat,
            Document.state == "active",
        )
        .order_by(Document.id)
        .limit(100)
    ):
        for offset in range(0, len(v.content), 850):
            text = v.content[offset : offset + 1000]
            score = len(tokens & terms(v.title + " " + text))
            if score:
                chunks.append(
                    (
                        score,
                        f"knowledge:{d.id}:v{v.version}:{offset}",
                        {
                            "title": v.title,
                            "evidence_type": "historical_reference",
                            "allowed_use": "说明设计或历史记录，不能证明当前发布或测试通过",
                            "text": text,
                            "version": v.version,
                            "digest": v.digest,
                        },
                    )
                )
    chunks.sort(key=lambda x: (-x[0], x[1]))
    return {key: value for _, key, value in chunks[:8]}


def capture_inputs(session, settings, scope, chat, goal, spec):
    from app.models.dialogue import QuestionSession, QuestionTurn
    from app.models.private_chat import PrivateChannel
    from app.models.sync_operation import SyncOperation

    sources = {
        "contract:runtime": {
            "title": "当前运行契约（由 ORM 模型和平台策略提供）",
            "evidence_type": "implementation_contract",
            "run_statuses": list(RUN_STATUSES),
            "verification": "本工具不执行测试、不读取流水线实时状态；未提供本次发布的验证证据。failure 是 JSON 错误详情，不是失败次数。",
            "tables": {
                f"{model.__table__.schema}.{model.__table__.name}": list(
                    model.__table__.columns.keys()
                )
                for model in (
                    Run,
                    FeishuMessage,
                    PrivateChannel,
                    QuestionSession,
                    QuestionTurn,
                    SyncOperation,
                )
            },
            "private_access": "管理员先验证项目成员并授权绑定私聊；没有有效 private_channels 记录的私聊不会自动授权或进入问答。撤销使用 state=revoked，保留审计。",
            "context": "Run.input_data 冻结上下文；QuestionSession 按 actor、channel、项目和 delivery_chat_id 隔离。不存在 assistant_dialogue 数据表或 context_snapshot 字段。",
            "recovery": "model_ready 和 completed 检查点可恢复；工具阶段接管进入 needs_attention，不能承诺任意阶段均自动成功。",
            "rollback": "先停止或排空写入者，验证备份与兼容性；优先回退兼容旧镜像并保留数据库。恢复数据库是经批准的人工操作，可能丢失备份后的数据，禁止直接覆盖在线数据库。",
            "quality": "知识文档与任务表可能落后；文档中的历史测试通过不证明当前版本通过。没有来源的路径、表名、字段、状态和执行结果应明确待核实。",
        }
    }
    for m in session.scalars(
        select(FeishuMessage)
        .where(
            FeishuMessage.app_id == settings.app_id,
            FeishuMessage.chat_id == chat,
            FeishuMessage.deleted.is_(False),
            FeishuMessage.sender_type == "user",
        )
        .order_by(FeishuMessage.create_time_ms.desc())
        .limit(30)
    ):
        if m.text:
            sources["message:" + m.message_id] = {
                "evidence_type": "reported_statement",
                "text": m.text[:2000],
                "time_ms": m.create_time_ms,
                "observation": m.last_observation_id,
            }
    for t in session.scalars(
        select(ProjectTask).where(
            ProjectTask.scope == scope, ProjectTask.deleted.is_(False)
        )
    ):
        if text_value(t.fields.get("来源群ID")) == chat:
            sources["task:" + t.record_id] = {
                "evidence_type": "recorded_task_state",
                "fields": deepcopy(t.fields),
                "version": t.version,
            }
            if sum(k.startswith("task:") for k in sources) >= 60:
                break
    business = build_business_context(session, scope, chat)
    for d in business["responsibilities"]:
        sources["duty:" + str(d["id"])] = {
            **d,
            "evidence_type": "recorded_responsibility",
        }
    knowledge = knowledge_snapshot(
        session, scope, chat, goal + " " + spec["name"] + " " + spec["description"]
    )
    sources.update(knowledge)
    if len(sources) == 1:
        raise BoardProblem(
            409, "NO_EVIDENCE", "当前项目没有消息、任务或相关知识，请先同步真实来源"
        )
    sync = session.get(TaskSyncState, scope)
    cursor = session.get(FeishuSyncCursor, (settings.app_id, chat))
    now = datetime.now(timezone.utc)
    stale = (
        not sync
        or not sync.last_success_at
        or now - sync.last_success_at > timedelta(minutes=3)
    )
    stale = (
        stale
        or not cursor
        or not cursor.last_success_at
        or now - cursor.last_success_at > timedelta(minutes=3)
    )
    return {
        "captured_at": now.isoformat(),
        "stale": stale,
        "sources": sources,
        "knowledge_keys": list(knowledge),
        "source_hash": digest(sources),
    }


def start_execution(payload, actor, *, session_factory=SessionLocal):
    settings, scope = scope_for(payload.chat_id)
    identifier = uuid5(NAMESPACE_URL, scope + actor + str(payload.request_id))
    request_hash = digest(payload.model_dump(mode="json"))
    with session_factory.begin() as session:
        old = session.get(Execution, identifier)
        if old:
            if old.request_hash != request_hash or old.actor != actor:
                raise BoardProblem(
                    409, "IDEMPOTENCY_CONFLICT", "同一请求号不能用于不同输入"
                )
            return {"run_id": old.run_id, "reused": True}
        skill = require(session, Skill, payload.skill_id, scope, True)
        v = session.get(Version, (skill.id, payload.version))
        if not v:
            raise BoardProblem(404, "VERSION_NOT_FOUND", "Skill 版本不存在")
        if payload.retry_of:
            prior = require(session, Execution, payload.retry_of, scope, True)
            if prior.actor != actor or session.get(Run, prior.run_id).status not in {
                "failed",
                "needs_attention",
            }:
                raise BoardProblem(
                    409, "RETRY_DENIED", "只允许重试本人已终止的失败执行"
                )
            if (
                prior.skill_id != skill.id
                or prior.skill_version != v.version
                or prior.chat_id != payload.chat_id
            ):
                raise BoardProblem(
                    409, "RETRY_INPUT_CHANGED", "重试须保留原 Skill 版本和项目"
                )
        spec = version_data(v)
        spec.pop("created_at")
        context = {
            "artifact_contract": {
                "test-plan": "test_plan_v1",
                "release-readiness": "release_checklist_v1",
            }.get(skill.slug, "narrative_v1"),
            "scope": scope,
            "chat_id": payload.chat_id,
            "actor": actor,
            "skill_id": str(skill.id),
            "skill": spec,
            **capture_inputs(
                session, settings, scope, payload.chat_id, payload.goal, spec
            ),
        }
        inserted = session.execute(
            insert(Run)
            .values(
                id=identifier,
                kind="engineering_skill",
                goal=payload.goal,
                title=v.name,
                input_data=context,
            )
            .on_conflict_do_nothing(index_elements=[Run.id])
            .returning(Run.id)
        ).scalar_one_or_none()
        if inserted:
            session.add(
                Execution(
                    run_id=identifier,
                    scope=scope,
                    actor=actor,
                    request_id=payload.request_id,
                    request_hash=request_hash,
                    skill_id=skill.id,
                    skill_version=v.version,
                    chat_id=payload.chat_id,
                    review_revision=0,
                    retry_of=payload.retry_of,
                )
            )
        else:
            old = session.get(Execution, identifier)
            if not old or old.request_hash != request_hash or old.actor != actor:
                raise BoardProblem(
                    409, "IDEMPOTENCY_CONFLICT", "请求号已被其他输入占用"
                )
        return {"run_id": identifier, "reused": not bool(inserted)}


def execution_view(e, r, detail=False):
    result = {
        "run_id": r.id,
        "skill_id": e.skill_id,
        "skill_version": e.skill_version,
        "name": r.title,
        "goal": r.goal,
        "chat_id": e.chat_id,
        "status": r.status,
        "created_at": r.created_at,
        "finished_at": r.finished_at,
        "duration_seconds": (
            (r.finished_at - r.started_at).total_seconds()
            if r.finished_at and r.started_at
            else None
        ),
        "review_revision": e.review_revision,
        "verdict": e.verdict,
        "feedback": e.feedback,
        "retry_of": e.retry_of,
        "error": r.error,
        "phase": (r.checkpoint or {}).get("phase"),
        "execution_version": r.execution_version,
    }
    if detail:
        result.update(
            result=r.result,
            snapshot=r.input_data,
            failure=r.failure,
            steps=(r.result or {}).get("steps")
            or (r.checkpoint or {}).get("steps", []),
        )
    return result


def list_executions(actor, *, session_factory=SessionLocal):
    settings, scope = scope_for()
    with session_factory() as session:
        return [
            execution_view(e, r)
            for e, r in session.execute(
                select(Execution, Run)
                .join(Run, Run.id == Execution.run_id)
                .where(
                    Execution.scope == scope,
                    Execution.actor == actor,
                    Execution.chat_id.in_(settings.allowed_chat_ids),
                )
                .order_by(Run.created_at.desc())
                .limit(100)
            )
        ]


def get_execution(identifier, actor, *, session_factory=SessionLocal):
    _, scope = scope_for()
    with session_factory() as session:
        e = require(session, Execution, identifier, scope)
        if e.actor != actor:
            raise BoardProblem(404, "NOT_FOUND", "执行不存在或不可访问")
        scope_for(e.chat_id)
        result = execution_view(e, session.get(Run, identifier), True)
        result["review_history"] = [
            {
                "revision": x.revision,
                "verdict": x.verdict,
                "feedback": x.feedback,
                "created_at": x.created_at,
            }
            for x in session.scalars(
                select(Review)
                .where(Review.run_id == identifier)
                .order_by(Review.revision)
            )
        ]
        return result


def review_execution(identifier, payload, actor, *, session_factory=SessionLocal):
    _, scope = scope_for()
    with session_factory.begin() as session:
        skill_id = session.scalar(
            select(Execution.skill_id).where(
                Execution.run_id == identifier,
                Execution.scope == scope,
                Execution.actor == actor,
            )
        )
        if skill_id is None:
            raise BoardProblem(404, "NOT_FOUND", "执行不存在或不可访问")
        # Publication and review always lock the Skill first, so withdrawing the
        # last acceptance cannot race a publication or deadlock with it.
        skill = require(session, Skill, skill_id, scope, True)
        e = require(session, Execution, identifier, scope, True)
        scope_for(e.chat_id)
        if e.actor != actor:
            raise BoardProblem(404, "NOT_FOUND", "执行不存在或不可访问")
        revision_matches(e.review_revision, payload.expected_revision)
        r = session.get(Run, identifier)
        if r.status != "succeeded" or not (r.result or {}).get("artifact"):
            raise BoardProblem(
                409, "REVIEW_NOT_READY", "执行成功且产物校验通过后才能验收"
            )
        e.review_revision += 1
        e.verdict, e.feedback = payload.verdict, payload.feedback
        session.add(
            Review(
                run_id=e.run_id,
                revision=e.review_revision,
                verdict=e.verdict,
                feedback=e.feedback,
                actor=actor,
            )
        )
        session.flush()
        if payload.verdict == "rejected" and skill.published_version == e.skill_version:
            remaining = session.scalar(
                select(Execution.run_id)
                .where(
                    Execution.skill_id == skill.id,
                    Execution.skill_version == e.skill_version,
                    Execution.verdict == "accepted",
                )
                .limit(1)
            )
            if not remaining:
                skill.published_version = None
        return {"revision": e.review_revision, "verdict": e.verdict}


def metrics(actor, *, session_factory=SessionLocal):
    settings, scope = scope_for()
    with session_factory() as session:
        rows = session.execute(
            select(Execution, Run)
            .join(Run, Run.id == Execution.run_id)
            .where(
                Execution.scope == scope,
                Execution.actor == actor,
                Execution.chat_id.in_(settings.allowed_chat_ids),
                Run.created_at >= func.now() - timedelta(days=7),
            )
        ).all()
        counts = {
            k: sum(r.status == k for _, r in rows)
            for k in ("pending", "running", "succeeded", "failed", "needs_attention")
        }
        ended = counts["succeeded"] + counts["failed"] + counts["needs_attention"]
        durations = sorted(
            (r.finished_at - r.started_at).total_seconds()
            for _, r in rows
            if r.finished_at and r.started_at
        )
        accepted = sum(e.verdict == "accepted" for e, _ in rows)
        reviewed = sum(e.verdict is not None for e, _ in rows)
        return {
            "window_days": 7,
            "total": len(rows),
            "statuses": counts,
            "terminal_count": ended,
            "success_rate": round(counts["succeeded"] / ended, 4) if ended else None,
            "p95_execution_seconds": (
                durations[max(0, (95 * len(durations) + 99) // 100 - 1)]
                if durations
                else None
            ),
            "reviewed": reviewed,
            "accepted": accepted,
            "acceptance_rate": round(accepted / reviewed, 4) if reviewed else None,
            "retry_runs": sum(e.retry_of is not None for e, _ in rows),
            "versions": [
                {
                    "skill_id": str(skill),
                    "version": version,
                    "runs": sum(
                        e.skill_id == skill and e.skill_version == version
                        for e, _ in rows
                    ),
                    "accepted": sum(
                        e.skill_id == skill
                        and e.skill_version == version
                        and e.verdict == "accepted"
                        for e, _ in rows
                    ),
                }
                for skill, version in sorted(
                    {(e.skill_id, e.skill_version) for e, _ in rows}, key=str
                )
            ],
        }
