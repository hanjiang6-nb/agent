"""在真实数据库/网关中验证失败定位。先停止常驻 Worker，使用无效模型名运行本脚本。"""
import asyncio
import json
import os
from pathlib import Path
from uuid import UUID, uuid4

import httpx
from sqlalchemy import func, select, update

from app.agent.factory import build_agent_runtime
from app.core.observability import configure_logging
from app.db.session import SessionLocal
from app.execution.run_executor import execute_run
from app.models.run import Run
from app.repositories.run_execution import claim_next_run
from app.worker import run_once


report = {"checks": [], "completed": False}


def check(name, condition):
    report["checks"].append({"case": name, "passed": bool(condition)})
    if not condition:
        raise AssertionError(name)


def get_row(run_id):
    with SessionLocal() as session:
        return session.get(Run, UUID(run_id)).to_dict(include_execution=True)


async def main():
    if os.environ.get("LLM_MODEL") != "checkpoint-diagnostic-nonexistent-model":
        raise RuntimeError("本脚本必须显式指定故障注入模型，禁止修改默认模型配置")
    with SessionLocal() as session:
        check("no_other_pending_tasks", session.scalar(select(func.count()).select_from(Run).where(Run.status == "pending")) == 0)
    runtime = build_agent_runtime()
    worker_id = "error-audit-" + uuid4().hex
    with httpx.Client(base_url="http://api:8000", timeout=10) as client:
        response = client.post("/api/v1/runs", json={"title": "诊断验收：模型路由失败", "goal": "只回复连接正常"})
        check("failure_task_created", response.status_code == 201)
        task = response.json()
        report["model_failure_id"] = task["id"]
        check("failure_task_processed", await run_once(worker_id, runtime))
        saved = get_row(task["id"])
        report["model_failure_database"] = saved
        report["model_failure_api"] = client.get("/api/v1/runs/" + task["id"]).json()
        check("model_failure_persisted", saved["status"] == "failed" and saved["error"] is not None)
        check("gateway_http_failure", "HTTP" in saved["error"])
        check("first_checkpoint_preserved", saved["checkpoint"]["sequence"] == 1 and saved["checkpoint"]["phase"] == "model_ready")
        check("model_failure_no_result", saved["result"] is None and not saved["checkpoint"]["tool_trace"])
        check("model_failure_api_matches", report["model_failure_api"]["status"] == saved["status"] and report["model_failure_api"]["error"] == saved["error"])

        response = client.post("/api/v1/runs", json={"title": "诊断验收：旧执行版本被拒绝", "goal": "计算128乘37"})
        check("rejection_task_created", response.status_code == 201)
        created = response.json()
        report["checkpoint_rejection_id"] = created["id"]
        claimed = await asyncio.to_thread(claim_next_run, worker_id)
        check("rejection_task_claimed", str(claimed["id"]) == created["id"])
        with SessionLocal.begin() as session:
            session.execute(update(Run).where(Run.id == claimed["id"]).values(execution_version=Run.execution_version + 1))
        await execute_run(claimed, worker_id, runtime)
        saved = get_row(created["id"])
        report["checkpoint_rejection_before_cleanup"] = saved
        check("stale_execution_did_not_write", saved["checkpoint"] is None and saved["result"] is None and saved["status"] == "running")
        # 仅为本次故障注入任务人工结案；不声称系统已支持自动恢复。
        with SessionLocal.begin() as session:
            cleaned = session.execute(update(Run).where(
                Run.id == claimed["id"], Run.worker_id == worker_id,
                Run.execution_version == claimed["execution_version"] + 1, Run.status == "running",
            ).values(status="needs_attention", error="故障注入验收结束：人工标记待处理，未自动恢复",
                     lease_expires_at=None, finished_at=func.clock_timestamp(), updated_at=func.clock_timestamp()
                     ).returning(Run.id)).scalar_one_or_none()
        check("test_task_only_cleaned", cleaned is not None)
        report["completed"] = True


if __name__ == "__main__":
    configure_logging()
    try:
        asyncio.run(main())
    finally:
        report["passed"] = report["completed"] and all(c["passed"] for c in report["checks"])
        Path("/verification/execution-errors.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8",
        )
