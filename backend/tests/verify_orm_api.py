"""从 stdin 读取升级前任务快照，核验真实 API 和数据库。"""
import json
import sys
from datetime import datetime
from uuid import UUID, uuid4

import httpx
from sqlalchemy import func, inspect, select

from app.db.connection import engine
from app.db.session import SessionLocal
from app.models.run import Run


def main():
    before = json.load(sys.stdin)
    checks = []
    with httpx.Client(base_url="http://127.0.0.1:8000", timeout=15, trust_env=False) as client:
        with SessionLocal() as session:
            for saved in before:
                run = session.get(Run, UUID(saved["id"]))
                response = client.get("/api/v1/runs/" + saved["id"])
                current = response.json()
                unchanged = run is not None and response.status_code == 200
                for name, value in saved.items():
                    unchanged = unchanged and str(getattr(run, name, None)) == str(value)
                    if name in ("created_at", "updated_at"):
                        unchanged = unchanged and datetime.fromisoformat(current[name]) == datetime.fromisoformat(value)
                    else:
                        unchanged = unchanged and current.get(name) == value
                checks.append({"case": "existing_task_preserved", "id": saved["id"], "passed": unchanged})

        response = client.post("/api/v1/runs", json={
            "title": "ORM 迁移验收任务",
            "goal": "搜索知识库中的 Docker，返回文件名与行号。",
        })
        created = response.json()
        checks.append({"case": "create", "status": response.status_code, "passed": response.status_code == 201 and created.get("status") == "pending" and created.get("result") is None})
        response = client.get("/api/v1/runs/" + created["id"])
        checks.append({"case": "get", "status": response.status_code, "passed": response.status_code == 200 and response.json() == created})
        for case, method, path, payload, expected in [
            ("missing", "GET", "/api/v1/runs/" + str(uuid4()), None, 404),
            ("invalid_id", "GET", "/api/v1/runs/invalid", None, 422),
            ("blank_goal", "POST", "/api/v1/runs", {"goal": " "}, 422),
            ("forbidden_status", "POST", "/api/v1/runs", {"goal": "test", "status": "succeeded"}, 422),
            ("validate", "POST", "/api/v1/runs/validate", {"goal": "目标校验"}, 200),
            ("health", "GET", "/healthz", None, 200),
            ("ready", "GET", "/readyz", None, 200),
        ]:
            response = client.request(method, path, **({"json": payload} if payload is not None else {}))
            checks.append({"case": case, "status": response.status_code, "passed": response.status_code == expected})

    with SessionLocal() as session:
        run = session.get(Run, UUID(created["id"]))
        database_row = run.to_dict(include_execution=True)
        checks.append({"case": "database_matches_api", "passed": str(run.id) == created["id"] and run.goal == created["goal"] and run.status == "pending" and run.execution_version == 0 and run.worker_id is None})
        identity = session.execute(select(
            func.current_user().label("user"),
            func.has_schema_privilege(func.current_user(), "app", "CREATE").label("can_create_tables"),
        )).mappings().one()
        checks.append({"case": "restricted_api_role", "passed": identity["user"] == "agent_app" and not identity["can_create_tables"]})

    inspector = inspect(engine)
    actual_columns = {c["name"] for c in inspector.get_columns("runs", schema="app")}
    execution_columns = {"worker_id", "execution_version", "started_at", "finished_at"}
    checks.append({
        "case": "execution_columns",
        "passed": execution_columns.issubset(actual_columns),
    })
    report = {
        "before_count": len(before), "created_task": created,
        "database_row": database_row, "database_identity": dict(identity),
        "checks": checks, "passed": all(c["passed"] for c in checks),
    }
    print(json.dumps(report, ensure_ascii=False, default=str))
    return report["passed"]


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
