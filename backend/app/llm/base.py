from typing import Protocol


class ModelClient(Protocol):
    """模型适配器约定；返回标准 assistant 消息。"""

    async def complete(
        self, messages: list[dict], tools: list[dict] | None = None
    ) -> dict: ...
