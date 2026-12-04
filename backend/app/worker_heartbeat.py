import asyncio
import logging

from sqlalchemy.exc import SQLAlchemyError

from app.agent.runtime import AgentRuntime
from app.repositories.run_lease import (
    HEARTBEAT_INTERVAL_SECONDS,
    HEARTBEAT_TIMEOUT_SECONDS,
    renew_lease,
)


logger = logging.getLogger(__name__)


class LeaseLostError(Exception):
    """租约失效，或无法确认自己仍有执行权。"""


async def heartbeat_loop(
    task: dict,
    worker_id: str,
    stop_event: asyncio.Event,
) -> bool:
    while not stop_event.is_set():
        # 等待下一次心跳，也允许任务完成后立即停止等待。
        try:
            await asyncio.wait_for(
                stop_event.wait(),
                timeout=HEARTBEAT_INTERVAL_SECONDS,
            )
            return True
        except TimeoutError:
            pass

        try:
            renewed = await asyncio.wait_for(
                asyncio.to_thread(
                    renew_lease,
                    run_id=task["id"],
                    worker_id=worker_id,
                    execution_version=task["execution_version"],
                ),
                timeout=HEARTBEAT_TIMEOUT_SECONDS,
            )

        except (SQLAlchemyError, TimeoutError) as exc:
            logger.warning(
                "心跳无法确认 id=%s exception_type=%s",
                task["id"],
                type(exc).__name__,
            )
            return False

        if not renewed:
            logger.warning(
                "续租被拒绝 id=%s worker=%s version=%s",
                task["id"],
                worker_id,
                task["execution_version"],
            )
            return False

        logger.info(
            "任务续租成功 id=%s worker=%s version=%s",
            task["id"],
            worker_id,
            task["execution_version"],
        )

    return True


async def run_with_heartbeat(
    task: dict,
    worker_id: str,
    runtime: AgentRuntime,
) -> dict:
    stop_event = asyncio.Event()

    execution = asyncio.create_task(
        runtime.run(task["goal"]),
        name=f"agent-{task['id']}",
    )

    heartbeat = asyncio.create_task(
        heartbeat_loop(task, worker_id, stop_event),
        name=f"heartbeat-{task['id']}",
    )

    try:
        done, _ = await asyncio.wait(
            {execution, heartbeat},
            return_when=asyncio.FIRST_COMPLETED,
        )

        # 心跳先退出，说明执行期间发生了续租失败。
        if heartbeat in done:
            heartbeat.result()
            raise LeaseLostError("任务执行期间无法维持租约")

        # Agent 已结束，让心跳协程退出。
        # 如果恰好有一次续租正在进行，需要获取它的最终结果。
        stop_event.set()
        healthy = await heartbeat

        if not healthy:
            raise LeaseLostError("任务结束时无法确认租约")

        # 正常时返回结果；Agent 抛出的异常也从这里向上传递。
        return execution.result()

    finally:
        stop_event.set()

        if not execution.done():
            execution.cancel()

        # 等待协程清理，回收异常，避免后台任务遗留。
        await asyncio.gather(
            execution,
            heartbeat,
            return_exceptions=True,
        )