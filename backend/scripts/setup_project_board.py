"""在用户新建且已授权的 Base 内初始化业务表；可重跑，不覆盖已填写的数据。

python -m scripts.setup_project_board --base TOKEN --initial-table TABLE_ID
失败后核对飞书实际结构再重跑；脚本不会删除表、字段或记录。
"""
import argparse
import json

from app.integrations.feishu.client import FeishuClient, FeishuAPIError
from app.integrations.feishu.settings import FeishuSettings
from app.integrations.feishu.bitable import BoardSettings, ProjectBoard


def field(name, kind=1, options=None):
    result = {"field_name": name, "type": kind}
    if options:
        result["property"] = {"options": [{"name": s} for s in options]}
    return result


TASK_FIELDS = [field("任务编号"), field("项目编号"), field("任务名称"), field("负责人"),
               field("截止日期", 5), field("状态", 3, ["待开始", "进行中", "已完成", "受阻"]),
               field("来源群ID"), field("说明")]
RISK_FIELDS = [field("风险编号"), field("项目编号"), field("关联任务记录ID"), field("风险说明"),
               field("风险等级", 3, ["待确认", "低", "中", "高"]),
               field("证据来源", 3, ["任务表", "任务表与群消息"]), field("证据标识"),
               field("处理状态", 3, ["待确认", "已确认", "处理中", "已关闭", "误报"]), field("人工反馈")]


def pages(client, path):
    items, token, seen = [], None, set()
    for _ in range(20):
        data = client.get(path, {"page_size": 100, **({"page_token": token} if token else {})})
        items.extend(data.get("items") or [])
        if not data.get("has_more"):
            return items
        token = data.get("page_token")
        if not token or token in seen:
            raise ValueError("invalid pagination")
        seen.add(token)
    raise ValueError("too many pages")


def ensure_fields(client, root, table_id, expected):
    path = f"{root}/{table_id}/fields"
    fields = pages(client, path)
    if len(fields) == 1 and fields[0]["field_name"] == "文本":
        client.request("PUT", path + "/" + fields[0]["field_id"], json=expected[0])
    actual = {f["field_name"]: f for f in pages(client, path)}
    for f in expected:
        old = actual.get(f["field_name"])
        if old and old["type"] != f["type"]:
            raise ValueError("字段类型不匹配：" + f["field_name"])
        if not old:
            client.request("POST", path, json=f)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True)
    parser.add_argument("--initial-table", required=True)
    args = parser.parse_args()
    if not all(v.isascii() and v.isalnum() for v in (args.base, args.initial_table)):
        raise ValueError("invalid identifiers")
    settings = FeishuSettings.from_env()
    client = FeishuClient(settings)
    try:
        root = f"bitable/v1/apps/{args.base}/tables"
        tables = pages(client, root)
        task_tables = [t for t in tables if t["name"] == "项目任务表"]
        if not task_tables:
            initial = next(t for t in tables if t["table_id"] == args.initial_table)
            if initial["name"] != "数据表":
                raise ValueError("初始表名称已改变，请人工核对，禁止覆盖")
            client.request("PATCH", root + "/" + args.initial_table, json={"name": "项目任务表"})
            task_id = args.initial_table
        elif len(task_tables) == 1:
            task_id = task_tables[0]["table_id"]
        else:
            raise ValueError("发现重名任务表")
        ensure_fields(client, root, task_id, TASK_FIELDS)
        risk_tables = [t for t in pages(client, root) if t["name"] == "风险跟进表"]
        if not risk_tables:
            risk_id = client.request("POST", root, json={"table": {
                "name": "风险跟进表", "default_view_name": "风险列表", "fields": RISK_FIELDS}})["table_id"]
        elif len(risk_tables) == 1:
            risk_id = risk_tables[0]["table_id"]
        else:
            raise ValueError("发现重名风险表")
        ensure_fields(client, root, risk_id, RISK_FIELDS)
        board = ProjectBoard(client, BoardSettings(args.base, task_id, risk_id))
        print(json.dumps({"app_token": args.base, "tasks_table": task_id, "risks_table": risk_id,
                          "tasks_count": len(board.records(task_id)), "risks_count": len(board.records(risk_id))}, ensure_ascii=False))
    finally:
        client.close()


if __name__ == "__main__":
    try:
        main()
    except FeishuAPIError as exc:
        print(json.dumps({"status": "failed", "feishu_code": exc.code,
                          "hint": "99991672: 检查应用身份 API 权限；1254302: 检查本表可管理权限。"}, ensure_ascii=False))
        raise SystemExit(2) from None
