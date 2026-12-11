"""只读取已授权群的名称和成员名；展示缓存不参与任务身份判断。"""

from copy import deepcopy
from threading import Lock
from time import monotonic
import httpx
from app.integrations.feishu.client import FeishuClient, FeishuAPIError
from app.integrations.feishu.settings import FeishuSettings
from app.db.session import SessionLocal
from app.services.bot_receivers import registered_bots, observed_mentions

_cache = {}
_lock = Lock()


def invalidate_directory():
    with _lock:
        _cache.clear()


def display_directory(*, force_refresh=False):
    settings = FeishuSettings.from_env()
    key = (settings.app_id, tuple(sorted(settings.allowed_chat_ids)))
    with _lock:
        cached = _cache.get(key)
        if not force_refresh and cached and cached[0] > monotonic():
            return deepcopy(cached[1])
        result = {
            "chats": {},
            "members": {},
            "bots": {},
            "observed_mentions": {},
            "groups": {},
            "unavailable": [],
        }
        client = FeishuClient(settings)
        try:
            try:
                own_bot = client.bot_info()
            except (httpx.HTTPError, FeishuAPIError):
                own_bot = None
            for chat_id in key[1]:
                try:
                    info = client.get(f"im/v1/chats/{chat_id}", {})
                    result["chats"][chat_id] = info.get("name") or "群名称未同步"
                    result["groups"][chat_id] = {
                        "human_count": int(info.get("user_count", 0)),
                        "bot_count": int(info.get("bot_count", 0)),
                        "owner_id": info.get("owner_id"),
                        "members_complete": False,
                    }
                    result["bots"][chat_id] = [deepcopy(own_bot)] if own_bot else []
                    with SessionLocal() as session:
                        others = registered_bots(session, settings.app_id, chat_id)
                        result["observed_mentions"][chat_id] = observed_mentions(
                            session, settings.app_id, chat_id
                        )
                    known = {b["id"]: b for b in result["bots"][chat_id]}
                    known.update({b["id"]: b for b in others})
                    result["bots"][chat_id] = list(known.values())
                except (httpx.HTTPError, FeishuAPIError):
                    result["unavailable"].append({"chat_id": chat_id, "kind": "chat"})
                try:
                    members, seen, page_token = {}, set(), None
                    while True:
                        params = {"member_id_type": "open_id", "page_size": 100}
                        if page_token:
                            params["page_token"] = page_token
                        data = client.get(f"im/v1/chats/{chat_id}/members", params)
                        for member in data.get("items", []):
                            if member.get("member_id") and member.get("name"):
                                members[member["member_id"]] = member["name"]
                        if not data.get("has_more"):
                            break
                        page_token = data.get("page_token")
                        if not page_token or page_token in seen:
                            raise FeishuAPIError("invalid_pagination")
                        seen.add(page_token)
                    result["members"][chat_id] = members
                    group = result["groups"].get(chat_id)
                    if group is not None:
                        group["members_complete"] = len(members) == group[
                            "human_count"
                        ] and not data.get("trigger_security_conf_limit", False)
                        group["unknown_bots"] = max(
                            0, group["bot_count"] - len(result["bots"].get(chat_id, []))
                        )
                except (httpx.HTTPError, FeishuAPIError):
                    result["unavailable"].append(
                        {"chat_id": chat_id, "kind": "members"}
                    )
        finally:
            client.close()
        # 配置变化不沿用旧授权群的数据，失败也短暂缓存，避免页面轮询打满外部接口。
        _cache.clear()
        _cache[key] = (monotonic() + (30 if result["unavailable"] else 300), result)
        return deepcopy(result)
