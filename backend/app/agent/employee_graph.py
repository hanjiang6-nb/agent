"""数字员工的 LangGraph 主线；节点恢复沿用 Worker 的租约隔离检查点。

图内只有读取和规划。外部写入由已存在的数据库事务和同步账本执行。
不启用第二套无租约约束的 checkpointer，也不使用进程内 MemorySaver。
"""

import asyncio
from copy import deepcopy
from typing import Literal, TypedDict
from pydantic import BaseModel, ConfigDict, Field
from langgraph.graph import StateGraph, START, END

from app.agent.conversation import ConversationRuntime
from app.agent.delegation import (
    DelegationRuntime,
    duty_snapshot,
    validate_assignments,
)
from app.agent.topic_contracts import validate_topics, validate_bindings
from app.core.errors import AgentError, CheckpointRecoveryError
from app.repositories.analysis_reviews import digest
from app.services.feishu_directory import display_directory


class EmployeeCheckpoint(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal[2] = 2
    sequence: int = Field(ge=1)
    phase: Literal["model_ready", "completed"]
    round_number: int = 1
    graph_version: Literal[1] = 1
    input_hash: str
    goal: str
    stage: Literal["understand", "directory", "plan", "validate", "completed"]
    state: dict
    inner_checkpoint: dict | None = None


class EmployeeState(TypedDict, total=False):
    understanding: dict
    directory: dict
    duties: list
    planning: dict
    result: dict


def validate_graph_result(state, context):
    report = state["understanding"]["conversation"]
    validate_topics({"topics": report["topics"]}, context)
    validate_bindings({"bindings": report["bindings"]}, report, context)
    if context.get("business_context_version"):
        from app.agent.dialogue_contracts import validate_dialogue

        validate_dialogue(state["understanding"]["dialogue"], context, report)
    duties = duty_snapshot(report, context, state["directory"])
    if duties != state["duties"]:
        raise ValueError("职责来源或权限与检查点不一致")
    submitted = [
        {
            k: v
            for k, v in a.items()
            if k in ("topic_key", "strategy", "duty_id", "reason")
        }
        for a in state["planning"]["delegation"]["assignments"]
    ]
    assignments = validate_assignments(
        {"assignments": submitted}, report, context, duties, state["directory"]
    )
    if assignments != state["planning"]["delegation"]["assignments"]:
        raise ValueError("分派方案与当前职责或身份不一致")
    return assignments


class EmployeeGraphRuntime:
    def __init__(self, context):
        self.context = deepcopy(context)

    async def run(self, goal, *, checkpoint_writer=None, checkpoint_data=None):
        if self.context.get("employee_graph_version") in (1, 2, 3):
            raise CheckpointRecoveryError(
                "旧的职责范围协议已停用，保留检查点，由协调器按新协议重新整理来源"
            )
        # 已入队的旧任务继续使用原协议；升级不会误解旧检查点。
        if self.context.get("employee_graph_version") != 4:
            return await ConversationRuntime(self.context).run(
                goal,
                checkpoint_writer=checkpoint_writer,
                checkpoint_data=checkpoint_data,
            )
        input_hash = digest(
            {
                "context": self.context,
                "publishers": sorted(self.context.get("publisher_policy", [])),
            }
        )
        sequence, stage, saved, inner = 0, "understand", {}, None
        if checkpoint_data:
            try:
                cp = EmployeeCheckpoint.model_validate(checkpoint_data)
                if cp.input_hash != input_hash or cp.goal != goal:
                    raise ValueError("图输入或发布权限已变化")
                sequence, stage, saved, inner = (
                    cp.sequence,
                    cp.stage,
                    cp.state,
                    cp.inner_checkpoint,
                )
                if stage in ("plan", "validate", "completed"):
                    report = saved["understanding"]["conversation"]
                    validate_topics({"topics": report["topics"]}, self.context)
                    validate_bindings(
                        {"bindings": report["bindings"]}, report, self.context
                    )
                if stage == "completed":
                    checked = validate_graph_result(saved, self.context)
                    if (
                        saved["result"]["employee_graph"]["assignments"] != checked
                        or saved["result"]["conversation"]
                        != saved["understanding"]["conversation"]
                        or saved["result"].get("dialogue")
                        != saved["understanding"].get("dialogue")
                        or saved["result"]["employee_graph"]["duties"]
                        != saved["duties"]
                    ):
                        raise ValueError("完成态结果与已核验节点状态不一致")
                    return saved["result"]
            except (ValueError, KeyError, TypeError):
                raise CheckpointRecoveryError(
                    "数字员工图检查点与输入、职责或协议不一致"
                ) from None

        async def persist(next_stage, state, sub=None):
            nonlocal sequence, stage, saved, inner
            candidate = EmployeeCheckpoint(
                sequence=sequence + 1,
                phase="completed" if next_stage == "completed" else "model_ready",
                input_hash=input_hash,
                goal=goal,
                stage=next_stage,
                state=deepcopy(state),
                inner_checkpoint=deepcopy(sub),
            )
            if checkpoint_writer:
                await checkpoint_writer(candidate)
            sequence, stage, saved, inner = (
                candidate.sequence,
                next_stage,
                deepcopy(state),
                deepcopy(sub),
            )

        async def call_agent(runtime, name, state):
            async def save_inner(cp):
                # 这两个 Agent 的工具均无外部副作用。只保存可恢复的模型边界；
                # 崩溃时最多重读/重算本轮，不执行不确定的外部写入。
                if cp.phase in ("model_ready", "completed"):
                    await persist(name, state, cp.model_dump(mode="json"))

            await persist(name, state, inner if stage == name else None)
            return await runtime.run(
                goal, checkpoint_writer=save_inner, checkpoint_data=inner
            )

        async def understand(state):
            value = await call_agent(
                ConversationRuntime(self.context), "understand", state
            )
            changed = {**state, "understanding": value}
            await persist("directory", changed)
            return {"understanding": value}

        async def directory(state):
            roster = state["understanding"].get("participants")
            if roster:
                chat = self.context["chat_id"]
                value = {
                    "members": {chat: roster["members"]},
                    "bots": {chat: roster["bots"]},
                    "groups": {chat: roster["counts"]},
                    "chats": {chat: roster["chat_name"]},
                    "unavailable": roster["unavailable"],
                }
            else:
                value = await asyncio.to_thread(display_directory)
            duties = duty_snapshot(
                state["understanding"]["conversation"], self.context, value
            )
            changed = {**state, "directory": value, "duties": duties}
            await persist("plan", changed)
            return {"directory": value, "duties": duties}

        async def plan(state):
            runtime = DelegationRuntime(
                state["understanding"]["conversation"],
                self.context,
                state["duties"],
                state["directory"],
            )
            value = await call_agent(runtime, "plan", state)
            await persist("validate", {**state, "planning": value})
            return {"planning": value}

        async def validate(state):
            try:
                assignments = validate_graph_result(state, self.context)
            except ValueError as exc:
                raise CheckpointRecoveryError(str(exc)) from None
            first, second = state["understanding"], state["planning"]
            result = {
                **first,
                "answer": "群会话、职责与分派方案已核验；外部发布由同步账本处理。",
                "rounds": first["rounds"] + second["rounds"],
                "steps": [
                    {**step, "agent": label}
                    for label, value in (
                        ("understanding", first),
                        ("publisher", second),
                    )
                    for step in value["steps"]
                ],
                "tool_trace": first["tool_trace"] + second["tool_trace"],
                "employee_graph": {
                    "version": self.context["employee_graph_version"],
                    "nodes": ["understand", "directory", "plan", "validate"],
                    "duties": state["duties"],
                    "assignments": assignments,
                },
            }
            await persist("completed", {**state, "result": result})
            return {"result": result}

        graph = StateGraph(EmployeeState)
        for name, function in (
            ("understand", understand),
            ("directory", directory),
            ("plan", plan),
            ("validate", validate),
        ):
            graph.add_node(name, function)
        graph.add_conditional_edges(
            START,
            lambda _: stage,
            {k: k for k in ("understand", "directory", "plan", "validate")},
        )
        graph.add_edge("understand", "directory")
        graph.add_edge("directory", "plan")
        graph.add_edge("plan", "validate")
        graph.add_edge("validate", END)
        try:
            result = await asyncio.wait_for(graph.compile().ainvoke(saved), timeout=600)
        except TimeoutError:
            raise AgentError("数字员工多 Agent 编排超过总执行时限") from None
        return result["result"]
