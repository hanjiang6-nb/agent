"""Read-only real Feishu API diagnostics, without secrets or message bodies."""
import json

from app.integrations.feishu.client import FeishuClient, FeishuAPIError
from app.integrations.feishu.settings import FeishuSettings


def main():
    client = FeishuClient(FeishuSettings.from_env())
    try:
        data = client.chats()
        print(json.dumps({"code": 0, "chats": [{"chat_id": c["chat_id"], "name": c.get("name")}
                          for c in data.get("items", [])], "has_more": data.get("has_more")}, ensure_ascii=False))
    except FeishuAPIError as exc:
        print(json.dumps({"code": exc.code}))
        raise SystemExit(1) from None
    except Exception as exc:
        print(json.dumps({"exception_type": type(exc).__name__}))
        raise SystemExit(1) from None
    finally:
        client.close()


if __name__ == "__main__":
    main()
