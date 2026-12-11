import asyncio

from sqlalchemy.exc import SQLAlchemyError

from app.core.errors import LeaseLostError
from app.core.observability import log_stage
from app.repositories.run_lease import (
    HEARTBEAT_INTERVAL_SECONDS, HEARTBEAT_TIMEOUT_SECONDS, renew_lease,
)


async def heartbeat_loop(task: dict, worker_id: str, stop_event: asyncio.Event) -> None:
    """只负责周期续租；停止通知正常返回，失去执行权则抛出异常。"""
    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=HEARTBEAT_INTERVAL_SECONDS)
            return
        except TimeoutError:
            pass

        with log_stage("lease_renew"):
            try:
                renewed = await asyncio.wait_for(
                    asyncio.to_thread(
                        renew_lease, run_id=task["id"], worker_id=worker_id,
                        execution_version=task["execution_version"],
                    ), timeout=HEARTBEAT_TIMEOUT_SECONDS,
                )
            except (SQLAlchemyError, TimeoutError) as exc:
                raise LeaseLostError("无法确认任务租约") from exc
            if not renewed:
                raise LeaseLostError("任务租约已失效或执行身份已变化")
