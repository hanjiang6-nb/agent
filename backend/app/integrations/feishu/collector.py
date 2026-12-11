"""15-second history sync with committed per-chat cursor and overlap replay."""

import logging
import signal
import threading
import time

from app.core.observability import configure_logging
from app.integrations.feishu.client import FeishuClient, FeishuAPIError
from app.integrations.feishu.events import ingest_message
from app.integrations.feishu.settings import FeishuSettings
from app.repositories.feishu import get_cursor, advance_cursor, update_connection
from app.services.private_chats import refresh_private_access, private_sources

logger = logging.getLogger("app.feishu")


def sync_chat(client, settings, chat_id):
    end_time = int(time.time()) - 2
    cursor = get_cursor(settings.app_id, chat_id)
    start_time = max(0, cursor - 120) if cursor is not None else max(0, end_time - 3600)
    counts = {}
    last_heartbeat = time.monotonic()
    for item in client.messages(chat_id, start_time, end_time):
        outcome = ingest_message(item, settings, requested_chat_id=chat_id)
        counts[outcome] = counts.get(outcome, 0) + 1
        if outcome.startswith("rejected"):
            raise ValueError("source mismatch; cursor not advanced")
        if time.monotonic() - last_heartbeat >= 10:
            update_connection(settings.app_id, heartbeat=True)
            last_heartbeat = time.monotonic()
    # Fixed window across all pages; no advance if any page or commit failed.
    advance_cursor(settings.app_id, chat_id, end_time)
    return counts


def main():
    configure_logging()
    settings = FeishuSettings.from_env()
    if not settings.app_id or not settings.app_secret:
        raise ValueError("Feishu credentials missing")
    stopped = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stopped.set())
    client = FeishuClient(settings)
    try:
        while not stopped.is_set():
            update_connection(
                settings.app_id,
                state=(
                    "syncing" if settings.allowed_chat_ids else "waiting_for_allowlist"
                ),
                heartbeat=True,
            )
            failures = []
            try:
                refresh_private_access(client, settings)
                chats = settings.allowed_chat_ids | set(private_sources(settings))
            except Exception as exc:
                logger.error(
                    "private_access_refresh_failed type=%s", type(exc).__name__
                )
                chats = settings.allowed_chat_ids
            for chat_id in sorted(chats):
                if stopped.is_set():
                    break
                try:
                    counts = sync_chat(client, settings, chat_id)
                    logger.info(
                        "feishu_sync_completed saved=%d duplicates=%d",
                        counts.get("saved", 0),
                        counts.get("duplicate_observation", 0)
                        + counts.get("duplicate_message", 0),
                    )
                except Exception as exc:
                    code = (
                        exc.code
                        if isinstance(exc, FeishuAPIError)
                        else type(exc).__name__
                    )
                    failures.append(code)
                    logger.error("feishu_sync_failed code=%s", code)
                update_connection(settings.app_id, heartbeat=True)
            if settings.allowed_chat_ids:
                state = (
                    "permission_denied"
                    if "99991672" in failures
                    else "sync_failed" if failures else "polling"
                )
                update_connection(settings.app_id, state=state, heartbeat=True)
            stopped.wait(15 if not failures else 30)
    finally:
        client.close()
        update_connection(settings.app_id, state="stopped")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        logger.error("feishu_collector_failed type=%s", type(exc).__name__)
        raise SystemExit(1) from None
