"""只读检查实际消息是否带结构化回复关系；不打印密钥或消息正文。"""
import json
import time
from app.integrations.feishu.client import FeishuClient
from app.integrations.feishu.settings import FeishuSettings

settings = FeishuSettings.from_env()
client = FeishuClient(settings)
try:
    for chat in settings.allowed_chat_ids:
        for message in client.messages(chat, int(time.time()) - 3600, int(time.time())):
            print(json.dumps({k: message.get(k) for k in ('message_id','parent_id','root_id','thread_id','create_time')}, ensure_ascii=False))
finally:
    client.close()
