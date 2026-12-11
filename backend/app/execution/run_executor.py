"""一条已领取任务的执行主线：并行续租、运行 Agent、分类失败、提交结果。"""

import asyncio
import logging

from app.agent.runtime import AgentRuntime
from app.core.errors import (
    AgentError,
    CheckpointRecoveryError,
    CheckpointWriteError,
    LeaseLostError,
    ModelError,
)
from app.core.observability import log_context, log_event, log_stage
from app.execution.checkpoint_writer import DatabaseCheckpointWriter
from app.execution.heartbeat import heartbeat_loop
from app.repositories.run_execution import finish_run
from app.execution.retry_policy import failure_details


async def run_with_heartbeat(task: dict, worker_id: str, runtime: AgentRuntime) -> dict:
    stop_event = asyncio.Event()
    writer = DatabaseCheckpointWriter(task["id"], worker_id, task["execution_version"])
    execution = asyncio.create_task(
        runtime.run(
            task["goal"],
            checkpoint_writer=writer,
            checkpoint_data=task["checkpoint"],
        ),
        name=f"agent-{task['id']}",
    )
    heartbeat = asyncio.create_task(
        heartbeat_loop(task, worker_id, stop_event),
        name=f"heartbeat-{task['id']}",
    )
    try:
        done, _ = await asyncio.wait(
            {execution, heartbeat}, return_when=asyncio.FIRST_COMPLETED
        )
        if heartbeat in done:
            heartbeat.result()  # 传播租约异常，不能吞掉续租失败。
            raise LeaseLostError("心跳在任务结束前意外停止")

        stop_event.set()
        await heartbeat
        return execution.result()
    finally:
        stop_event.set()
        if not execution.done():
            execution.cancel()
        await asyncio.gather(execution, heartbeat, return_exceptions=True)


async def execute_run(task: dict, worker_id: str, runtime: AgentRuntime) -> None:
    with log_context(
        run_id=str(task["id"]),
        worker_id=worker_id,
        execution_version=task["execution_version"],
    ):
        recovered = task["claim_kind"] == "recovered"
        log_event("reclaimed" if recovered else "claimed", stage="task_claim")
        result = None
        error = None
        failure = None
        try:
            if recovered and task["checkpoint"] is None:
                raise CheckpointRecoveryError(
                    "接管任务缺少检查点，需要人工确认执行进度"
                )
            result = await run_with_heartbeat(task, worker_id, runtime)
            status = "succeeded"
        except (LeaseLostError, CheckpointWriteError) as exc:
            log_event(
                "abandoned", stage="execution", level=logging.WARNING, exception=exc
            )
            return  # 执行权或检查点未确认，保留现场，不覆盖任务状态。
        except CheckpointRecoveryError as exc:
            failure = failure_details(exc)
            status = "needs_attention"
            error = str(exc)
            log_event("failed", stage="execution", level=logging.ERROR, exception=exc)
        except (AgentError, ModelError) as exc:
            failure = failure_details(exc)
            status = "failed"
            error = str(exc)
            log_event("failed", stage="execution", level=logging.ERROR, exception=exc)
        except Exception as exc:
            failure = failure_details(exc)
            status = "needs_attention"
            error = "任务发生未分类异常，请按任务 ID 查询执行日志"
            log_event("failed", stage="execution", level=logging.ERROR, exception=exc)

        with log_stage("task_finish"):
            saved = await asyncio.to_thread(
                finish_run,
                run_id=task["id"],
                worker_id=worker_id,
                execution_version=task["execution_version"],
                status=status,
                result=result,
                error=error,
                failure=failure,
            )
            if not saved:
                log_event("rejected", level=logging.WARNING)
        if saved:
            log_event("finished", stage="execution", status=status)
        else:
            log_event("result_rejected", stage="execution", level=logging.WARNING)
