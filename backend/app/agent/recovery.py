"""检查点恢复前的结构与阶段校验。"""

from app.agent.checkpoint import AgentCheckpoint
from app.agent.checkpoint_tools import validate_tool_history
from app.agent.contracts import ToolBatch


def validate_checkpoint_for_resume(data: dict) -> AgentCheckpoint:
    # 校验字段类型、必填项、版本和字段自身的取值范围。
    checkpoint = AgentCheckpoint.model_validate(data, strict=True)

    # 校验字段之间的关系。
    if checkpoint.round_number > checkpoint.max_model_rounds:
        raise ValueError("检查点当前轮次超过任务轮数上限")

    if not checkpoint.messages:
        raise ValueError("检查点缺少模型上下文")

    # 当前系统的任务上下文以 system、user 开始。
    if (
        len(checkpoint.messages) < 2
        or checkpoint.messages[0].get("role") != "system"
        or checkpoint.messages[1].get("role") != "user"
        or any(
            not isinstance(message.get("content"), str)
            or not message["content"].strip()
            for message in checkpoint.messages[:2]
        )
    ):
        raise ValueError("检查点缺少有效的初始上下文")

    for sequence, step in enumerate(checkpoint.steps, start=1):
        step_round = step.get("round")
        if (
            type(step.get("sequence")) is not int
            or step["sequence"] != sequence
            or type(step_round) is not int
            or not 1 <= step_round <= checkpoint.round_number
        ):
            raise ValueError("步骤序号或轮次不合法")

    phase = checkpoint.phase
    index = checkpoint.next_tool_index

    if phase in {"tool_pending", "tool_observed"}:
        # 校验工具列表非空、数量限制和每个调用的结构。
        batch = ToolBatch.model_validate(
            {"calls": checkpoint.pending_calls},
            strict=True,
        )

        call_ids = [call.id for call in batch.calls]
        if len(call_ids) != len(set(call_ids)):
            raise ValueError("检查点包含重复的工具调用编号")

        tool_count = len(batch.calls)

        if phase == "tool_pending":
            if not 0 <= index < tool_count:
                raise ValueError("待执行工具下标超出范围")

        if phase == "tool_observed":
            if not 1 <= index <= tool_count:
                raise ValueError("已观察工具结果的位置不合法")

    else:
        # model_ready 和 completed 不应携带当前批次工具进度。
        if checkpoint.pending_calls or index != 0:
            raise ValueError("当前阶段不应包含待处理工具进度")

    if phase == "completed":
        last_message = checkpoint.messages[-1]
        answer = last_message.get("content")

        if (
            last_message.get("role") != "assistant"
            or last_message.get("tool_calls")
            or not isinstance(answer, str)
            or not answer.strip()
        ):
            raise ValueError("完成阶段缺少有效的最终回答")

        expected_final = {
            "sequence": len(checkpoint.steps),
            "round": checkpoint.round_number,
            "type": "final",
            "answer": answer,
        }
        if not checkpoint.steps or checkpoint.steps[-1] != expected_final:
            raise ValueError("最终回答与最后一个执行步骤不一致")
        if any(step.get("type") == "final" for step in checkpoint.steps[:-1]):
            raise ValueError("完成步骤提前出现在历史中")

    else:
        if any(step.get("type") == "final" for step in checkpoint.steps):
            raise ValueError("未完成阶段包含最终回答步骤")

    if phase == "model_ready":
        if checkpoint.messages[-1].get("role") not in {"user", "tool"}:
            raise ValueError("模型请求前的最后一条消息不合法")
        if any(step["round"] >= checkpoint.round_number for step in checkpoint.steps):
            raise ValueError("模型请求前已经存在当前轮次的执行步骤")

    # 每条 assistant 消息代表一次已保存的模型响应。
    saved_rounds = sum(message.get("role") == "assistant" for message in checkpoint.messages)
    expected_rounds = checkpoint.round_number - (1 if phase == "model_ready" else 0)
    if saved_rounds != expected_rounds:
        raise ValueError("模型响应数量与检查点轮次不一致")

    validate_tool_history(checkpoint)

    return checkpoint
