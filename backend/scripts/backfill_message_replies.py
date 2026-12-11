"""从授权群真实 API 重读最近一小时，补齐旧采集器遗漏的回复字段，不推进采集游标。"""
import json
import time
from app.integrations.feishu.client import FeishuClient
from app.integrations.feishu.events import ingest_message
from app.integrations.feishu.settings import FeishuSettings

settings = FeishuSettings.from_env()
client = FeishuClient(settings)
counts = {}
try:
    for chat in settings.allowed_chat_ids:
        for message in client.messages(chat, int(time.time()) - 3600, int(time.time())):
            outcome = ingest_message(message, settings, requested_chat_id=chat)
            counts[outcome] = counts.get(outcome, 0) + 1
    print(json.dumps(counts))
finally:
    client.close()
