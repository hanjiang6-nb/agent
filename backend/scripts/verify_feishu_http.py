"""Check the running Docker deployment through its real frontend HTTP proxy.

Uses only the Python standard library. Never prints credentials or message text.
This is an API check, not a replacement for inspecting the rendered Vue page.
"""
import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener


ROOT = Path(__file__).resolve().parents[1]


def main():
    values = {}
    for line in (ROOT / ".env").read_text(encoding="utf-8-sig").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip().strip("\"'")
    token = values["EMPLOYEE_OPERATOR_TOKEN"]
    if not token:
        raise RuntimeError("Local operator credential required")
    opener = build_opener(ProxyHandler({}))
    checks, results = [], {}
    cases = [
        ("status", None, 401),
        ("status", "invalid-verification-credential", 401),
        ("status", token, 200),
        ("messages", token, 200),
        ("messages?chat_id=outside-allowlist", token, 403),
        ("messages?limit=101", token, 422),
    ]
    for endpoint, credential, expected in cases:
        request = Request("http://127.0.0.1:18180/api/v1/feishu/" + endpoint,
                          headers={"Authorization": "Bearer " + credential} if credential else {})
        try:
            response = opener.open(request, timeout=15)
        except HTTPError as exc:
            response = exc
        with response:
            code = response.code
            data = json.load(response)
            assert code == expected, (endpoint, code, expected)
            if code == 200:
                assert response.headers.get("Cache-Control") == "no-store"
                results[endpoint] = data
        checks.append({"endpoint": endpoint, "credential": "valid" if credential == token else "invalid" if credential else "absent",
                       "http_status": code})
    status, messages = results["status"], results["messages"]
    assert status["process_alive"], "Collector heartbeat is stale"
    assert status["sync_state"] in ("polling", "syncing"), status["sync_state"]
    assert status["cursors"], "No completed sync window"
    text_messages = [m for m in messages["items"] if m["message_type"] == "text" and not m["deleted"]]
    assert text_messages, "A real text message must be present in the first page"
    assert all(m["chat_id"] in status["allowed_chat_ids"] for m in messages["items"])
    report = {"checked_at": datetime.now(timezone.utc).isoformat(), "status": "passed", "checks": checks,
              "message_total": messages["total"], "text_count_in_first_page": len(text_messages),
              "text_message_ids": [m["message_id"] for m in text_messages],
              "sync_state": status["sync_state"], "cursors": status["cursors"],
              "browser_check": "separate visual inspection required"}
    destination = ROOT / "var/verification/feishu-day1/http.json"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
