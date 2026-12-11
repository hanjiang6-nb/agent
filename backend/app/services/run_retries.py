"""Durable retry coordination; aggregate locks serialize retries with user actions."""

from copy import deepcopy
from uuid import uuid4
from sqlalchemy import select, func
from app.db.session import SessionLocal
from app.models.run import Run
from app.models.conversation import ConversationState
from app.models.dialogue import QuestionSession, QuestionTurn
from app.models.feishu import FeishuMessage
from app.models.sync_operation import SyncOperation
from app.repositories.project_analyses import config_scope
from app.services.project_board import BoardProblem
from app.execution.retry_policy import retry_delay


def cancel_retry(run, reason):
    run.failure = {**(run.failure or {}), "retry_state": reason}
    run.retry_after = None


def replacement_run(session, previous, context, *, automatic):
    checkpoint = deepcopy(previous.checkpoint)
    budget = (checkpoint or {}).get("inner_checkpoint") or checkpoint or {}
    if (
        (checkpoint and checkpoint.get("phase") not in ("model_ready", "completed"))
        or context != previous.input_data
        or budget.get("round_number", 0) >= budget.get("max_model_rounds", 10**9)
    ):
        checkpoint = None
    child = Run(
        id=uuid4(),
        kind=previous.kind,
        title=previous.title,
        goal=previous.goal,
        input_data=deepcopy(context),
        checkpoint=checkpoint,
        retry_parent_id=previous.id,
        retry_attempt=previous.retry_attempt + 1 if automatic else 0,
    )
    session.add(child)
    cancel_retry(previous, "scheduled" if automatic else "manually_retried")
    session.flush()
    return child


def process_pending_retries(*, session_factory=SessionLocal):
    settings, scope = config_scope()
    with session_factory() as session:
        ids = session.scalars(
            select(Run.id)
            .where(
                Run.status == "failed",
                Run.retry_after <= func.clock_timestamp(),
                Run.kind.in_(["conversation_link", "project_question"]),
                Run.input_data["scope"].as_string() == scope,
            )
            .order_by(Run.retry_after)
            .limit(50)
        ).all()
    scheduled = []
    for identifier in ids:
        with session_factory.begin() as session:
            previous = session.get(Run, identifier)
            chat = previous.input_data["chat_id"]
            if previous.kind == "conversation_link":
                owner = session.get(
                    ConversationState, (scope, chat), with_for_update=True
                )
                turn = None
            else:
                turn = session.scalar(
                    select(QuestionTurn).where(QuestionTurn.run_id == identifier)
                )
                owner = (
                    session.get(QuestionSession, turn.session_id, with_for_update=True)
                    if turn
                    else None
                )
                if turn:
                    session.refresh(turn)
            # Reload after acquiring the same owner lock used by manual actions.
            session.refresh(previous, with_for_update=True)
            now = session.scalar(select(func.clock_timestamp()))
            if (
                previous.status != "failed"
                or not previous.retry_after
                or previous.retry_after > now
            ):
                continue
            if (
                retry_delay(previous.kind, previous.retry_attempt, previous.failure)
                is None
            ):
                cancel_retry(previous, "not_retryable")
                continue
            if not owner or chat not in settings.allowed_chat_ids:
                cancel_retry(previous, "source_unavailable")
                continue
            if session.scalar(select(Run.id).where(Run.retry_parent_id == identifier)):
                cancel_retry(previous, "scheduled")
                continue
            try:
                if previous.kind == "conversation_link":
                    from app.services.conversation_context import capture_conversation

                    if owner.active_run_id not in (None, identifier):
                        cancel_retry(previous, "superseded")
                        continue
                    context = capture_conversation(session, owner, settings)
                    if (
                        context["source_hash"] != previous.input_data["source_hash"]
                        or owner.attempted_hash != context["source_hash"]
                    ):
                        cancel_retry(previous, "source_changed")
                        continue
                else:
                    from app.services.project_questions import context_for_turn

                    if turn.run_id != identifier or turn.sequence != owner.revision:
                        cancel_retry(previous, "superseded")
                        continue
                    if owner.channel in ("feishu", "feishu_private"):
                        msg = session.get(
                            FeishuMessage, (settings.app_id, turn.source_message_id)
                        )
                        if (
                            not msg
                            or msg.deleted
                            or msg.text != turn.question
                            or msg.chat_id != (owner.delivery_chat_id or chat)
                            or owner.actor != "feishu:" + msg.sender_id
                        ):
                            cancel_retry(previous, "source_changed")
                            continue
                    if session.get(SyncOperation, "question-answer:" + str(identifier)):
                        cancel_retry(previous, "delivery_exists")
                        continue
                    context = {
                        **{
                            key: deepcopy(previous.input_data[key])
                            for key in (
                                "history",
                                "history_truncated",
                                "pending_follow_up",
                                "actor",
                                "session_id",
                                "context_refreshes",
                                "previous_run_id",
                            )
                            if key in previous.input_data
                        },
                        **context_for_turn(session, owner, turn, previous),
                    }
                child = replacement_run(session, previous, context, automatic=True)
                if turn:
                    turn.run_id = child.id
                else:
                    owner.active_run_id, owner.error_code = child.id, None
                scheduled.append(str(child.id))
            except BoardProblem:
                # Stale collectors are prerequisites, not another model attempt.
                continue
    return scheduled
