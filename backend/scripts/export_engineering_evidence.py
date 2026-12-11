"""Export real API/database consistency evidence without credentials."""

import json
import os
from pathlib import Path
from sqlalchemy import select, func
import httpx
from app.db.session import SessionLocal
from app.models.engineering import EngineeringExecution, EngineeringReviewEvent
from app.models.run import Run


def main():
    out = Path("var/verification/engineering")
    with httpx.Client(
        base_url="http://api:8000/api/v1/engineering",
        headers={"Authorization": "Bearer " + os.environ["EMPLOYEE_OPERATOR_TOKEN"]},
        trust_env=False,
        timeout=30,
    ) as client:

        def get(path):
            r = client.get(path)
            r.raise_for_status()
            return r.json()

        runs = [get("/executions/" + r["run_id"]) for r in get("/executions")]
        with SessionLocal() as session:
            rows = session.execute(
                select(EngineeringExecution, Run)
                .join(Run, Run.id == EngineeringExecution.run_id)
                .where(Run.id.in_([r["run_id"] for r in runs]))
            ).all()
            db = [
                {
                    "run_id": str(r.id),
                    "status": r.status,
                    "checkpoint_phase": (r.checkpoint or {}).get("phase"),
                    "checkpoint_sequence": (r.checkpoint or {}).get("sequence"),
                    "skill_version": e.skill_version,
                    "verdict": e.verdict,
                    "review_revision": e.review_revision,
                    "source_hash": (r.input_data or {}).get("source_hash"),
                }
                for e, r in rows
            ]
            events = session.scalar(
                select(func.count())
                .select_from(EngineeringReviewEvent)
                .where(EngineeringReviewEvent.run_id.in_([r["run_id"] for r in runs]))
            )
        assert len(db) == len(runs)
        for d in db:
            api = next(r for r in runs if r["run_id"] == d["run_id"])
            assert all(
                api[k] == d[k]
                for k in ("status", "skill_version", "verdict", "review_revision")
            )
            assert api["snapshot"]["source_hash"] == d["source_hash"]
        data = {
            "runs": runs,
            "database": db,
            "review_event_count": events,
            "metrics": get("/metrics"),
            "skills": get("/skills"),
            "api_database_consistent": True,
        }
        (out / "final-evidence.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(
            json.dumps(
                {
                    "executions": len(runs),
                    "review_events": events,
                    "api_database_consistent": True,
                    "metrics": data["metrics"],
                },
                ensure_ascii=False,
            )
        )


if __name__ == "__main__":
    main()
