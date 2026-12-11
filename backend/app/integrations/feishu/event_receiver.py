"""Official SDK event delivery accelerates ingestion; history polling repairs gaps.

The callback only queues identifiers. Authenticated API readback and the existing
ingestor remain the single authorization, normalization and deduplication path.
"""

import logging
import re
import signal
import threading
from queue import Empty, Full, Queue

from app.core.observability import configure_logging
from app.db.session import SessionLocal
from app.integrations.feishu.client import FeishuClient
from app.integrations.feishu.events import ingest_message
from app.integrations.feishu.settings import FeishuSettings
from app.services.private_chats import private_sources

logger = logging.getLogger("app.feishu.events")


class SDKLogFilter(logging.Filter):
    """SDK log lines can contain signed URLs and event bodies. Emit labels only."""

    def filter(self, record):
        message = record.getMessage()
        if "disconnected" in message:
            label = "feishu_websocket_disconnected"
        elif "connected to" in message:
            label = "feishu_websocket_connected"
        elif "reconnect" in message:
            label = "feishu_websocket_reconnecting"
        else:
            label = (
                "feishu_sdk_warning" if record.levelno >= 30 else "feishu_sdk_status"
            )
        record.msg, record.args = label, ()
        record.exc_info = record.exc_text = record.stack_info = None
        return True


def receive_hint(
    client, settings, chat_id, message_id, *, session_factory=SessionLocal
):
    if not re.fullmatch(r"oc_[A-Za-z0-9]+", chat_id) or not re.fullmatch(
        r"om_[A-Za-z0-9]+", message_id
    ):
        return "rejected_identifier"
    if chat_id not in settings.allowed_chat_ids and chat_id not in private_sources(
        settings, session_factory=session_factory
    ):
        return "rejected_source"
    data = client.get(f"im/v1/messages/{message_id}", {})
    items = data.get("items", [])
    if len(items) != 1 or items[0].get("message_id") != message_id:
        raise ValueError("message readback mismatch")
    return ingest_message(
        items[0], settings, requested_chat_id=chat_id, session_factory=session_factory
    )


def consume(queue, stopped, settings):
    client = FeishuClient(settings)
    try:
        while not stopped.is_set():
            try:
                chat, message = queue.get(timeout=0.5)
            except Empty:
                continue
            try:
                outcome = receive_hint(client, settings, chat, message)
                logger.info(
                    "feishu_event_ingested message_id=%s outcome=%s", message, outcome
                )
            except Exception as exc:
                # Polling retains its cursor and catches missed/failed hints.
                logger.warning(
                    "feishu_event_readback_failed type=%s", type(exc).__name__
                )
            finally:
                queue.task_done()
    finally:
        client.close()


def main():
    configure_logging()
    import lark_channel as lark
    from lark_channel.ws import Client as WebSocketClient
    from lark_channel.core.log import logger as sdk_logger

    settings = FeishuSettings.from_env()
    if not settings.app_id or not settings.app_secret:
        raise ValueError("Feishu credentials missing")
    sdk_logger.addFilter(SDKLogFilter())
    stopped = threading.Event()
    queue = Queue(maxsize=1000)

    def on_message(data):
        message = data.event.message
        try:
            queue.put_nowait((message.chat_id, message.message_id))
        except Full:
            logger.warning("feishu_event_queue_full polling_will_recover")

    handler = (
        lark.EventDispatcherHandler.builder("", "")
        .register_p2_im_message_receive_v1(on_message)
        .build()
    )
    worker = threading.Thread(
        target=consume, args=(queue, stopped, settings), daemon=True
    )

    def stop(*_):
        stopped.set()
        raise SystemExit(0)

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, stop)
    worker.start()
    try:
        logger.info("feishu_websocket_starting")
        WebSocketClient(
            settings.app_id,
            settings.app_secret,
            event_handler=handler,
            log_level=lark.LogLevel.INFO,
            proxy_url=settings.proxy or None,
            trust_env_proxy=False,
            handshake_timeout=20,
        ).start()
    finally:
        stopped.set()
        worker.join(timeout=16)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        logger.error("feishu_event_receiver_failed type=%s", type(exc).__name__)
        raise SystemExit(1) from None
