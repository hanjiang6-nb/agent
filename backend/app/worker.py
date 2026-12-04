import asyncio
import logging
import signal
from uuid import uuid4

from sqlalchemy.exc import SQLAlchemyError

from app.agent.factory import build_agent_runtime
from app.agent.runtime import AgentRuntime
from app.core.errors import AgentError, ModelError
from app.repositories.run_execution import claim_next_run, finish_run

from app.worker_heartbeat import LeaseLostError, run_with_heartbeat

logger = logging.getLogger(__name__)


async def run_once(
    worker_id: str,
    runtime: AgentRuntime,
) -> bool:
    # 数据库操作在线程中执行，会话也在线程内部创建和关闭。
    task = await asyncio.to_thread(
        claim_next_run,
        worker_id,
    )

    if task is None:
        return False

    run_id = task["id"]
    execution_version = task["execution_version"]

    logger.info(
        "领取任务 id=%s worker=%s version=%s",
        run_id,
        worker_id,
        execution_version,
    )

    result = None
    error = None

    try:
        # 领取事务已经提交，此处不会持有领取任务时的行锁。
        result = await run_with_heartbeat(
            task=task,
            worker_id=worker_id,
            runtime=runtime,
        )
        status = "succeeded"

    except LeaseLostError:
        logger.warning(
            "停止本次执行，不提交结果 id=%s worker=%s version=%s",
            run_id,
            worker_id,
            execution_version,
        )
        return True

    except (AgentError, ModelError) as exc:
        status = "failed"
        error = str(exc)

    except Exception as exc:
        # 未分类异常不能直接认为可以安全重试。
        status = "needs_attention"
        error = "任务发生未分类异常，需要检查后处理"

        logger.error(
            "任务异常 id=%s exception_type=%s",
            run_id,
            type(exc).__name__,
        )

    # 保存失败时让数据库异常向外传播。
    # 不重新执行模型或工具，以免重复产生副作用。
    saved = await asyncio.to_thread(
        finish_run,
        run_id=run_id,
        worker_id=worker_id,
        execution_version=execution_version,
        status=status,
        result=result,
        error=error,
    )

    if saved:
        logger.info(
            "任务结果已保存 id=%s status=%s",
            run_id,
            status,
        )
    else:
        logger.warning(
            "结果提交被拒绝，任务状态或执行身份已变化 id=%s",
            run_id,
        )

    return True


async def main() -> None:
    worker_id = f"worker-{uuid4().hex}"
    runtime = build_agent_runtime()
    stop_event = asyncio.Event()

    # Worker 在 Linux Docker 容器内运行。
    # 收到停止信号后，等待当前任务结束，不再领取下一条。
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop_event.set)

    logger.info("Worker 启动 id=%s", worker_id)

    while not stop_event.is_set():
        delay = 1

        try:
            processed = await run_once(worker_id, runtime)

        except SQLAlchemyError as exc:
            processed = False
            delay = 3

            logger.error(
                "数据库操作失败 exception_type=%s",
                type(exc).__name__,
            )

        if not processed:
            # 空闲时等待，避免不停查询数据库。
            # 停止信号到达时，可以提前结束等待。
            try:
                await asyncio.wait_for(
                    stop_event.wait(),
                    timeout=delay,
                )
            except TimeoutError:
                pass

    logger.info("Worker 已停止 id=%s", worker_id)


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )

    asyncio.run(main())