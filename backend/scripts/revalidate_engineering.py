"""Create clean, scoped Skill versions after the recorded semantic audit."""

import json
import os
from pathlib import Path
from uuid import uuid4
import httpx
from scripts.bootstrap_engineering import CATALOG


def main():
    out = Path("var/verification/engineering")
    report = json.loads((out / "requests.json").read_text(encoding="utf-8"))
    with httpx.Client(
        base_url="http://api:8000/api/v1/engineering",
        headers={"Authorization": "Bearer " + os.environ["EMPLOYEE_OPERATOR_TOKEN"]},
        trust_env=False,
        timeout=30,
    ) as client:

        def call(method, path, body=None, code=200):
            r = client.request(method, path, json=body)
            assert r.status_code == code, (r.status_code, r.text[:200])
            return r.json()

        skills = call("GET", "/skills")
        requests = []
        for spec in CATALOG:
            item = next(r for r in report["requests"] if r["slug"] == spec["slug"])
            skill = next(s for s in skills if s["slug"] == spec["slug"])
            if skill["versions"][0]["prompt"] == spec["prompt"]:
                requests.append(item)
                continue
            created = call(
                "POST", "/skills", {**spec, "expected_revision": skill["revision"]}, 201
            )
            body = {
                **item["body"],
                "version": created["revision"],
                "request_id": str(uuid4()),
            }
            result = call("POST", "/executions", body, 202)
            requests.append(
                {"slug": spec["slug"], "body": body, "run_id": result["run_id"]}
            )
        (out / "before-evidence-classification.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        report["requests"] = requests
        (out / "requests.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(json.dumps(requests, ensure_ascii=False))


if __name__ == "__main__":
    main()
