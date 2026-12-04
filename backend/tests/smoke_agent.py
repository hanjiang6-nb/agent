"""真实 HTTP 和模型验证，需要已启动 API；不替换任何依赖。"""
import asyncio
import json
import os
import time

import httpx


async def main():
    report = {"configured_model": os.getenv("LLM_MODEL"), "checks": []}
    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:8000", timeout=330, trust_env=False
    ) as client:
        for path in ["/healthz", "/readyz", "/openapi.json"]:
            response = await client.get(path)
            entry = {"case": path, "status": response.status_code}
            if path == "/openapi.json":
                paths = response.json().get("paths", {})
                entry["routes"] = sorted(paths)
                entry["passed"] = response.status_code == 200 and all(
                    route in paths for route in [
                        "/healthz", "/readyz", "/api/v1/agent/chat",
                        "/api/v1/runs/validate",
                    ]
                )
            else:
                entry.update(body=response.json(), passed=response.status_code == 200)
            report["checks"].append(entry)

        response = await client.post("/api/v1/runs/validate", json={"goal": "  学习 Agent  "})
        body = response.json()
        report["checks"].append({
            "case": "validate", "status": response.status_code, "body": body,
            "passed": response.status_code == 200 and body.get("data") == {
                "goal": "学习 Agent", "title": ""
            },
        })
        response = await client.post("/api/v1/agent/chat", json={"goal": "   "})
        report["checks"].append({
            "case": "blank_goal", "status": response.status_code,
            "passed": response.status_code == 422,
        })

        async def chat(case, goal):
            started = time.monotonic()
            response = await client.post("/api/v1/agent/chat", json={"goal": goal})
            body = response.json()
            trace = body.get("tool_trace", [])
            passed = response.status_code == 200 and bool(body.get("answer"))
            if case == "multi_step":
                results = [
                    item.get("result", {}).get("result") for item in trace
                    if item.get("result", {}).get("ok")
                ]
                passed = passed and 4736 in results and 4536 in results
            else:
                passed = passed and trace == []
            return {
                "case": case, "goal": goal, "status": response.status_code,
                "seconds": round(time.monotonic() - started, 2),
                "body": body, "passed": passed,
            }

        # 同时请求共享执行器，检查普通问答不会混入计算记录。
        report["checks"].extend(await asyncio.gather(
            chat("multi_step", "每套设备128元，采购37套，再减去200元优惠。请先调用工具计算总价，拿到结果后再调用工具计算实付金额。"),
            chat("plain_chat", "你好，请用一句话介绍你自己，不需要计算。"),
        ))
    report["passed"] = all(item["passed"] for item in report["checks"])
    print(json.dumps(report, ensure_ascii=False))
    return report["passed"]


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(main()) else 1)
