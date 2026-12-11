"""独立后台进程：与网页、聊天消息采集及 Agent Worker 无生命周期依赖。"""
import logging
import signal
import threading

from sqlalchemy.exc import SQLAlchemyError

from app.integrations.feishu.bitable import BoardSettings, ProjectBoard
from app.integrations.feishu.client import FeishuClient
from app.integrations.feishu.settings import FeishuSettings
from app.repositories.task_sync import read_snapshot, scope_for, sync_once

logger = logging.getLogger(__name__)


def healthcheck():
    settings, config = FeishuSettings.from_env(), BoardSettings.from_env()
    status = read_snapshot(scope_for(settings.app_id, config), limit=0)["task_sync"]["status"]
    raise SystemExit(0 if status == "current" else 1)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings, config = FeishuSettings.from_env(), BoardSettings.from_env()
    if not settings.app_id or not settings.app_secret:
        raise ValueError("飞书应用凭证未配置")
    scope = scope_for(settings.app_id, config)
    stopped = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stopped.set())
    client = FeishuClient(settings)
    try:
        while not stopped.is_set():
            try:
                result = sync_once(ProjectBoard(client, config), scope)
                logger.info("task_sync %s", result)
                delay = 30 if result["state"] == "failed" else 15
            except SQLAlchemyError as exc:
                # 不输出数据库连接串/密码；旧快照保留，成功时间不再前进。
                logger.error("task_sync database_error=%s", type(exc).__name__)
                delay = 30
            stopped.wait(delay)
    finally:
        client.close()


if __name__ == "__main__":
    main()
