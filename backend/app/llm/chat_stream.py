"""组装完整工具调用后才允许执行；中断或截断的流绝不能进入工具执行器。"""

import json
from app.core.errors import ModelError


class ChatStream:
    def __init__(self):
        self.content = []
        self.calls = {}
        self.finished = None
        self.done = False
        self.size = 0

    def accept(self, line):
        if not line.startswith("data:"):
            return
        payload = line[5:].strip()
        if payload == "[DONE]":
            self.done = True
            return
        self.size += len(payload)
        if self.size > 4_000_000:
            raise ValueError("流响应超出限制")
        data = json.loads(payload)
        if data.get("error"):
            raise ValueError("流响应错误")
        for choice in data.get("choices", []):
            if choice.get("index", 0) != 0:
                continue
            delta = choice.get("delta") or {}
            if delta.get("content"):
                self.content.append(delta["content"])
            for fragment in delta.get("tool_calls", []):
                index = fragment["index"]
                if not isinstance(index, int) or not 0 <= index < 32:
                    raise ValueError("工具索引无效")
                call = self.calls.setdefault(
                    index,
                    {
                        "id": "",
                        "type": "function",
                        "function": {"name": "", "arguments": ""},
                    },
                )
                if fragment.get("id"):
                    call["id"] += fragment["id"]
                for key in ("name", "arguments"):
                    if fragment.get("function", {}).get(key):
                        call["function"][key] += fragment["function"][key]
            if choice.get("finish_reason"):
                self.finished = choice["finish_reason"]

    def message(self):
        if self.finished == "length":
            raise ModelError("模型输出达到长度上限", error_code="MODEL_OUTPUT_LIMIT")
        if not self.done or self.finished not in ("stop", "tool_calls"):
            raise ModelError(
                "模型流响应未完整结束，未执行其中的工具",
                error_code="MODEL_STREAM_INCOMPLETE",
            )
        return {
            "role": "assistant",
            "content": "".join(self.content) or None,
            **(
                {"tool_calls": [self.calls[i] for i in sorted(self.calls)]}
                if self.calls
                else {}
            ),
        }
