"""Worker 入口：创建执行引擎、领取任务、控制轮询与正常停止。"""

import asyncio
import logging
import signal
from uuid import uuid4

from sqlalchemy.exc import SQLAlchemyError

from app.agent.factory import build_agent_runtime
from app.agent.runtime import AgentRuntime
from app.core.observability import configure_logging, log_context, log_event
from app.execution.run_executor import execute_run
from app.repositories.run_execution import claim_next_run
from app.repositories.project_analyses import dispatch_changes
from app.agent.project_analysis import ProjectAnalysisRuntime
from app.agent.employee_graph import EmployeeGraphRuntime
from app.repositories.conversations import coordinate_associations
from app.services.review_writeback import process_next_writeback
from app.services.task_bridge import plan_bridge, process_bridge_operation
from app.agent.project_question import ProjectQuestionRuntime
from app.services.project_questions import coordinate_questions
from app.services.project_attention import plan_attention
from app.services.run_retries import process_pending_retries
from app.services.private_chats import coordinate_private_questions
from app.agent.engineering import EngineeringSkillRuntime


async def run_once(worker_id: str, runtime: AgentRuntime) -> bool:
    with log_context(worker_id=worker_id):
        try:
            task = await asyncio.to_thread(claim_next_run, worker_id)
        except SQLAlchemyError as exc:
            log_event("failed", stage="task_claim", level=logging.ERROR, exception=exc)
            raise
        if task is None:
            return False
        runtimes = {
            "project_analysis": ProjectAnalysisRuntime,
            "conversation_link": EmployeeGraphRuntime,
            "project_question": ProjectQuestionRuntime,
            "engineering_skill": EngineeringSkillRuntime,
        }
        selected_runtime = (
            runtimes[task["kind"]](task["input_data"])
            if task["kind"] in runtimes
            else runtime
        )
        await execute_run(task, worker_id, selected_runtime)
        return True


async def main() -> None:
    worker_id = f"worker-{uuid4().hex}"
    runtime = build_agent_runtime()
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop_event.set)

    with log_context(worker_id=worker_id):
        log_event("started", stage="worker")
        # 每项工作独立轮询。外部写表等待或群理解失败时，私聊、提醒和已有投递继续运行。
        jobs = (
            process_pending_retries, coordinate_associations, coordinate_private_questions,
            coordinate_questions, dispatch_changes, plan_attention, process_next_writeback,
            plan_bridge, process_bridge_operation,
        )
        background = [
            asyncio.create_task(poll_job(stop_event, job), name=job.__name__)
            for job in jobs
        ]
        try:
            while not stop_event.is_set():
                delay = 1
                try:
                    processed = await run_once(worker_id, runtime)
                except SQLAlchemyError:
                    processed = False
                    delay = 3
                if not processed:
                    try:
                        await asyncio.wait_for(stop_event.wait(), timeout=delay)
                    except TimeoutError:
                        pass
        finally:
            stop_event.set()
            await asyncio.gather(*background)
        log_event("stopped", stage="worker")


async def poll_job(stop_event, job):
    while not stop_event.is_set():
        try:
            await asyncio.to_thread(job)
        except Exception as exc:
            log_event("failed", stage=job.__name__, level=logging.ERROR, exception=exc)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=5)
        except TimeoutError:
            pass


if __name__ == "__main__":
    configure_logging()
    asyncio.run(main())
