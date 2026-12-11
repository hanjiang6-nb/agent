"""固定授权的项目任务表与风险表；不接受客户端传入任意表格地址。"""
import os
from dataclasses import dataclass
from urllib.parse import urlparse

from app.integrations.feishu.client import FeishuAPIError, FeishuClient


def text_value(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(v.get("text", "") for v in value if isinstance(v, dict))
    return ""


@dataclass(frozen=True)
class BoardSettings:
    app_token: str
    tasks_table: str
    risks_table: str
    base_url: str = "https://feishu.cn"

    @classmethod
    def from_env(cls):
        values = [os.getenv(key, "").strip() for key in (
            "FEISHU_BITABLE_APP_TOKEN", "FEISHU_TASKS_TABLE_ID", "FEISHU_RISKS_TABLE_ID")]
        if not all(v and v.isascii() and v.isalnum() for v in values):
            raise ValueError("多维表格尚未配置完整")
        if values[1] == values[2]:
            raise ValueError("任务表和风险表必须分开配置")
        base_url = os.getenv("FEISHU_BITABLE_BASE_URL", "https://feishu.cn").strip().rstrip("/")
        url = urlparse(base_url)
        if (url.scheme != "https" or not url.hostname or
            not (url.hostname == "feishu.cn" or url.hostname.endswith(".feishu.cn")) or
            url.username or url.password or url.port or url.path or url.query or url.fragment):
            raise ValueError("无效的飞书站点地址")
        return cls(*values, base_url)


class ProjectBoard:
    def __init__(self, client: FeishuClient, settings: BoardSettings):
        self.client, self.settings = client, settings

    def path(self, table):
        if table not in (self.settings.tasks_table, self.settings.risks_table):
            raise ValueError("表格不在允许范围内")
        return f"bitable/v1/apps/{self.settings.app_token}/tables/{table}"

    def records(self, table):
        """当前小规模项目最多读取 20 页；超限报错，不把部分数据当作全量。"""
        token, seen, items = None, set(), []
        for _ in range(20):
            params = {"page_size": 100}
            if token:
                params["page_token"] = token
            data = self.client.get(self.path(table) + "/records", params)
            if (not isinstance(data.get("items"), list)
                    or not isinstance(data.get("has_more"), bool)):
                raise FeishuAPIError("invalid_records_page")
            items.extend(data.get("items") or [])
            if not data.get("has_more"):
                return items
            token = data.get("page_token")
            if not token or token in seen:
                raise FeishuAPIError("invalid_pagination")
            seen.add(token)
        raise FeishuAPIError("board_page_limit")

    def task(self, record_id):
        return next((r for r in self.records(self.settings.tasks_table)
                     if r["record_id"] == record_id), None)

    def risks_with_key(self, key):
        return [r for r in self.records(self.settings.risks_table)
                if text_value(r.get("fields", {}).get("风险编号")) == key]

    def create_risk(self, fields, client_token):
        data = self.client.request("POST", self.path(self.settings.risks_table) + "/records",
                                   json={"fields": fields}, params={"client_token": client_token})
        record = data.get("record") if isinstance(data, dict) else None
        if not isinstance(record, dict) or not record.get("record_id"):
            raise FeishuAPIError("invalid_created_record")
        return record

    def create_task(self, fields, client_token, *, before_send=None):
        data = self.client.request(
            "POST", self.path(self.settings.tasks_table) + "/records",
            json={"fields": fields}, params={"client_token": client_token},
            before_send=before_send,
        )
        record = data.get("record") if isinstance(data, dict) else None
        if not isinstance(record, dict) or not record.get("record_id"):
            raise FeishuAPIError("invalid_created_record")
        return record

    def update_task(self, record_id, fields, *, before_send=None):
        data = self.client.request(
            "PUT", self.path(self.settings.tasks_table) + "/records/" + record_id,
            json={"fields": fields}, before_send=before_send,
        )
        record = data.get("record") if isinstance(data, dict) else None
        if not isinstance(record, dict) or not record.get("record_id"):
            raise FeishuAPIError("invalid_updated_record")
        return record

    def url(self, table):
        self.path(table)
        return f"{self.settings.base_url}/base/{self.settings.app_token}?table={table}"
