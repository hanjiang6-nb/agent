"""Inspect a real authorized Feishu message with pdb; no database writes."""
import argparse
import json
import pdb
import time
from bdb import BdbQuit

from app.integrations.feishu.client import FeishuClient
from app.integrations.feishu.events import HistoryMessage
from app.integrations.feishu.settings import FeishuSettings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--minutes", type=int, default=120)
    parser.add_argument("--no-break", action="store_true", help="Read and print without entering pdb")
    args = parser.parse_args()
    if not 1 <= args.minutes <= 1440:
        parser.error("minutes must be between 1 and 1440")
    settings = FeishuSettings.from_env()
    if not settings.allowed_chat_ids:
        raise RuntimeError("No authorized chat configured")
    chat_id = sorted(settings.allowed_chat_ids)[0]
    client = FeishuClient(settings)
    item = None
    end_time = int(time.time()) - 2
    try:
        for candidate in client.messages(chat_id, end_time - args.minutes * 60, end_time):
            if candidate.get("chat_id") != chat_id:
                raise ValueError("Unexpected message source")
            if candidate.get("msg_type") == "text" and not candidate.get("deleted"):
                item = candidate
    finally:
        client.close()
    # Discard credentials before entering the inspection frame.
    del client, settings
    if item is None:
        print("指定时间范围没有真实文字消息；可调整 --minutes，或在测试群发送文字。")
        raise SystemExit(1)
    print(f"已读取允许群 {chat_id} 最近 {args.minutes} 分钟的最新文字消息。", flush=True)
    print("只读调试：不会写数据库，也不会推进 collector 的同步游标。", flush=True)
    if not args.no_break:
        print("输入 pp item 查看原始消息；n 执行下一行；p 变量名 查看变量；q 退出。", flush=True)
        pdb.set_trace()

    # 从这里开始按 n：每执行一行，就能用 p 查看新变量。
    message = HistoryMessage.model_validate(item)
    raw_content = message.body.content
    content = json.loads(raw_content)
    text = content["text"]
    sender_id = message.sender.id
    message_id = message.message_id
    print(json.dumps({"message_id": message_id, "chat_id": message.chat_id,
                      "sender_id": sender_id, "text": text}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except BdbQuit:
        print("已退出只读调试；后台 collector 不受影响。")
