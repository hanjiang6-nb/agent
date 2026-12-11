"""Use the running local HTTP API and Worker to ask two questions about a real reminder."""

import argparse
import json
import os
import time
from pathlib import Path
from uuid import uuid4

import httpx


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--task-code", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--first", required=True)
    parser.add_argument("--follow-up", required=True)
    args = parser.parse_args()
    base = "/api/v1/feishu/project"
    record = {"task_code": args.task_code, "turns": []}
    args.output.parent.mkdir(parents=True, exist_ok=True)

    def save():
        args.output.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")

    with httpx.Client(base_url=args.base_url, trust_env=False, timeout=30,
                      headers={"Authorization": "Bearer " + os.environ["EMPLOYEE_OPERATOR_TOKEN"]}) as client:
        def call(method, path, **kwargs):
            r = client.request(method, base + path, **kwargs)
            r.raise_for_status()
            return r.json()

        item = next(i for i in call("GET", "/attention")["items"] if i["task_code"] == args.task_code)
        context = {"chat_id": item["project_chat_id"], "alert_id": item["attention_id"],
                   "evidence_version": item["evidence_version"]}
        session = call("POST", "/questions", json=context)
        identifier = session["id"]
        record.update(title=item["title"], session_id=identifier, alert_id=item["attention_id"],
                      origin_version=item["evidence_version"], offered_evidence=len(item["evidence"]))
        save()
        assert call("POST", "/questions", json=context)["id"] == identifier
        revision = session["revision"]
        for question in (args.first, args.follow_up):
            payload = {"request_id": str(uuid4()), "expected_revision": revision, "question": question}
            path = f"/questions/{identifier}"
            turn = call("POST", path + "/turns", json=payload)
            record["turns"].append({"sequence": turn["sequence"], "run_id": turn["run_id"], "question": question})
            current = record["turns"][-1]
            save()
            assert call("POST", path + "/turns", json=payload)["run_id"] == turn["run_id"]
            started = time.monotonic()
            while time.monotonic() - started < 480:
                result = call("GET", path)
                latest = next(t for t in result["turns"] if t["request_id"] == payload["request_id"])
                if latest["status"] == "succeeded":
                    break
                if latest["status"] in {"failed", "cancelled"} and not (latest.get("retry") or {}).get("next_attempt_at"):
                    current.update(status=latest["status"], error=latest.get("error"), retry=latest.get("retry"))
                    save()
                    raise RuntimeError(f"Worker ended the question with state {latest['status']}")
                time.sleep(2)
            else:
                raise TimeoutError("Worker did not finish within the verification window")
            answer = latest["answer"]
            assert answer and answer["answer"] and answer["citations"]
            assert result["alert_context"]["alert_id"] == context["alert_id"]
            revision = result["revision"]
            current.update(status=latest["status"], run_id=latest["run_id"], seconds=round(time.monotonic()-started, 1),
                           answer=answer["answer"], citations=answer["citations"], follow_up=answer.get("follow_up"))
            save()
        print(f"Verified two attributed HTTP answers about {item['title']}")


if __name__ == "__main__":
    main()
