"""Record observed review findings; create the next versions and real executions."""
import json
import os
from pathlib import Path
from uuid import uuid4
import httpx


def main():
    output = Path("var/verification/engineering")
    report = json.loads((output / "latest.json").read_text(encoding="utf-8"))
    feedback = {
        "test-plan": "退回：N-01 混淆未授权与已授权用户；不存在 assistant_dialogue 表、context_snapshot 字段、messages 表。应引用真实 ORM 契约，先完成管理员授权，再验证接收。恢复测试须区分检查点阶段。",
        "release-readiness": "退回：数据库恢复前必须先停止写入者并核验备份，不能先恢复在线数据库；默认应回退兼容旧镜像，数据库恢复须人工确认数据丢失边界。历史测试报告不能证明当前版本已通过。",
    }
    additions = {
        "test-plan": "\n所有表名和字段只能使用 contract:runtime 中列出的真实名称。正常用例的前提必须是管理员已授权绑定；无授权应作为拒绝用例。恢复预期须区分 model_ready、completed 与工具阶段。不要虚构日志文件路径或称现有历史报告证明本次用例通过。",
        "release-readiness": "\n严格遵循 contract:runtime 的回退顺序：先排空或停止写入者，再验证备份及 schema 兼容性，优先回退兼容镜像。数据库备份恢复只作为经批准的人工兜底，说明备份后新增数据风险。任务表状态与代码能力可能不一致，应报告来源差异，不能直接断言功能不存在。",
    }
    with httpx.Client(base_url="http://api:8000/api/v1/engineering", headers={"Authorization": "Bearer " + os.environ["EMPLOYEE_OPERATOR_TOKEN"]}, timeout=30, trust_env=False) as client:
        def call(method, path, body=None, code=200):
            r = client.request(method, path, json=body)
            assert r.status_code == code, (r.status_code, r.text[:200])
            return r.json()
        skills = call("GET", "/skills")
        requests = []
        for item in report["requests"]:
            slug = item["slug"]
            if slug not in feedback:
                continue
            execution = call("GET", "/executions/" + item["run_id"])
            call("POST", f"/executions/{item['run_id']}/reviews", {"expected_revision": execution["review_revision"], "verdict": "rejected", "feedback": feedback[slug]})
            s = next(s for s in skills if s["slug"] == slug)
            v = s["versions"][0]
            spec = {k: v[k] for k in ("name", "description", "prompt", "sections")}
            spec["prompt"] += additions[slug]
            created = call("POST", "/skills", {"slug": slug, "expected_revision": s["revision"], **spec}, 201)
            body = {**item["body"], "request_id": str(uuid4()), "version": created["revision"]}
            result = call("POST", "/executions", body, 202)
            requests.append({"slug": slug, "body": body, "run_id": result["run_id"]})
        report["previous_requests"] = report["requests"]
        report["requests"] = [r for r in report["requests"] if r["slug"] not in feedback] + requests
        (output / "v1-reviewed.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        (output / "requests.json").write_text(json.dumps({k: report[k] for k in ("requests", "checks", "previous_requests")}, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(requests, ensure_ascii=False))


if __name__ == "__main__":
    main()
