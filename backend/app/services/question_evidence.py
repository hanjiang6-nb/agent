"""Read the current underlying evidence for project memories outside the current page."""

from sqlalchemy import select
from app.models.conversation import ConversationObservation
from app.models.run import Run
from app.services.message_evidence import load_messages


def verified_business_memory(session, state, app_id, memory):
    questions = memory.get("last_interpretation", {}).get("questions", [])
    identifiers = {
        q["evidence"]["message_id"] for q in [*questions, *memory["responsibilities"]]
    }
    for task in memory["tasks"]:
        identifiers.update(task["model_proposal"].get("source_message_ids", []))
    messages = load_messages(session, app_id, state.chat_id, identifiers)
    published = (
        session.get(Run, state.published_run_id) if state.published_run_id else None
    )
    versions = (
        {m["message_id"]: m["observation"] for m in published.input_data["messages"]}
        if published
        else {}
    )
    if identifiers:
        versions.update(
            session.execute(
                select(
                    ConversationObservation.message_id,
                    ConversationObservation.observation,
                ).where(
                    ConversationObservation.scope == state.scope,
                    ConversationObservation.chat_id == state.chat_id,
                    ConversationObservation.message_id.in_(identifiers),
                )
            ).all()
        )

    def matches(identifier, observations):
        message = messages.get(identifier)
        return bool(
            message
            and not message["deleted"]
            and message["observation"] == observations.get(identifier)
        )

    def supports(citation):
        key = citation["message_id"]
        return matches(key, versions) and citation["quote"] in messages[key]["text"]

    tasks = []
    for task in memory["tasks"]:
        proposal = task["model_proposal"]
        ids = proposal.get("source_message_ids", [])
        if ids and all(
            matches(key, proposal.get("source_observations", versions)) for key in ids
        ):
            tasks.append(task)
    return {
        **memory,
        "tasks": tasks,
        "responsibilities": [
            d for d in memory["responsibilities"] if supports(d["evidence"])
        ],
        "last_interpretation": {
            "questions": [q for q in questions if supports(q["evidence"])]
        },
    }
