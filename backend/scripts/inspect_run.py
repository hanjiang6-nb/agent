"""按任务 ID 查看诊断摘要，不输出提示词、模型上下文或工具参数。"""
import argparse
import json
from uuid import UUID

from app.db.session import SessionLocal
from app.models.run import Run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id", type=UUID)
    args = parser.parse_args()
    with SessionLocal() as session:
        run = session.get(Run, args.run_id)
        if run is None:
            parser.exit(1, "任务不存在\n")
        data = {name: getattr(run, name) for name in (
            "id", "status", "worker_id", "execution_version", "created_at", "updated_at",
            "started_at", "finished_at", "heartbeat_at", "lease_expires_at",
        )}
        checkpoint = run.checkpoint or {}
        data["checkpoint"] = {name: checkpoint.get(name) for name in (
            "sequence", "phase", "round_number", "max_model_rounds", "next_tool_index",
        )}
        data["checkpoint"]["tool_results_count"] = len(checkpoint.get("tool_trace", []))
        data["has_result"] = run.result is not None
        data["has_error"] = run.error is not None
        print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
