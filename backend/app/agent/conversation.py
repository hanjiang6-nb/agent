"""先理解群会话和口头任务，再对照外部表格；两阶段通过工具协议隔离。"""

import asyncio
from copy import deepcopy

from app.agent.project_analysis import NoArguments
from app.agent.runtime import AgentRuntime
from app.agent.topic_contracts import (
    TopicReport,
    CheckedTopicReport,
    BindingReport,
    validate_topics,
    validate_bindings,
)
from app.core.errors import AgentError, CheckpointRecoveryError
from app.core.settings import ModelSettings
from app.llm.openai_compatible import OpenAICompatibleClient
from app.tools.base import ToolSpec
from app.tools.executor import ToolExecutor
from app.tools.registry import ToolRegistry
from app.agent.task_events import normalize_events

from app.agent.conversation_prompt import PROMPT
from app.agent.dialogue_contracts import AttentionDialogueReport, DialogueReport, validate_dialogue


def protocol_state(trace, context):
    topics, bindings, read, candidates = None, None, False, False
    participants_read = context.get("employee_graph_version", 0) < 2
    for item in trace:
        if not item["result"].get("ok"):
            continue
        name = item["name"]
        if name == "get_conversation":
            read = True
        elif name == "get_group_participants":
            participants_read = True
        elif name == "submit_topics":
            if not read:
                raise ValueError("先读取原始对话")
            if not participants_read:
                raise ValueError("先调用 get_group_participants 核对真人和机器人清单")
            topics = validate_topics(item["result"]["result"], context)
            bindings = None
            candidates = False
        elif name == "get_task_candidates":
            if topics is None:
                raise ValueError("先提交会话划分")
            candidates = True
        elif name == "submit_bindings":
            if not candidates:
                raise ValueError("先读取任务候选")
            bindings = validate_bindings(item["result"]["result"], topics, context)
    return topics, bindings, read, candidates


def next_conversation_tool(trace, context):
    """The executor owns protocol progress; the model owns semantic decisions."""
    succeeded = [item for item in trace if item["result"].get("ok")]
    if context.get("employee_graph_version", 0) >= 2 and not any(
        item["name"] == "get_group_participants" for item in succeeded
    ):
        return "get_group_participants"
    topics, bindings, read, candidates = protocol_state(trace, context)
    if not read:
        return "get_conversation"
    if topics is None:
        return "submit_topics"
    if not candidates:
        return "get_task_candidates"
    if bindings is None:
        return "submit_bindings"
    if context.get("business_context_version"):
        last_binding = max(
            i
            for i, item in enumerate(trace)
            if item["name"] in ("submit_topics", "submit_bindings")
            and item["result"].get("ok")
        )
        if not any(
            item["name"] == "submit_dialogue" and item["result"].get("ok")
            for item in trace[last_binding + 1 :]
        ):
            return "submit_dialogue"
    return None


