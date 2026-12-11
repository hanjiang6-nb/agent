"""Real private-message delivery and inbox evidence; never fabricates user messages."""

import argparse
import json
import os
from pathlib import Path
from uuid import uuid5, NAMESPACE_URL
import httpx
from sqlalchemy import select
from app.db.session import SessionLocal
from app.models.private_chat import PrivateChannel
from app.models.sync_operation import SyncOperation
from app.models.dialogue import QuestionSession, QuestionTurn
from app.models.run import Run
from app.models.feishu import FeishuMessage
from app.repositories.project_analyses import config_scope
from app.integrations.feishu.client import FeishuClient
from app.services.bot_dispatch import matches_outgoing

OUT = Path("var/verification/private-chat")
OUT.mkdir(parents=True, exist_ok=True)


def main(action):
    settings, scope = config_scope()
    prefix = "http://api:8000/api/v1/feishu/project"
    with httpx.Client(
        timeout=30,
        trust_env=False,
        headers={"Authorization": "Bearer " + os.environ["EMPLOYEE_OPERATOR_TOKEN"]},
    ) as http:
        if action == "connect":
            users = [
                x.strip()
                for x in os.environ.get("FEISHU_TASK_PUBLISHER_IDS", "").split(",")
                if x.strip()
            ]
            assert (
                len(users) == 1 and len(settings.allowed_chat_ids) == 1
            ), "需要明确选择用户和项目"
            payload = {
                "project_chat_id": next(iter(settings.allowed_chat_ids)),
                "user_open_id": users[0],
                "request_id": str(
                    uuid5(NAMESPACE_URL, scope + "/private-setup-v1/" + users[0])
                ),
                "text": "数字员工私聊已接通。你可以在这里询问当前测试项目的任务进展、负责人和待确认事项，也可以接着追问。私聊不会发布到项目群，也不会自动改写任务表。",
            }
            response = http.post(prefix + "/private-messages", json=payload)
            (OUT / "connect-api.json").write_text(
                json.dumps(
                    {"status": response.status_code, "body": response.json()},
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            print(response.status_code, response.text)
            response.raise_for_status()
            return
        response = http.get(prefix + "/private-channels")
        denied = httpx.get(prefix + "/private-channels", trust_env=False)
        report = {
            "api": {
                "status": response.status_code,
                "unauthorized": denied.status_code,
                "channels": response.json(),
            },
            "messages": [],
            "turns": [],
            "deliveries": [],
        }
    client = FeishuClient(settings)
    try:
        with SessionLocal() as session:
            rows = session.scalars(
                select(PrivateChannel).where(PrivateChannel.scope == scope)
            ).all()
            report["bindings"] = [
                {
                    c.name: (
                        str(getattr(r, c.name))
                        if c.name in ("enabled_at", "verified_at")
                        else getattr(r, c.name)
                    )
                    for c in r.__table__.columns
                }
                for r in rows
            ]
            for row in rows:
                if row.chat_id:
                    data = client.get(
                        "im/v1/messages",
                        {
                            "container_id_type": "chat",
                            "container_id": row.chat_id,
                            "sort_type": "ByCreateTimeDesc",
                            "page_size": 10,
                        },
                    )
                    report["messages"] += data.get("items", [])
            for turn, row, run in session.execute(
                select(QuestionTurn, QuestionSession, Run)
                .join(QuestionSession, QuestionTurn.session_id == QuestionSession.id)
                .join(Run, QuestionTurn.run_id == Run.id)
                .where(
                    QuestionSession.channel == "feishu_private",
                    QuestionSession.scope == scope,
                )
                .order_by(QuestionTurn.created_at)
            ):
                report["turns"].append(
                    {
                        "session_id": str(row.id),
                        "sequence": turn.sequence,
                        "question": turn.question,
                        "source_message_id": turn.source_message_id,
                        "run_id": str(run.id),
                        "status": run.status,
                        "error": run.error,
                        "history": run.input_data.get("history", []),
                        "answer": (run.result or {}).get("project_answer"),
                    }
                )
            for op in session.scalars(
                select(SyncOperation)
                .where(
                    SyncOperation.scope == scope,
                    SyncOperation.payload.has_key("private_user_id"),
                )
                .order_by(SyncOperation.created_at)
            ):
                item = {
                    "key": op.key,
                    "state": op.state,
                    "attempts": op.attempts,
                    "error": op.error_code,
                    "message_id": op.message_id,
                    "payload": op.payload,
                }
                if op.message_id:
                    item["readback"] = client.get("im/v1/messages/" + op.message_id, {})
                    item["matches"] = any(
                        matches_outgoing(m, op.payload, settings.app_id)
                        for m in item["readback"].get("items", [])
                    )
                report["deliveries"].append(item)
        (OUT / "latest.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(
            json.dumps(
                {
                    "api": report["api"],
                    "messages": [
                        {"id": m["message_id"], "body": m.get("body")}
                        for m in report["messages"][:4]
                    ],
                    "turns": [
                        {k: v for k, v in t.items() if k != "history"}
                        | {"history_rounds": len(t["history"])}
                        for t in report["turns"]
                    ],
                    "deliveries": [
                        {k: v for k, v in d.items() if k not in ("payload", "readback")}
                        for d in report["deliveries"]
                    ],
                },
                ensure_ascii=False,
            )
        )
    finally:
        client.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["connect", "snapshot"])
    main(parser.parse_args().action)
