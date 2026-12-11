"""既有任务按消息证据校验；任务表由记录版本和三方合并单独校验。"""

from app.models.conversation import ConversationState
from app.models.run import Run
from app.services.conversation_context import capture_conversation
from app.services.project_board import BoardProblem
from app.services.message_evidence import load_messages


def require_current_task_evidence(session, oral, settings):
    state = session.get(ConversationState, (oral.scope, oral.chat_id))
    run = session.get(Run, oral.current_run_id)
    if not state or not run:
        raise BoardProblem(409, "EVIDENCE_MISSING", "任务来源暂不可用")
    current = capture_conversation(session, state, settings)
    if current.get("window"):
        published = session.get(Run, state.published_run_id) if state.published_run_id else None
        if (
            current["window"]["pending"] or not published
            or published.input_data["source_hash"] != current["source_hash"]
        ):
            raise BoardProblem(409, "TASK_EVIDENCE_CHANGED", "群内有待整理的消息或复核")
        for key in ("publisher_policy", "receiver_policy"):
            if current.get(key) != run.input_data.get(key):
                raise BoardProblem(409, "TASK_EVIDENCE_CHANGED", "发布或接收身份已变化，请重新核实")
        ids = set(oral.fields["source_message_ids"])
        expected = oral.fields.get("source_observations")
        if expected is None:
            expected = {m["message_id"]: m["observation"] for m in run.input_data["messages"] if m["message_id"] in ids}
        actual = load_messages(session, settings.app_id, oral.chat_id, ids)
        if (not ids or ids != actual.keys() or ids != expected.keys()
            or any(m["deleted"] or m["observation"] != expected[k] for k, m in actual.items())):
            raise BoardProblem(409, "TASK_EVIDENCE_CHANGED", "原任务引用的消息已有变化")
        return {**current, "messages": list(actual.values())}
    # 不因其他表格任务更新而阻塞本任务；但新消息、撤回和复核必须等待重新理解。
    for field in (
        "messages",
        "feedback_versions",
        "task_facts_version",
        "employee_graph_version",
        "business_context_version",
        "publisher_policy",
        "receiver_policy",
    ):
        if current.get(field) != run.input_data.get(field):
            raise BoardProblem(
                409, "TASK_EVIDENCE_CHANGED", "群内有新消息或复核，等待整理后再处理"
            )
    return current
