import json

from pydantic import ValidationError

from app.agent.contracts import ToolBatch
from app.core.errors import AgentError
from app.llm.base import ModelClient
from app.tools.executor import ToolExecutor


class AgentRuntime:
    def __init__(
        self,
        model: ModelClient,
        executor: ToolExecutor,
        system_prompt: str,
        max_model_rounds: int = 5,
    ):
        if max_model_rounds < 1:
            raise ValueError("模型调用轮数必须大于零")

        self.model = model
        self.executor = executor
        self.system_prompt = system_prompt
        self.max_model_rounds = max_model_rounds

    async def run(self, goal: str) -> dict:
        messages = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": goal},
        ]

        # 每个请求独立创建记录，避免不同请求互相混入数据。
        tool_trace = []
        steps = []
        definitions = self.executor.registry.definitions()

        def record_step(
            round_number: int,
            step_type: str,
            **data,
        ) -> None:
            steps.append({
                "sequence": len(steps) + 1,
                "round": round_number,
                "type": step_type,
                **data,
            })

        for round_number in range(1, self.max_model_rounds + 1):
            message = await self.model.complete(
                messages,
                tools=definitions,
            )

            raw_calls = message.get("tool_calls")

            # 模型没有请求工具，按最终回答处理。
            if not raw_calls:
                answer = message.get("content")

                if not isinstance(answer, str) or not answer.strip():
                    raise AgentError("模型没有返回有效回答")

                record_step(
                    round_number,
                    "final",
                    answer=answer,
                )

                return {
                    "answer": answer,
                    "rounds": round_number,
                    "steps": steps,
                    "tool_trace": tool_trace,
                }

            # 校验模型返回的调用结构。
            try:
                batch = ToolBatch.model_validate({
                    "calls": raw_calls,
                })
            except ValidationError:
                raise AgentError(
                    "模型返回的工具调用格式不正确"
                ) from None

            call_ids = [call.id for call in batch.calls]
            if len(call_ids) != len(set(call_ids)):
                raise AgentError("模型返回了重复的工具调用编号")

            # 保留模型提出的调用请求，供下一轮理解上下文。
            messages.append({
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    call.model_dump() for call in batch.calls
                ],
            })

            # 先记录这一轮模型提出的所有行动请求。
            for call in batch.calls:
                record_step(
                    round_number,
                    "action",
                    tool_call_id=call.id,
                    tool=call.function.name,
                    arguments=call.function.arguments,
                )

            # 再逐个执行工具，记录实际返回的结果。
            for call in batch.calls:
                result = await self.executor.execute(
                    name=call.function.name,
                    arguments=call.function.arguments,
                )

                record_step(
                    round_number,
                    "observation",
                    tool_call_id=call.id,
                    tool=call.function.name,
                    result=result,
                )

                tool_trace.append({
                    "tool_call_id": call.id,
                    "name": call.function.name,
                    "arguments": call.function.arguments,
                    "result": result,
                })

                # 将真实结果交回模型。
                messages.append({
                    "role": "tool",
                    "tool_call_id": call.id,
                    "content": json.dumps(
                        result,
                        ensure_ascii=False,
                    ),
                })

        raise AgentError("已达到模型调用轮数上限，任务尚未完成")