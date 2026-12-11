"""Deploy immutable Docker images with a DB backup and verified rollback images.

Never migrate down automatically. Additive migrations keep the previous image
usable; incompatible schema changes require an explicitly planned restore.
"""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import time
import urllib.request


def run(args, cwd, capture=False):
    result = subprocess.run(
        args, cwd=cwd, check=True, text=True, capture_output=capture
    )
    return result.stdout.strip() if capture else None


def verify_workbench(token):
    """Read the same local Feishu projection as the UI, without sending messages."""
    api = "http://127.0.0.1:18081"
    web = "http://127.0.0.1:18180"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def get(url, authenticated=False):
        headers = {"Authorization": "Bearer " + token} if authenticated else {}
        with opener.open(urllib.request.Request(url, headers=headers), timeout=5) as response:
            if response.status != 200:
                raise RuntimeError(f"Unexpected HTTP status {response.status}")
            return response.read().decode("utf-8")

    get(api + "/readyz")
    get(api + "/healthz")
    status = json.loads(get(web + "/api/v1/feishu/status", authenticated=True))
    chats = status["allowed_chat_ids"]
    if not isinstance(chats, list) or not isinstance(status["process_alive"], bool):
        raise ValueError("Invalid Feishu status response")
    messages = json.loads(get(web + "/api/v1/feishu/messages?limit=1", authenticated=True))
    items, total = messages["items"], messages["total"]
    if not isinstance(items, list) or len(items) > 1 or type(total) is not int or total < 0:
        raise ValueError("Invalid Feishu message list response")
    if (not chats and total != 0) or any(row["chat_id"] not in chats for row in items):
        raise ValueError("Feishu message visibility exceeds the configured chat scope")

    html = get(web + "/employee.html")
    assets = re.findall(r'(?:src|href)="(/assets/[^"]+)"', html)
    if not assets:
        raise ValueError("The workbench HTML contains no application assets")
    for asset in assets:
        get(web + asset)
    return {
        "allowed_chat_count": len(chats),
        "visible_message_count": total,
        "collector_alive_at_check": status["process_alive"],
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True)
    parser.add_argument("--backend-image", required=True)
    parser.add_argument("--frontend-image", required=True)
    args = parser.parse_args()
    root = Path(args.root).resolve()
    backend, frontend = root / "backend", root / "frontend"
    if not (backend / ".env").is_file() or not (frontend / "compose.yaml").is_file():
        raise SystemExit(
            "Deployment root must contain backend/.env and frontend/compose.yaml"
        )
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output = backend / "var" / "deployments" / stamp
    output.mkdir(parents=True)
    report = {
        "started_at": stamp,
        "stages": [],
        "backend_image": args.backend_image,
        "frontend_image": args.frontend_image,
    }
    old = {}
    services = ("api", "worker", "feishu", "feishu-events", "task-sync")
    for service in services:
        ids = run(
            ["docker", "compose", "ps", "-q", service], backend, True
        ).splitlines()
        if not ids:
            raise SystemExit(
                f"Expected existing service {service}; initial installation is separate"
            )
        old[service] = run(
            ["docker", "inspect", "--format", "{{.Image}}", ids[0]], backend, True
        )
    front_id = run(["docker", "compose", "ps", "-q", "frontend"], frontend, True)
    old_front = run(
        ["docker", "inspect", "--format", "{{.Image}}", front_id], frontend, True
    )
    worker_count = len(
        run(["docker", "compose", "ps", "-q", "worker"], backend, True).splitlines()
    )
    report["previous_images"] = old | {"frontend": old_front}
    overrides = output / "images.json"
    rollback = output / "rollback.json"
    front_override = output / "frontend-image.json"
    front_rollback = output / "frontend-rollback.json"
    overrides.write_text(
        json.dumps(
            {
                "services": {
                    s: {"image": args.backend_image} for s in (*services, "migrate")
                }
            }
        ),
        encoding="utf-8",
    )
    rollback.write_text(
        json.dumps({"services": {s: {"image": image} for s, image in old.items()}}),
        encoding="utf-8",
    )
    front_override.write_text(
        json.dumps({"services": {"frontend": {"image": args.frontend_image}}}),
        encoding="utf-8",
    )
    front_rollback.write_text(
        json.dumps({"services": {"frontend": {"image": old_front}}}), encoding="utf-8"
    )

    def compose(directory, override, *commands):
        return run(
            [
                "docker",
                "compose",
                "-f",
                str(directory / "compose.yaml"),
                "-f",
                str(override),
                *commands,
            ],
            directory,
        )

    def stage(name):
        report["stages"].append(
            {"name": name, "time": datetime.now(timezone.utc).isoformat()}
        )
        print(name, flush=True)

    token = None
    for line in (backend / ".env").read_text(encoding="utf-8-sig").splitlines():
        if line.startswith("EMPLOYEE_OPERATOR_TOKEN="):
            token = line.split("=", 1)[1].strip().strip('"').strip("'")
    if not token:
        raise SystemExit("Operator authentication must be configured before deployment")
    def verify_services():
        for attempt in range(20):
            try:
                return verify_workbench(token)
            except Exception:
                if attempt == 19:
                    raise
                time.sleep(2)

    changed = False
    try:
        run(["docker", "image", "inspect", args.backend_image], backend, True)
        run(["docker", "image", "inspect", args.frontend_image], backend, True)
        run(["docker", "compose", "stop", "worker"], backend)
        stage("workers_drained")
        run(
            [
                "docker",
                "compose",
                "exec",
                "-T",
                "db",
                "sh",
                "-c",
                'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc -f /tmp/agent-deploy.dump',
            ],
            backend,
        )
        run(
            [
                "docker",
                "compose",
                "cp",
                "db:/tmp/agent-deploy.dump",
                str(output / "database.dump"),
            ],
            backend,
        )
        stage("database_backed_up")
        compose(
            backend,
            overrides,
            "--profile",
            "maintenance",
            "run",
            "--rm",
            "migrate",
            "alembic",
            "upgrade",
            "head",
        )
        stage("migration_completed")
        changed = True
        compose(
            backend,
            overrides,
            "up",
            "-d",
            "--no-build",
            "--no-deps",
            "--scale",
            f"worker={worker_count}",
            *services,
        )
        compose(
            frontend, front_override, "up", "-d", "--no-build", "--no-deps", "frontend"
        )
        stage("images_deployed")
        report["feishu_workbench"] = verify_services()
        stage("readiness_authenticated_api_and_assets_verified")
        report["status"] = "succeeded"
    except Exception as exc:
        report["status"] = "failed"
        report["error_type"] = type(exc).__name__
        if changed:
            compose(
                backend,
                rollback,
                "up",
                "-d",
                "--no-build",
                "--no-deps",
                "--scale",
                f"worker={worker_count}",
                *services,
            )
            compose(
                frontend,
                front_rollback,
                "up",
                "-d",
                "--no-build",
                "--no-deps",
                "frontend",
            )
            stage("previous_images_restored_schema_retained")
            report["restored_feishu_workbench"] = verify_services()
            report["rollback_verified"] = True
            stage("rollback_readiness_authenticated_api_and_assets_verified")
        else:
            run(["docker", "compose", "start", "worker"], backend)
        raise
    finally:
        (output / "report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print("deployment_report", str(output / "report.json"))


if __name__ == "__main__":
    main()
