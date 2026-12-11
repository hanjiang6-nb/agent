"""一次 Agent 调用的内存状态；不包含数据库访问或 Worker 调度。"""
from copy import deepcopy
from dataclasses import dataclass, field

from app.agent.checkpoint import AgentCheckpoint, CheckpointPhase, CheckpointWriter


@dataclass
class AgentState:
    messages: list[dict]
    max_model_rounds: int
    steps: list[dict] = field(default_factory=list)
    tool_trace: list[dict] = field(default_factory=list)
    checkpoint_sequence: int = 0

    @classmethod
    def from_checkpoint(
        cls,
        checkpoint: AgentCheckpoint,
    ) -> "AgentState":
        """根据检查点创建独立的执行状态。"""
        return cls(
            messages=deepcopy(checkpoint.messages),
            max_model_rounds=checkpoint.max_model_rounds,
            steps=deepcopy(checkpoint.steps),
            tool_trace=deepcopy(checkpoint.tool_trace),
            checkpoint_sequence=checkpoint.sequence,
        )

    def record_step(self, round_number: int, step_type: str, **data) -> None:
        self.steps.append({"sequence": len(self.steps) + 1,
                           "round": round_number, "type": step_type, **data})

    async def persist(
        self, writer: CheckpointWriter | None, phase: CheckpointPhase, round_number: int,
        *, pending_calls: list[dict] | None = None, next_tool_index: int = 0,
    ) -> None:
        if writer is None:
            return
        snapshot = AgentCheckpoint(
            sequence=self.checkpoint_sequence + 1, phase=phase,
            round_number=round_number, max_model_rounds=self.max_model_rounds,
            next_tool_index=next_tool_index, messages=deepcopy(self.messages),
            steps=deepcopy(self.steps), tool_trace=deepcopy(self.tool_trace),
            pending_calls=deepcopy(pending_calls or []),
        )
        await writer(snapshot)
        self.checkpoint_sequence = snapshot.sequence
