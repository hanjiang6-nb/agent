"""Agent 主线：保存进度 → 请求模型 → 执行工具 → 反馈结果。"""
import json
import logging

from pydantic import ValidationError

from app.agent.checkpoint import CheckpointWriter
from app.agent.contracts import ToolBatch
from app.agent.recovery import validate_checkpoint_for_resume
from app.agent.state import AgentState
from app.core.errors import AgentError, CheckpointRecoveryError
from app.core.observability import log_event, log_stage
from app.llm.base import ModelClient
from app.tools.executor import ToolExecutor


class AgentRuntime:
    def __init__(self, model: ModelClient, executor: ToolExecutor,
                 system_prompt: str, max_model_rounds: int = 5):
        if max_model_rounds < 1:
            raise ValueError("模型调用轮数必须大于零")
        self.model = model
        self.executor = executor
        self.system_prompt = system_prompt
        self.max_model_rounds = max_model_rounds

    async def run(
        self,
        goal: str,
        *,
        checkpoint_writer: CheckpointWriter | None = None,
        checkpoint_data: dict | None = None,
    ) -> dict:
        if checkpoint_data is None:
            # 新任务：初始化上下文，从第 1 轮开始。
            state = AgentState(
                messages=[{"role": "system", "content": self.system_prompt},
                          {"role": "user", "content": goal}],
                max_model_rounds=self.max_model_rounds,
            )
            start_round = 1
        else:
            with log_stage("checkpoint_restore"):
                try:
                    checkpoint = validate_checkpoint_for_resume(checkpoint_data)
                except ValueError as exc:
                    raise CheckpointRecoveryError("检查点校验失败，需要人工处理") from exc

                if checkpoint.messages[1]["content"] != goal:
                    raise CheckpointRecoveryError("检查点与当前任务的问题不一致")

                if checkpoint.phase not in {"model_ready", "completed"}:
                    raise CheckpointRecoveryError("当前暂不支持从工具执行阶段自动恢复")

                state = AgentState.from_checkpoint(checkpoint)

                if checkpoint.phase == "completed":
                    # 最终回答已经保存；复用它，不再次调用模型或写检查点。
                    return {
                        "answer": state.messages[-1]["content"],
                        "rounds": checkpoint.round_number,
                        "steps": state.steps,
                        "tool_trace": state.tool_trace,
                    }

                # model_ready 表示本轮模型响应尚未保存，仍从这一轮开始。
                start_round = checkpoint.round_number

        definitions = self.executor.registry.definitions()

        for round_number in range(start_round, state.max_model_rounds + 1):
            await state.persist(checkpoint_writer, "model_ready", round_number)
            with log_stage("model_call", round_number=round_number):
                message = await self.model.complete(state.messages, tools=definitions)

            raw_calls = message.get("tool_calls")
            with log_stage("model_response", round_number=round_number):
                if not raw_calls:
                    answer = message.get("content")
                    if not isinstance(answer, str) or not answer.strip():
                        raise AgentError("模型没有返回有效回答")
                    state.record_step(round_number, "final", answer=answer)
                    state.messages.append({"role": "assistant", "content": answer})
                    batch = None
                else:
                    try:
                        batch = ToolBatch.model_validate({"calls": raw_calls})
                    except ValidationError as exc:
                        raise AgentError("模型返回的工具调用格式不正确") from exc
                    call_ids = [call.id for call in batch.calls]
                    if len(call_ids) != len(set(call_ids)):
                        raise AgentError("模型返回了重复的工具调用编号")

            if batch is None:
                await state.persist(checkpoint_writer, "completed", round_number)
                return {"answer": answer, "rounds": round_number,
                        "steps": state.steps, "tool_trace": state.tool_trace}

            pending_calls = [call.model_dump() for call in batch.calls]
            state.messages.append({"role": "assistant", "content": None, "tool_calls": pending_calls})
            for call in batch.calls:
                state.record_step(round_number, "action", tool_call_id=call.id,
                                  tool=call.function.name, arguments=call.function.arguments)

            for index, call in enumerate(batch.calls):
                await state.persist(checkpoint_writer, "tool_pending", round_number,
                                    pending_calls=pending_calls, next_tool_index=index)
                # 只记录已注册工具名，不把模型生成的任意文本写入诊断日志。
                safe_tool = call.function.name if self.executor.registry.get(call.function.name) else "unregistered"
                with log_stage("tool_call", round_number=round_number, tool=safe_tool):
                    result = await self.executor.execute(call.function.name, call.function.arguments)
                    if result.get("ok") is False:
                        log_event("tool_returned_error", level=logging.WARNING)

                state.record_step(round_number, "observation", tool_call_id=call.id,
                                  tool=call.function.name, result=result)
                state.tool_trace.append({"tool_call_id": call.id, "name": call.function.name,
                                         "arguments": call.function.arguments, "result": result})
                state.messages.append({"role": "tool", "tool_call_id": call.id,
                                       "content": json.dumps(result, ensure_ascii=False)})
                await state.persist(checkpoint_writer, "tool_observed", round_number,
                                    pending_calls=pending_calls, next_tool_index=index + 1)

        raise AgentError("已达到模型调用轮数上限，任务尚未完成")
