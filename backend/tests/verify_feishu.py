"""Real Feishu + real PostgreSQL replay audit. No mocked responses or fixtures.

Run with an owner DB role AND the same Feishu env as the collector. The only
business input is a real authorized text message fetched from the API.
Temporary test schema is removed afterwards; production message tables remain.
"""
import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from uuid import uuid4

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateSchema, DropSchema

from app.db.base import Base
from app.db.connection import database_url
from app.integrations.feishu.client import FeishuClient
from app.integrations.feishu.events import ingest_message
from app.integrations.feishu.settings import FeishuSettings
from app.models.feishu import FeishuMessage, FeishuReceipt
from app.repositories.feishu import advance_cursor, get_cursor, list_messages


def main():
    settings = FeishuSettings.from_env()
    if not settings.allowed_chat_ids:
        raise RuntimeError("Real authorized chat required; no fixture fallback")
    chat_id = sorted(settings.allowed_chat_ids)[0]
    client = FeishuClient(settings)
    try:
        actual = [m for m in client.messages(chat_id, int(time.time()) - 3600, int(time.time()))
                  if m.get("msg_type") == "text" and not m.get("deleted")]
    finally:
        client.close()
    if not actual:
        raise RuntimeError("Send a real text message in the authorized test chat first")
    message = actual[-1]
    checks = []
    schema = "test_feishu_" + uuid4().hex
    engine = create_engine(database_url, hide_parameters=True, execution_options={"schema_translate_map": {"app": schema}})
    factory = sessionmaker(engine, expire_on_commit=False)
    with engine.begin() as connection:
        connection.execute(CreateSchema(schema))
        Base.metadata.create_all(connection)
    try:
        def ingest():
            return ingest_message(message, settings, requested_chat_id=chat_id, session_factory=factory)
        with ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(lambda _: ingest(), range(20)))
        assert outcomes.count("saved") == 1, outcomes
        assert outcomes.count("duplicate_observation") == 19, outcomes
        with factory() as session:
            assert session.scalar(select(func.count()).select_from(FeishuMessage)) == 1
            assert session.scalar(select(func.count()).select_from(FeishuReceipt)) == 1
        checks.append("20 concurrent real-message replays: 1 message, 1 observation")

        denied = replace(settings, allowed_chat_ids=frozenset())
        assert ingest_message(message, denied, requested_chat_id=chat_id, session_factory=factory) == "rejected_source"
        assert list_messages(denied, session_factory=factory)["total"] == 0
        assert list_messages(settings, chat_id="outside-allowlist", session_factory=factory)["total"] == 0
        assert list_messages(replace(settings, app_id="another-app"), session_factory=factory)["total"] == 0
        checks.append("empty allowlist, unauthorized filter and different app cannot read stored message")

        result = list_messages(settings, session_factory=factory)
        assert result["items"][0]["message_id"] == message["message_id"]
        assert result["items"][0]["text"] == json.loads(message["body"]["content"])["text"]
        checks.append("stored message ID and text equal the real Feishu API response")

        now = int(time.time())
        advance_cursor(settings.app_id, chat_id, now, session_factory=factory)
        advance_cursor(settings.app_id, chat_id, now - 100, session_factory=factory)
        assert get_cursor(settings.app_id, chat_id, session_factory=factory) == now
        checks.append("sync cursor cannot move backwards")
        assert "app_secret" not in repr(settings)
        print(json.dumps({"status": "passed", "source": "real_feishu_api", "message_id": message["message_id"],
                          "checks": checks}, ensure_ascii=False))
    finally:
        with engine.begin() as connection:
            if not schema.startswith("test_feishu_"):
                raise RuntimeError("Refusing non-test schema cleanup")
            connection.execute(DropSchema(schema, cascade=True))
        engine.dispose()


if __name__ == "__main__":
    main()
