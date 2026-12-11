"""人员清单工具：群由服务端绑定，模型不能自行扩大查询范围。"""

import asyncio
from pydantic import BaseModel, ConfigDict
from app.integrations.feishu.settings import FeishuSettings
from app.services.feishu_directory import display_directory
from app.tools.base import ToolSpec


class GroupParticipantsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


def group_participants_tool(chat_id, record_result):
    async def execute(_):
        if chat_id not in FeishuSettings.from_env().allowed_chat_ids:
            return record_result(
                {
                    "ok": False,
                    "error": {
                        "code": "SOURCE_DENIED",
                        "message": "当前群已不在授权范围",
                    },
                }
            )
        directory = await asyncio.to_thread(display_directory, force_refresh=True)
        value = {
            "scope_kind": "project_team",
            "project_id": chat_id,
            "chat_id": chat_id,
            "chat_name": directory.get("chats", {}).get(chat_id),
            "members": directory.get("members", {}).get(chat_id, {}),
            "bots": directory.get("bots", {}).get(chat_id, []),
            "observed_mentions": directory.get("observed_mentions", {}).get(
                chat_id, []
            ),
            "counts": directory.get("groups", {}).get(chat_id, {}),
            "unavailable": [
                i for i in directory["unavailable"] if i["chat_id"] == chat_id
            ],
            "limitations": [
                "机器人数量包含未取得身份的机器人，不能给未知机器人编造账号。",
                "出现未知机器人或成员接口不完整时，剩余人数不能作为唯一身份依据。",
            ],
        }
        return record_result({"ok": True, "result": value})

    return ToolSpec(
        "get_group_participants",
        "查询当前授权群的真人名单、已识别机器人、总人数及完整性；理解人物指代前调用。",
        GroupParticipantsInput,
        execute,
    )
