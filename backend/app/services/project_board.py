"""业务边界：证据校验 → 预留写入身份 → 一次发送 → 核验/复用。"""
import hashlib
import json
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.db.session import SessionLocal
from app.integrations.feishu.bitable import ProjectBoard, text_value
from app.integrations.feishu.client import FeishuAPIError
from app.models.feishu import FeishuMessage
from app.repositories.board_writes import claim_send, mark, reserve


class BoardProblem(Exception):
    def __init__(self, status, code, message):
        self.status, self.code, self.message = status, code, message


class RiskInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    risk_key: str = Field(pattern=r"^[A-Za-z0-9_-]{3,80}$")
    task_record_id: str = Field(pattern=r"^rec[A-Za-z0-9]{1,80}$")
    summary: str = Field(min_length=5, max_length=2000)
    level: Literal["待确认", "低", "中", "高"] = "待确认"
    message_ids: list[str] = Field(default_factory=list, max_length=20)


def write_risk(board: ProjectBoard, feishu_settings, payload: RiskInput):
    task = board.task(payload.task_record_id)
    if task is None:
        raise BoardProblem(404, "TASK_NOT_FOUND", "关联任务不在当前授权任务表内")
    task_fields = task.get("fields", {})
    project_id = text_value(task_fields.get("项目编号"))
    chat_id = text_value(task_fields.get("来源群ID"))
    if not project_id:
        raise BoardProblem(422, "PROJECT_REQUIRED", "请先在任务表填写项目编号")
    messages = []
    ids = sorted(set(payload.message_ids))
    if ids:
        if chat_id not in feishu_settings.allowed_chat_ids:
            raise BoardProblem(403, "SOURCE_DENIED", "任务关联群不在授权范围内")
        with SessionLocal() as session:
            rows = session.scalars(select(FeishuMessage).where(
                FeishuMessage.app_id == feishu_settings.app_id,
                FeishuMessage.chat_id == chat_id,
                FeishuMessage.message_id.in_(ids), FeishuMessage.deleted.is_(False),
            )).all()
            if len(rows) != len(ids):
                raise BoardProblem(403, "SOURCE_DENIED", "消息证据不存在、已撤回或不属于该任务的授权群")
            messages = [{"message_id": r.message_id, "text": r.text,
                         "update_time_ms": r.update_time_ms} for r in rows]
    normalized = payload.model_dump()
    normalized["message_ids"] = ids
    digest = hashlib.sha256(json.dumps(normalized, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    fields = {"风险编号": payload.risk_key, "项目编号": project_id,
              "关联任务记录ID": payload.task_record_id, "风险说明": payload.summary,
              "风险等级": payload.level, "证据来源": "任务表与群消息" if ids else "任务表",
              "证据标识": "\n".join([payload.task_record_id, *ids]), "处理状态": "待确认"}
    return deliver_risk(board, fields, {"task": task, "messages": messages}, payload_hash=digest)


def deliver_risk(board, fields, evidence, *, payload_hash=None, allow_send=True):
    """通用风险写入协议：ready 可安全重试；sending/未知状态仅核验，不再次发送。"""
    target = board.settings.app_token + "/" + board.settings.risks_table
    key = fields["风险编号"]
    digest = payload_hash or hashlib.sha256(json.dumps(fields, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    _, entry = reserve(target, key, digest, fields, evidence, state="ready")
    if entry["payload_hash"] != digest:
        raise BoardProblem(409, "IDEMPOTENCY_CONFLICT", "同一风险编号已用于不同参数，请核对业务身份")
    if entry["state"] == "succeeded":
        return {"state": "succeeded", "record_id": entry["record_id"], "reused": True}
    # 先核验远端已有记录；旧请求只核验，绝不再次 POST。
    found = board.risks_with_key(key)
    expected = entry["fields"]
    immutable = ("风险编号", "项目编号", "关联任务记录ID", "风险说明", "证据来源", "证据标识")
    if "人工反馈" in expected:
        # 审核写回必须能核实全部批准内容；远端已被编辑则转人工核验。
        immutable += ("人工反馈", "风险等级", "处理状态")
    if len(found) == 1 and all(text_value(found[0]["fields"].get(k)) == expected[k] for k in immutable):
        mark(target, key, state="succeeded", record_id=found[0]["record_id"])
        return {"state": "succeeded", "record_id": found[0]["record_id"], "reused": True}
    if found or entry["state"] != "ready" or not allow_send:
        raise BoardProblem(409, "WRITE_UNCONFIRMED", "写入结果待核验；未再次发送，请人工核对风险表与写入账本")
    if not claim_send(target, key):
        raise BoardProblem(409, "WRITE_IN_PROGRESS", "另一执行者已取得发送权，请稍后核验")
    try:
        record = board.create_risk(entry["fields"], entry["client_token"])
    except (httpx.HTTPError, FeishuAPIError) as exc:
        mark(target, key, state="needs_confirmation",
             error_code=exc.code if isinstance(exc, FeishuAPIError) else type(exc).__name__)
        raise BoardProblem(409, "WRITE_UNCONFIRMED", "外部写入结果未确认；保留现场，再次请求只核验结果") from None
    if not isinstance(record, dict) or not record.get("record_id"):
        raise BoardProblem(409, "WRITE_UNCONFIRMED", "飞书未返回有效记录标识，请核验写入结果")
    mark(target, key, state="succeeded", record_id=record["record_id"])
    return {"state": "succeeded", "record_id": record["record_id"], "reused": False}
