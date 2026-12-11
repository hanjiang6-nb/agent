"""Grounded operational checklists: the model prioritizes, code owns invariants.

These are proposed test procedures, never fabricated test results.
"""

from typing import Literal
from pydantic import Field
from app.agent.topic_contracts import StrictModel

CHECKS = {
    "authorized_question": (
        "已授权私聊问答",
        "管理员已确认成员身份并建立有效私聊授权。",
        "在授权私聊发送实际项目问题。",
        "工作台出现执行记录；核对飞书回复内容和平台读回，不能只依据本地发送账本。",
    ),
    "follow_up": (
        "连续追问",
        "同一私聊已有完成的问答。",
        "自然追问上一轮问题，不重复背景。",
        "回答正确引用前文；执行详情中的上下文包含同会话历史。",
    ),
    "unauthorized_question": (
        "未授权与撤销授权",
        "使用未授权测试身份，或由管理员撤销已有授权。",
        "再次发送项目问题。",
        "不产生新的业务问答或私有数据回复；保留授权变更和拒绝处理证据。",
    ),
    "duplicate_delivery": (
        "重复投递",
        "使用真实收到的同一消息事件。",
        "在受控测试入口重复投递原事件，保持原消息身份。",
        "只有一条有效消息和业务执行；核对平台没有重复回复。不得伪造外部成功响应。",
    ),
    "worker_recovery": (
        "执行中断与恢复",
        "在独立测试任务的已知检查点暂停或停止 Worker。",
        "等待租约过期，由另一 Worker 接管。",
        "模型准备/完成阶段按校验结果恢复；工具阶段进入人工处理，不盲目重放。旧执行者不能覆盖新状态。",
    ),
    "context_isolation": (
        "会话与项目隔离",
        "两名有相应授权的测试用户；明确各自可见项目。",
        "分别问项目问题及追问，检查各自会话。",
        "不得泄露另一用户私聊历史或未授权项目数据；同项目已授权共享事实可以相同。",
    ),
}

RELEASE_CHECKS = {
    "scope": (
        "发布范围",
        "取得本次提交或发布变更清单，与需求逐项核对；旧任务表状态不能证明代码是否实现。",
    ),
    "tests": (
        "当前版本测试",
        "核对与本次镜像/提交对应的测试和接口、页面验证报告；历史通过数量不能替代本次报告。",
    ),
    "migration": (
        "迁移兼容性",
        "在隔离库验证迁移及旧镜像兼容性；不兼容变更需维护窗口，不能默认自动回退。",
    ),
    "backup": (
        "备份与恢复",
        "核对备份可读性及恢复演练记录；只有备份文件存在不等于恢复成功。",
    ),
    "access": (
        "权限与配置",
        "核对允许项目、应用权限、管理入口、凭证加载和最小权限，不在报告输出密钥。",
    ),
    "rollback": (
        "回退准备",
        "记录当前镜像标识；优先回退兼容镜像并保留数据库。恢复数据库需停止全部写入者并确认数据丢失范围。",
    ),
}


class ChecklistSelection(StrictModel):
    ordered_checks: list[
        Literal[
            "authorized_question",
            "follow_up",
            "unauthorized_question",
            "duplicate_delivery",
            "worker_recovery",
            "context_isolation",
            "scope",
            "tests",
            "migration",
            "backup",
            "access",
            "rollback",
        ]
    ] = Field(min_length=6, max_length=6)
    source_ids: list[str] = Field(min_length=1, max_length=11)


def render_checklist(selection, context):
    kind = context["artifact_contract"]
    catalog = CHECKS if kind == "test_plan_v1" else RELEASE_CHECKS
    if set(selection.ordered_checks) != set(catalog):
        raise ValueError("检查项必须完整且无重复；只能调整核查优先顺序")
    keys = selection.source_ids
    if set(keys) - context["sources"].keys():
        raise ValueError("只能引用本次快照中的来源")
    if context["knowledge_keys"] and not set(keys).intersection(
        context["knowledge_keys"]
    ):
        raise ValueError("需要引用本次检索到的知识作为历史参考")
    keys = list(dict.fromkeys(["contract:runtime", *keys]))
    headings = context["skill"]["sections"]
    if len(headings) != 4:
        raise ValueError("受控检查清单需要四个章节")
    notice = "以下均为待执行或待核实项。本次 Agent 没有运行这些测试，也没有读取当前流水线结果。引用文档仅供历史和设计参考。"
    if kind == "test_plan_v1":

        def case(key):
            title, before, action, expected = CHECKS[key]
            return f"【待执行】{title}\n前提：{before}\n操作：{action}\n预期：{expected}\n证据：保存本次操作时间、对应执行详情及实际平台观察结果。"

        normal = [
            case(k)
            for k in selection.ordered_checks
            if k in {"authorized_question", "follow_up"}
        ]
        adversarial = [
            case(k)
            for k in selection.ordered_checks
            if k not in {"authorized_question", "follow_up"}
        ]
        texts = [
            "范围为飞书私聊接收、问答、授权、上下文及中断恢复。操作仅使用获准的测试身份和项目。\n"
            + notice,
            "\n\n".join(normal),
            "\n\n".join(adversarial),
            "逐项记录实际结果、预期对照、时间和证据位置。未执行不得勾选通过。平台读回、数据库状态与前端显示分别核对；恢复边界和隐私隔离出现偏差须退回。"
            + notice,
        ]
        title = "飞书私聊验收方案（待执行）"
    else:
        checklist = "\n\n".join(
            f"【待核实】{RELEASE_CHECKS[k][0]}：{RELEASE_CHECKS[k][1]}"
            for k in selection.ordered_checks
        )
        texts = [
            "发布范围必须来自本次变更清单。当前输入包含项目记录和参考文档，未包含经核对的本次发布清单，因此暂不确认发布范围。",
            "当前实现契约定义了会话隔离、有效授权、检查点恢复边界与安全回退原则。这些机制的存在不等于本次发布已验证。"
            + notice,
            checklist,
            "发布前核对变更、测试、配置和兼容性，按操作计划排空任务并备份。发布后检查健康接口、鉴权业务 API 和实际页面。失败时优先回退兼容旧镜像。数据库恢复需停止 API、Worker、采集与同步等全部写入者，核验备份并由负责人确认备份后数据损失范围后执行。"
            + notice,
        ]
        title = "发布准备核查清单（待核实）"
    return {
        "title": title,
        "summary": notice,
        "sections": [
            {"heading": h, "content": t, "source_ids": keys}
            for h, t in zip(headings, texts)
        ],
        "uncertainties": [
            "各项实际结果需要独立执行并留证；模型排序和引用选择不构成测试通过或发布批准。",
            "来源同步与文档更新时间可能落后于真实环境，执行前需再次确认。",
        ],
    }