class ConversationRuntime:
    def __init__(self, context):
        self.context = deepcopy(context)

    async def run(self, goal, *, checkpoint_writer=None, checkpoint_data=None):
        from app.repositories.project_analyses import config_scope

        settings, scope = config_scope()
        context = self.context
        if context.get("policy_version") != 2:
            raise CheckpointRecoveryError(
                "旧的逐句分类协议已停用，保留历史并使用新会话协议重新理解"
            )
        if (
            context["scope"] != scope
            or context["chat_id"] not in settings.allowed_chat_ids
        ):
            raise CheckpointRecoveryError("对话来源授权已改变")
        trace = deepcopy((checkpoint_data or {}).get("tool_trace", []))

        def remember(name, result):
            trace.append({"name": name, "result": result})
            return result

        async def read(_):
            return remember(
                "get_conversation",
                {
                    "ok": True,
                    "result": {
                        "business_context": deepcopy(
                            context.get("business_context", {})
                        ),
                        **{
                            k: deepcopy(context[k])
                            for k in (
                                "messages",
                                "human_feedback",
                                "coverage",
                            )
                        },
                    },
                },
            )

        async def submit_topics(payload):
            try:
                _, _, has_read, _ = protocol_state(trace, context)
                if not has_read:
                    raise ValueError("先读取群会话，不能根据猜测提交")
                if context.get("employee_graph_version", 0) >= 2 and not any(
                    t["name"] == "get_group_participants" and t["result"].get("ok")
                    for t in trace
                ):
                    raise ValueError(
                        "先调用 get_group_participants 核对真人和机器人清单"
                    )
                submitted = payload.model_dump()
                if context.get("task_facts_version", 0) >= 3:
                    submitted = normalize_events(submitted, context)
                report = validate_topics(submitted, context)
                result = {
                    "ok": True,
                    "result": report,
                }
            except ValueError as exc:
                result = {
                    "ok": False,
                    "error": {"code": "TOPIC_REJECTED", "message": str(exc)},
                }
            return remember("submit_topics", result)

        async def candidates(_):
            topics, _, _, _ = protocol_state(trace, context)
            if topics is None:
                return {
                    "ok": False,
                    "error": {
                        "code": "ORDER_REQUIRED",
                        "message": "先提交独立于表格的会话划分和口头任务",
                    },
                }
            return remember(
                "get_task_candidates",
                {
                    "ok": True,
                    "result": {
                        "tasks": deepcopy(context["tasks"]),
                        "partial_catalog": context.get("task_candidates_truncated", False),
                        "task_topics": [
                            t for t in topics["topics"] if t["kind"] == "task"
                        ],
                        "binding_rule": "仅提交 task_topics 的 key，各一项；不要提交闲聊或待解话题。",
                    },
                },
            )

        async def bindings(payload):
            try:
                topics, _, _, has_candidates = protocol_state(trace, context)
                if not has_candidates:
                    raise ValueError("先读取表格候选；不得跳过独立会话提取")
                result = {
                    "ok": True,
                    "result": validate_bindings(payload.model_dump(), topics, context),
                }
            except ValueError as exc:
                result = {
                    "ok": False,
                    "error": {"code": "BINDING_REJECTED", "message": str(exc)},
                }
            return remember("submit_bindings", result)

        registry = ToolRegistry(
            [
                ToolSpec(
                    "get_conversation",
                    "读取原始对话、真实 @ 元数据与人工反馈，不提供表格候选。",
                    NoArguments,
                    read,
                ),
                ToolSpec(
                    "submit_topics",
                    "提交话题划分、消息角色及独立口头任务。",
                    (
                        CheckedTopicReport
                        if context.get("task_facts_version", 0) >= 3
                        else TopicReport
                    ),
                    submit_topics,
                ),
                ToolSpec(
                    "get_task_candidates",
                    "会话提交后读取外部表格，仅用于同一任务对照。",
                    NoArguments,
                    candidates,
                ),
                ToolSpec(
                    "submit_bindings",
                    "记录会话是否对应表格任务；不匹配也保留口头任务。",
                    BindingReport,
                    bindings,
                ),
            ]
        )
        if context.get("business_context_version"):

            async def submit_dialogue(payload):
                try:
                    topics, binding, _, _ = protocol_state(trace, context)
                    if topics is None or binding is None:
                        raise ValueError("先完成会话与表格对照，再提交业务会话状态")
                    value = validate_dialogue(payload.model_dump(), context, topics)
                    result = {"ok": True, "result": value}
                except ValueError as exc:
                    result = {
                        "ok": False,
                        "error": {"code": "DIALOGUE_REJECTED", "message": str(exc)},
                    }
                return remember("submit_dialogue", result)

            registry.register(
                ToolSpec(
                    "submit_dialogue",
                    "保存当前讨论焦点、待澄清问题及其解决依据、用户对助理的询问；只读分析，不发送消息。",
                    AttentionDialogueReport if context.get("coordination_signal_version") else DialogueReport,
                    submit_dialogue,
                )
            )
        if context.get("employee_graph_version", 0) >= 2:
            from app.tools.group_participants import group_participants_tool

            registry.register(
                group_participants_tool(
                    context["chat_id"],
                    lambda result: remember("get_group_participants", result),
                )
            )
        model = ModelSettings.from_env()
        provider = OpenAICompatibleClient(
            model, max_tokens=10000, response_timeout=150.0, stream=True
        )

        class ConversationProtocolClient:
            async def complete(self, messages, tools=None):
                name = next_conversation_tool(trace, context)
                # Keep all prior tool messages for recovery, but expose only the
                # next legal action. No extra free-form analysis before submission.
                allowed = [t for t in (tools or []) if t["function"]["name"] == name]
                return await provider.complete(
                    messages,
                    tools=allowed or tools,
                    tool_choice=(
                        {"type": "function", "function": {"name": name}}
                        if name
                        else "none"
                    ),
                )

        runtime = AgentRuntime(
            ConversationProtocolClient(),
            ToolExecutor(registry),
            PROMPT
            + (DIALOGUE_PROMPT if context.get("business_context_version") else "")
            + (COORDINATION_PROMPT if context.get("coordination_signal_version") else ""),
            max_model_rounds=10 if context.get("business_context_version") else 8,
        )
        try:
            result = await asyncio.wait_for(
                runtime.run(
                    goal,
                    checkpoint_writer=checkpoint_writer,
                    checkpoint_data=checkpoint_data,
                ),
                360,
            )
        except TimeoutError:
            raise AgentError("会话整理超过总执行时限") from None
        try:
            topics, binding, _, _ = protocol_state(result["tool_trace"], context)
            if topics is None or binding is None:
                raise ValueError("缺少两阶段提交")
        except ValueError:
            raise CheckpointRecoveryError("会话检查点协议不完整或引用无效") from None
        result["conversation"] = {**topics, **binding}
        if context.get("business_context_version"):
            # 只接受最后一次话题/绑定提交之后的会话状态，拒绝重提话题后的过期状态。
            last_binding = max(
                i
                for i, t in enumerate(result["tool_trace"])
                if t["name"] in ("submit_topics", "submit_bindings")
                and t["result"].get("ok")
            )
            reports = [
                t["result"]["result"]
                for t in result["tool_trace"][last_binding + 1 :]
                if t["name"] == "submit_dialogue" and t["result"].get("ok")
            ]
            if not reports:
                raise CheckpointRecoveryError("未提交业务会话状态")
            result["dialogue"] = validate_dialogue(reports[-1], context, topics)
        rosters = [
            t["result"]["result"]
            for t in result["tool_trace"]
            if t["name"] == "get_group_participants" and t["result"].get("ok")
        ]
        if rosters:
            result["participants"] = rosters[-1]
        result["model"] = model.model
        return result


