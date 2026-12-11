"""真实模型任务的进程中断验收。宿主看到 ready.json 后 SIGKILL Worker，再启动它。"""
import json
import time
from copy import deepcopy
from pathlib import Path
from uuid import UUID

import httpx
from sqlalchemy import func, select

from app.agent.checkpoint import AgentCheckpoint
from app.db.session import SessionLocal
from app.models.run import Run
from app.repositories.run_checkpoint import save_checkpoint
from app.repositories.run_execution import finish_run
from app.repositories.run_lease import renew_lease


directory = Path("/verification")
report = {"checks": [], "passed": False}


def check(name, passed):
    report["checks"].append({"case": name, "passed": bool(passed)})
    print(name, bool(passed), flush=True)
    if not passed:
        raise AssertionError(name)


def write(name, data):
    temporary = directory / (name + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    temporary.replace(directory / name)


def read_run(run_id):
    with SessionLocal() as session:
        return session.get(Run, run_id).to_dict(include_execution=True)


def main():
    with SessionLocal() as session:
        check("queue_initially_idle", session.scalar(select(func.count()).select_from(Run).where(
            Run.status.in_(["pending", "running"]))) == 0)
    with httpx.Client(base_url="http://api:8000", timeout=10) as client:
        check("health_200", client.get("/healthz").status_code == 200)
        check("ready_200", client.get("/readyz").status_code == 200)
        response = client.post("/api/v1/runs", json={
            "title": "真实 Worker 中断接管验收",
            "goal": "请先用计算工具计算128乘37，再根据第一次工具结果减去200。"
                    "每轮只调用一次工具。最终先给出实付金额，再写900至1100字的中文"
                    "采购预算说明，包含费用构成、优惠核对和预算管理建议。",
        })
        check("created_201", response.status_code == 201)
        report["created"] = response.json()
        run_id = UUID(report["created"]["id"])
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            old = read_run(run_id)
            cp = old["checkpoint"]
            if old["status"] == "running" and cp and cp["phase"] == "model_ready" and cp["round_number"] == 3:
                break
            if old["status"] in {"succeeded", "failed", "needs_attention"}:
                raise AssertionError("Task ended before the requested interruption point")
            time.sleep(0.05)
        else:
            raise TimeoutError("Interruption checkpoint not reached")
        check("two_real_tool_results_saved", [item["result"].get("result") for item in cp["tool_trace"]] == [4736, 4536])
        report["before_kill"] = old
        write("ready.json", {"run_id": str(run_id), "worker_id": old["worker_id"], "version": old["execution_version"]})
        print("READY_TO_KILL", str(run_id), flush=True)

        deadline = time.monotonic() + 30
        while not (directory / "killed.json").exists():
            if time.monotonic() >= deadline:
                raise TimeoutError("Host did not confirm Worker interruption")
            time.sleep(0.1)
        marker = json.loads((directory / "killed.json").read_text(encoding="utf-8-sig"))
        check("worker_process_killed", marker["exit_code"] == 137)
        stopped = read_run(run_id)
        report["after_kill"] = stopped
        check("task_not_finished_by_old_worker", stopped["status"] == "running" and stopped["execution_version"] == old["execution_version"])
        lease_deadline = stopped["lease_expires_at"]
        deadline = time.monotonic() + 180
        stale_checked = False
        while time.monotonic() < deadline:
            saved = read_run(run_id)
            if saved["execution_version"] > old["execution_version"] and not stale_checked:
                report["takeover"] = saved
                check("new_worker_identity", saved["worker_id"] != old["worker_id"])
                check("version_incremented_once", saved["execution_version"] == old["execution_version"] + 1)
                check("takeover_after_natural_lease_expiry", saved["heartbeat_at"] >= lease_deadline)
                check("original_start_preserved", saved["started_at"] == old["started_at"])
                old_identity = dict(run_id=run_id, worker_id=old["worker_id"], execution_version=old["execution_version"])
                check("stale_heartbeat_rejected", not renew_lease(**old_identity))
                stale_snapshot = deepcopy(cp)
                stale_snapshot["sequence"] = saved["checkpoint"]["sequence"] + 1
                check("stale_checkpoint_rejected", not save_checkpoint(
                    **old_identity, checkpoint=AgentCheckpoint.model_validate(stale_snapshot)))
                check("stale_final_result_rejected", not finish_run(
                    **old_identity, status="succeeded", result={"answer": "stale-worker-result"}))
                stale_checked = True
                print("TAKEOVER_OBSERVED", saved["worker_id"], flush=True)
            if saved["status"] in {"succeeded", "failed", "needs_attention"}:
                break
            time.sleep(0.1)
        report["final_database"] = saved
        response = client.get("/api/v1/runs/" + str(run_id))
        report["final_api"] = response.json()
        check("takeover_observed", stale_checked)
        check("query_200", response.status_code == 200)
        check("task_succeeded", saved["status"] == "succeeded")
        result = saved["result"]
        check("saved_tool_results_reused", result["tool_trace"] == cp["tool_trace"])
        check("history_steps_preserved", result["steps"][:-1] == cp["steps"])
        check("resumed_same_round", result["rounds"] == cp["round_number"])
        check("final_checkpoint_consistent", saved["checkpoint"]["phase"] == "completed"
              and saved["checkpoint"]["sequence"] > cp["sequence"]
              and saved["checkpoint"]["steps"] == result["steps"]
              and saved["checkpoint"]["messages"][-1]["content"] == result["answer"])
        check("api_matches_database", report["final_api"]["status"] == saved["status"]
              and report["final_api"]["result"] == result)
        check("lease_cleared", saved["lease_expires_at"] is None and saved["finished_at"] is not None)
        report["passed"] = True


if __name__ == "__main__":
    try:
        main()
    finally:
        write("report.json", report)
