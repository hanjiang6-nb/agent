"""常驻 Worker 停止时运行：真实数据库故障注入，验证恢复边界，不调用替身模型。"""
import asyncio
import json
import logging
from copy import deepcopy
from datetime import timedelta
from pathlib import Path

import httpx
from sqlalchemy import func, select, update

from app.agent.factory import build_agent_runtime
from app.agent.recovery import validate_checkpoint_for_resume
from app.core.observability import JsonLogFormatter
from app.db.session import SessionLocal
from app.models.run import Run
from app.repositories.runs import create_run
from app.repositories.run_execution import claim_next_run
from app.worker import run_once


report = {"checks": [], "tasks": [], "passed": False}
events = []


def check(name, condition):
    report["checks"].append({"case": name, "passed": bool(condition)})
    print(name, bool(condition), flush=True)
    if not condition:
        raise AssertionError(name)


class Collector(logging.Handler):
    def emit(self, record):
        events.append(json.loads(self.format(record)))


async def main():
    handler = Collector()
    handler.setFormatter(JsonLogFormatter())
    logger = logging.getLogger("app.execution")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger.addHandler(handler)
    with SessionLocal() as session:
        check("queue_idle", session.scalar(select(func.count()).select_from(Run).where(
            Run.status.in_(["pending", "running"]))) == 0)
        successful = session.scalars(select(Run).where(Run.status == "succeeded").order_by(Run.created_at.desc())).all()
        source = next(row.to_dict(include_execution=True) for row in successful
                      if row.checkpoint and row.checkpoint["phase"] == "completed" and row.checkpoint["tool_trace"])

    completed = deepcopy(source["checkpoint"])
    # 从真实任务的第一批工具调用构造中断位置；保留原始调用数据。
    pending = deepcopy(completed)
    first_call_index = next(i for i, msg in enumerate(pending["messages"]) if msg.get("tool_calls"))
    pending.update(phase="tool_pending", sequence=2, round_number=1, next_tool_index=0,
                   messages=pending["messages"][:first_call_index + 1],
                   pending_calls=deepcopy(pending["messages"][first_call_index]["tool_calls"]),
                   steps=[step for step in pending["steps"] if step["round"] == 1 and step["type"] == "action"],
                   tool_trace=[])
    validate_checkpoint_for_resume(pending)
    corrupted = deepcopy(completed)
    corrupted["tool_trace"][0]["result"] = {"ok": True, "result": "corrupted-audit-result"}

    runtime = build_agent_runtime()
    for label, snapshot, expected in [
        ("completed_reuse", completed, "succeeded"),
        ("missing_checkpoint", None, "needs_attention"),
        ("uncertain_tool_execution", pending, "needs_attention"),
        ("corrupt_checkpoint", corrupted, "needs_attention"),
    ]:
        created = create_run(goal=source["goal"], title="接管边界验收：" + label)
        old = claim_next_run("boundary-old")
        check(label + "_seed_identity", old is not None and old["id"] == created["id"])
        # 故障注入仅修改本脚本刚创建并领取的任务，模拟中断时数据库中的状态。
        with SessionLocal.begin() as session:
            session.execute(update(Run).where(
                Run.id == old["id"], Run.worker_id == old["worker_id"],
                Run.execution_version == old["execution_version"],
            ).values(checkpoint=snapshot, lease_expires_at=func.clock_timestamp() - timedelta(seconds=1)))
        events.clear()
        check(label + "_processed", await run_once("boundary-new", runtime))
        with SessionLocal() as session:
            saved = session.get(Run, old["id"]).to_dict(include_execution=True)
        with httpx.Client(base_url="http://api:8000", timeout=10) as client:
            response = client.get("/api/v1/runs/" + str(old["id"]))
        check(label + "_status", saved["status"] == expected and saved["execution_version"] == 2)
        check(label + "_api", response.status_code == 200 and response.json()["status"] == expected)
        check(label + "_no_external_execution", not any(
            item.get("stage") in {"model_call", "tool_call", "checkpoint_save"} for item in events))
        check(label + "_checkpoint_preserved", saved["checkpoint"] == snapshot)
        check(label + "_lease_cleared", saved["lease_expires_at"] is None)
        if expected == "succeeded":
            check(label + "_exact_result", saved["result"] == source["result"])
        else:
            check(label + "_no_result", saved["result"] is None and bool(saved["error"]))
        report["tasks"].append({"case": label, "database": saved, "api": response.json(), "events": deepcopy(events)})
    report["passed"] = True


if __name__ == "__main__":
    try:
        asyncio.run(main())
    finally:
        Path("/verification/boundaries.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
