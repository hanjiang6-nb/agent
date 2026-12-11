from collections.abc import Iterable

from app.tools.base import ToolSpec


class ToolRegistry:
    """启动时组装；拒绝重复名称，避免工具被静默覆盖。"""

    def __init__(self, tools: Iterable[ToolSpec]):
        self._tools: dict[str, ToolSpec] = {}
        for tool in tools:
            self.register(tool)

    def register(self, tool: ToolSpec) -> None:
        if tool.name in self._tools:
            raise ValueError(f"工具名称重复：{tool.name}")
        self._tools[tool.name] = tool

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def definitions(self) -> list[dict]:
        return [tool.definition() for tool in self._tools.values()]
