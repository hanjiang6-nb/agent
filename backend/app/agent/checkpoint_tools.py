"""核对检查点中的工具调用、消息结果和执行轨迹。"""
import json

from app.agent.checkpoint import AgentCheckpoint
from app.agent.contracts import ToolBatch


def validate_tool_history(checkpoint: AgentCheckpoint) -> None:
    current_batch = []
    remaining_calls = []
    observed_count = 0
    expected_trace = []

    for message in checkpoint.messages:
        role = message.get("role")
        raw_calls = message.get("tool_calls")

        if role == "assistant" and raw_calls:
            if remaining_calls:
                raise ValueError("上一批工具结果不完整，却出现了新工具调用")
            batch = ToolBatch.model_validate({"calls": raw_calls}, strict=True)
            call_ids = [call.id for call in batch.calls]
            if len(call_ids) != len(set(call_ids)):
                raise ValueError("同一批工具调用编号重复")
            current_batch = [call.model_dump() for call in batch.calls]
            remaining_calls = list(batch.calls)
            observed_count = 0

        elif role == "tool":
            if not remaining_calls:
                raise ValueError("工具结果没有对应的待处理调用")
            call = remaining_calls[0]
            if message.get("tool_call_id") != call.id:
                raise ValueError("工具结果与调用编号不匹配")
            try:
                result = json.loads(message["content"])
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError("工具结果不是有效 JSON") from exc
            if not isinstance(result, dict):
                raise ValueError("工具结果必须是 JSON 对象")
            expected_trace.append({
                "tool_call_id": call.id,
                "name": call.function.name,
                "arguments": call.function.arguments,
                "result": result,
            })
            remaining_calls.pop(0)
            observed_count += 1

        else:
            if remaining_calls:
                raise ValueError("工具结果尚未完整，却出现了其他消息")
            current_batch = []
            observed_count = 0

    if checkpoint.phase in {"tool_pending", "tool_observed"}:
        if current_batch != checkpoint.pending_calls:
            raise ValueError("待处理工具列表与模型消息不一致")
        if observed_count != checkpoint.next_tool_index:
            raise ValueError("已保存结果数量与下一工具下标不一致")
    elif remaining_calls:
        raise ValueError("当前阶段仍有未保存结果的工具调用")

    if expected_trace != checkpoint.tool_trace:
        raise ValueError("模型上下文中的工具结果与执行轨迹不一致")
