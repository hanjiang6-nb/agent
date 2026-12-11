"""扩展现有状态字段，保留字段 ID、已有选项 ID 和所有记录。可重复执行。"""

import json
from app.integrations.feishu.settings import FeishuSettings
from app.integrations.feishu.client import FeishuClient
from app.integrations.feishu.bitable import BoardSettings, ProjectBoard
from scripts.setup_project_board import pages


def main():
    config = BoardSettings.from_env()
    client = FeishuClient(FeishuSettings.from_env())
    try:
        path = ProjectBoard(client, config).path(config.tasks_table) + "/fields"
        field = next(f for f in pages(client, path) if f["field_name"] == "状态")
        assert field["type"] == 3, "状态字段必须为单选"
        old = field["property"]["options"]
        needed = [v for v in ("待验收", "已取消") if v not in {o["name"] for o in old}]
        if needed:
            client.request(
                "PUT",
                path + "/" + field["field_id"],
                json={
                    "field_name": "状态",
                    "type": 3,
                    "property": {
                        **field["property"],
                        "options": old + [{"name": n} for n in needed],
                    },
                },
            )
        verified = next(
            f for f in pages(client, path) if f["field_id"] == field["field_id"]
        )
        actual = {o["name"]: o for o in verified["property"]["options"]}
        assert all(actual[o["name"]]["id"] == o["id"] for o in old)
        assert all(n in actual for n in ("待验收", "已取消"))
        print(
            json.dumps(
                {
                    "added": needed,
                    "existing_options_preserved": True,
                    "options": list(actual),
                },
                ensure_ascii=False,
            )
        )
    finally:
        client.close()


if __name__ == "__main__":
    main()
