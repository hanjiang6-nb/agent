import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class FeishuSettings:
    app_id: str
    app_secret: str = field(repr=False)
    allowed_chat_ids: frozenset[str]
    proxy: str = field(default="", repr=False)

    @classmethod
    def from_env(cls):
        return cls(
            app_id=os.getenv("FEISHU_APP_ID", "").strip(),
            app_secret=os.getenv("FEISHU_APP_SECRET", "").strip(),
            allowed_chat_ids=frozenset(
                item.strip() for item in os.getenv("FEISHU_ALLOWED_CHAT_IDS", "").split(",")
                if item.strip()
            ),
            proxy=os.getenv("FEISHU_PROXY", "").strip(),
        )
