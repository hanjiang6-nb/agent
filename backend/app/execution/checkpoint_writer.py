import asyncio
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from app.agent.checkpoint import AgentCheckpoint
from app.core.errors import CheckpointWriteError
from app.core.observability import log_stage
from app.repositories.run_checkpoint import save_checkpoint


@dataclass(frozen=True)
class DatabaseCheckpointWriter:
    """将当前任务的执行身份绑定到检查点保存动作。"""

    run_id: UUID
    worker_id: str
    execution_version: int

    async def __call__(self, checkpoint: AgentCheckpoint) -> None:
        with log_stage("checkpoint_save", checkpoint_sequence=checkpoint.sequence,
                       checkpoint_phase=checkpoint.phase, round_number=checkpoint.round_number):
            try:
                saved = await asyncio.to_thread(
                    save_checkpoint, run_id=self.run_id, worker_id=self.worker_id,
                    execution_version=self.execution_version, checkpoint=checkpoint,
                )
            except SQLAlchemyError as exc:
                raise CheckpointWriteError(
                    "检查点保存结果无法确认", error_code="CHECKPOINT_DATABASE_ERROR"
                ) from exc
            except (ValueError, TypeError) as exc:
                raise CheckpointWriteError(
                    "检查点无法序列化", error_code="CHECKPOINT_SERIALIZATION_ERROR"
                ) from exc
            if not saved:
                raise CheckpointWriteError(
                    "检查点提交被拒绝：执行权或序号已变化", error_code="CHECKPOINT_REJECTED"
                )
