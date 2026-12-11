"""Review actual outputs and audit publication via real authenticated HTTP calls.

This script does not decide whether generated text is correct. Acceptance mode
requires a separately inspected run and an explicit review note.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
from uuid import uuid4
import httpx


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["submit-focused-brief", "accept-and-audit"])
    parser.add_argument("--run")
    parser.add_argument("--feedback")
    args = parser.parse_args()
    out = Path("var/verification/engineering")
    with httpx.Client(
        base_url="http://api:8000/api/v1/engineering",
        headers={"Authorization": "Bearer " + os.environ["EMPLOYEE_OPERATOR_TOKEN"]},
        trust_env=False,
        timeout=30,
    ) as client:
        checks = []

        def call(method, path, body=None, code=200):
            r = client.request(method, path, json=body)
            assert r.status_code == code, (path, r.status_code, r.text[:200])
            checks.append({"method": method, "path": path, "status": r.status_code})
            return r.json()

        skills = call("GET", "/skills")
        if args.action == "submit-focused-brief":
            skill = next(s for s in skills if s["slug"] == "project-digest")
            body = {
                "request_id": str(uuid4()),
                "skill_id": skill["id"],
                "version": skill["revision"],
                "chat_id": os.environ["FEISHU_ALLOWED_CHAT_IDS"].split(",")[0],
                "goal": "给项目指挥整理一次职责与接单核实简报。仅聚焦已登记的指挥、开发、测试分工，以及是否存在明确接单或完成证据；用人员名称描述，不输出任务编号、消息ID或数据库字段。实际进展只写分工来源和已知沟通状态，未知处写待确认。不要把不同任务的测试阶段混为一谈，不推断功能是否开发完成。",
            }
            result = call("POST", "/executions", body, 202)
            (out / "focused-brief.json").write_text(
                json.dumps({**result, "body": body}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            print(json.dumps(result))
            return
        if not args.run or not args.feedback or len(args.feedback) < 20:
            raise SystemExit("A reviewed real run and detailed feedback are required")
        run = call("GET", "/executions/" + args.run)
        assert run["status"] == "succeeded"
        skill = next(s for s in skills if s["id"] == run["skill_id"])
        review_path = "/executions/" + args.run + "/reviews"
        publish_path = "/skills/" + skill["id"] + "/publish"
        approval = {
            "expected_revision": run["review_revision"],
            "verdict": "accepted",
            "feedback": args.feedback,
        }
        reviewed = call("POST", review_path, approval)
        call("POST", review_path, approval, 409)
        concurrent_body = {**approval, "expected_revision": reviewed["revision"]}

        def concurrent_review(_):
            response = client.post(review_path, json=concurrent_body)
            return {"status": response.status_code, "body": response.json()}

        with ThreadPoolExecutor(max_workers=4) as pool:
            competition = list(pool.map(concurrent_review, range(4)))
        assert sorted(r["status"] for r in competition) == [200, 409, 409, 409]
        reviewed = next(r["body"] for r in competition if r["status"] == 200)
        checks.append(
            {
                "operation": "concurrent_review",
                "statuses": [r["status"] for r in competition],
            }
        )
        publication = {
            "expected_revision": skill["revision"],
            "expected_published_version": skill["published_version"],
            "version": run["skill_version"],
        }
        call("POST", publish_path, publication)
        if skill["published_version"] != run["skill_version"]:
            call("POST", publish_path, publication, 409)
        # Revoke and restore only this verified acceptance, exercising the real
        # lifecycle. Both review events remain visible in the audit history.
        rejected = call(
            "POST",
            review_path,
            {
                "expected_revision": reviewed["revision"],
                "verdict": "rejected",
                "feedback": "发布门槛生命周期演练：暂时撤回本次验收，核对最后一份通过意见撤回后发布指针是否清空；不改变产物内容。",
            },
        )
        current = next(s for s in call("GET", "/skills") if s["id"] == skill["id"])
        assert (
            current["published_version"] is None
        ), "last acceptance did not withdraw publication"
        call(
            "POST",
            publish_path,
            {**publication, "expected_published_version": None},
            409,
        )
        call(
            "POST",
            review_path,
            {
                "expected_revision": rejected["revision"],
                "verdict": "accepted",
                "feedback": args.feedback + " 发布门槛撤回演练已完成，恢复本次验收。",
            },
        )
        call("POST", publish_path, {**publication, "expected_published_version": None})
        result = {
            "checks": checks,
            "concurrent_reviews": competition,
            "run": call("GET", "/executions/" + args.run),
            "skills": call("GET", "/skills"),
            "metrics": call("GET", "/metrics"),
        }
        (out / "release-gates.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(
            json.dumps(
                {
                    "checks": len(checks),
                    "published_version": run["skill_version"],
                    "metrics": result["metrics"],
                },
                ensure_ascii=False,
            )
        )


if __name__ == "__main__":
    main()
