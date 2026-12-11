"""Real HTTP/Worker/Qwen verification; records evidence without fabricating outputs."""

import argparse
import json
import os
from pathlib import Path
from uuid import uuid4
import httpx

OUT = Path("var/verification/engineering")


def main(action):
    OUT.mkdir(parents=True, exist_ok=True)
    base = os.getenv("VERIFY_API_BASE", "http://api:8000")
    with httpx.Client(
        base_url=base,
        headers={"Authorization": "Bearer " + os.environ["EMPLOYEE_OPERATOR_TOKEN"]},
        trust_env=False,
        timeout=30,
    ) as client:

        def call(method, path, body=None, expected=200):
            response = client.request(method, "/api/v1/engineering" + path, json=body)
            if response.status_code != expected:
                raise RuntimeError(
                    f"{method} {path}: {response.status_code} {response.text[:300]}"
                )
            return response.json()

        if action == "start":
            skills = call("GET", "/skills")
            chats = os.environ["FEISHU_ALLOWED_CHAT_IDS"].split(",")
            assert len(chats) == 1
            evidence = {"requests": [], "checks": {}}
            denied = httpx.get(base + "/api/v1/engineering/metrics", trust_env=False)
            assert denied.status_code == 401
            evidence["checks"]["unauthorized"] = denied.status_code
            goals = {
                "project-digest": "基于当前项目的真实任务和群消息，形成项目进展简报，区分已证实的进展与待确认事项。",
                "test-plan": "为本项目的飞书私聊自动接收与回复设计测试方案，重点覆盖消息去重、授权撤销、Worker 重启和上下文隔离。",
                "release-readiness": "检查本项目飞书数字员工的发布就绪情况，结合知识库部署与恢复文档，列出已证实条件、缺失测试证据和回退步骤。",
            }
            for skill in skills:
                if skill["slug"] not in goals:
                    continue
                body = {
                    "request_id": str(uuid4()),
                    "skill_id": skill["id"],
                    "version": skill["revision"],
                    "chat_id": chats[0],
                    "goal": goals[skill["slug"]],
                }
                if not skill["published_version"]:
                    call(
                        "POST",
                        f"/skills/{skill['id']}/publish",
                        {
                            "version": skill["revision"],
                            "expected_revision": skill["revision"],
                        },
                        409,
                    )
                result = call("POST", "/executions", body, 202)
                duplicate = call("POST", "/executions", body, 202)
                assert duplicate["run_id"] == result["run_id"] and duplicate["reused"]
                call(
                    "POST",
                    "/executions",
                    {**body, "goal": body["goal"] + "改变参数"},
                    409,
                )
                evidence["requests"].append(
                    {"slug": skill["slug"], "body": body, "run_id": result["run_id"]}
                )
            evidence["checks"].update(
                duplicate_reused=True,
                changed_input_rejected=409,
                publish_without_acceptance_rejected=409,
            )
            (OUT / "requests.json").write_text(
                json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            print(json.dumps(evidence, ensure_ascii=False))
        else:
            evidence = json.loads((OUT / "requests.json").read_text(encoding="utf-8"))
            evidence["runs"] = [
                call("GET", "/executions/" + r["run_id"]) for r in evidence["requests"]
            ]
            evidence["metrics"] = call("GET", "/metrics")
            (OUT / "latest.json").write_text(
                json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            print(
                json.dumps(
                    {
                        "runs": [
                            {
                                "id": r["run_id"],
                                "name": r["name"],
                                "status": r["status"],
                                "error": r["error"],
                                "phase": r["phase"],
                                "sections": len(
                                    (r["result"] or {})
                                    .get("artifact", {})
                                    .get("sections", [])
                                ),
                            }
                            for r in evidence["runs"]
                        ],
                        "metrics": evidence["metrics"],
                    },
                    ensure_ascii=False,
                )
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["start", "status"])
    main(parser.parse_args().action)