COORDINATION_PROMPT = """
submit_dialogue.coordination_blockers 只提交仍需项目负责人协调的工作分歧。通读同话题的后续进展。
每项须列两名不同成员各自立场的逐字引文，并引用原话说明哪项具体工作因此受到影响。
在 summary 客观解释冲突及影响，decision_needed 说明需要决定什么。不要评价个人或猜测动机。
即使未出现任务编号、无人向助理提问，也应识别有依据的工作阻塞。
仅有情绪、玩笑、普通技术讨论、单人观点、缺少明确影响或后续已解决时，返回空列表。
"""


DIALOGUE_PROMPT = """
本版本还必须在 submit_bindings 成功后调用 submit_dialogue，成功后才结束。
get_conversation.business_context 是带版本的业务记忆：任务工作流、职责、上轮解释、待澄清问题和助理已发出的通知。
先理解旧任务、职责和未决问题，再判断新消息是在补充、回答、更正、另起话题还是闲聊。短句和单独 @ 不能脱离这个状态解释。
旧模型解释不是事实，必须对照本轮原话核查；人工确认字段与来源冲突应保留，不擅自改写。
assistant_dialogue 用于理解回复对象，不是人的任务指令，也不能证明对方已接单。
submit_dialogue.focus_topic_keys 表示目前仍在讨论的少量焦点。
questions 记录明确提问或真实歧义（例如“剩下的一个”是谁），evidence 引用引发问题的原文，topic_key 可空；open 必须 resolution=null；后续消息澄清才 resolved，后续明确放弃才 superseded，并逐字引用后续 resolution。不要用职责已匹配推断具体任务已接单。
如果问题依赖某项职责的负责人身份，depends_on_work_type 填写原文工作类别；程序会用本轮身份核验结果解除已解决的身份歧义，不依赖模型自行猜测。其他疑问该字段为null。
inquiries 记录用户的询问、承接上文的追问，以及明确委托本助理催办某任务的请求（即使不带问号）。催办属于对已有工作的协调，不另建一条任务。addressed_to_assistant 仅当请求确实给本助理，而非其他群成员/机器人。单纯 @、别人的命令、转述和玩笑都不能授权助理执行。
尤其要回看此前对话焦点：已经建立的任务目标与负责人、当前职责分工、等待的身份澄清。带机器人 @ 的后续消息可能为“剩下的一个”补充身份，应优先验证该解释，而非一律闲聊。
"""
