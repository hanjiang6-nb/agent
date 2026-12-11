"""通过已部署 API 提交真实模型任务，独立连接数据库观察运行中检查点。"""
import json
import time
from pathlib import Path
from uuid import UUID

import httpx

from app.db.session import SessionLocal
from app.models.run import Run


report = {"checks": [], "samples": [], "completed": False}


def check(name, condition):
    report["checks"].append({"case": name, "passed": bool(condition)})
    print(f"{name}: {bool(condition)}", flush=True)
    if not condition:
        raise AssertionError(name)


def main():
    with httpx.Client(base_url="http://127.0.0.1:8000", timeout=10) as client:
        for endpoint in ("/healthz", "/readyz"):
            check(endpoint, client.get(endpoint).status_code == 200)
        response = client.post("/api/v1/runs", json={
            "title": "Worker 运行中检查点验收",
            "goal": "请先用计算工具计算128乘37，再根据第一次工具结果减去200。"
                    "每轮只调用一次工具。最终先给出实付金额，再写900至1100字的中文"
                    "采购预算说明，包含费用构成、优惠核对和预算管理建议。",
        })
        check("created_201", response.status_code == 201)
        created = response.json()
        report["created"] = created
        check("created_pending", created["status"] == "pending")
        run_id = UUID(created["id"])
        deadline = time.monotonic() + 240
        last_key = None
        while time.monotonic() < deadline:
            # 每次使用新 Session，确保读取的是已提交的数据库状态。
            with SessionLocal() as session:
                saved = session.get(Run, run_id).to_dict(include_execution=True)
            checkpoint = saved["checkpoint"]
            key = (saved["status"], checkpoint["sequence"] if checkpoint else None)
            if key != last_key:
                report["samples"].append(saved)
                print(json.dumps({
                    "id": str(run_id), "status": saved["status"],
                    "sequence": checkpoint["sequence"] if checkpoint else None,
                    "phase": checkpoint["phase"] if checkpoint else None,
                    "round": checkpoint["round_number"] if checkpoint else None,
                    "saved_tool_results": len(checkpoint["tool_trace"]) if checkpoint else 0,
                }), flush=True)
                last_key = key
            if saved["status"] in ("succeeded", "failed", "needs_attention"):
                break
            time.sleep(0.1)

        report["final_database"] = saved
        response = client.get("/api/v1/runs/" + str(run_id))
        report["final_api"] = response.json()
        check("query_200", response.status_code == 200)
        check("task_succeeded", saved["status"] == "succeeded")
        running = [s for s in report["samples"] if s["status"] == "running" and s["checkpoint"]]
        check("checkpoint_visible_while_running", bool(running))
        check("tool_results_visible_while_running", any(s["checkpoint"]["tool_trace"] for s in running))
        observed = [s["checkpoint"]["sequence"] for s in running]
        check("running_sequence_advances", len(set(observed)) >= 2 and observed == sorted(observed))
        checkpoint = saved["checkpoint"]
        result = saved["result"]
        check("final_checkpoint_completed", checkpoint["phase"] == "completed")
        check("checkpoint_matches_result",
              checkpoint["steps"] == result["steps"] and
              checkpoint["tool_trace"] == result["tool_trace"] and
              checkpoint["messages"][-1] == {"role": "assistant", "content": result["answer"]} and
              checkpoint["round_number"] == result["rounds"])
        check("checkpoint_sequence_count",
              checkpoint["sequence"] == result["rounds"] + 2 * len(result["tool_trace"]) + 1)
        values = [x["result"].get("result") for x in result["tool_trace"] if x["name"] == "calculate"]
        check("real_calculation", values == [4736.0, 4536.0])
        tool_messages = [m for m in checkpoint["messages"] if m["role"] == "tool"]
        check("tool_context_saved", len(tool_messages) == len(result["tool_trace"]) and all(
            m["tool_call_id"] == t["tool_call_id"] and json.loads(m["content"]) == t["result"]
            for m, t in zip(tool_messages, result["tool_trace"])))
        check("api_matches_database", report["final_api"]["result"] == result and report["final_api"]["status"] == saved["status"])
        check("internal_checkpoint_not_exposed", "checkpoint" not in report["final_api"])
        check("finished_and_lease_cleared", saved["finished_at"] is not None and saved["lease_expires_at"] is None)
        report["completed"] = True


if __name__ == "__main__":
    try:
        main()
    finally:
        report["passed"] = report["completed"] and all(c["passed"] for c in report["checks"])
        Path("/tmp/worker-checkpoint-verification.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
        )
