from functools import lru_cache

from app.agent.factory import build_agent_runtime
from app.agent.runtime import AgentRuntime


@lru_cache(maxsize=1)
def get_agent_runtime() -> AgentRuntime:
    return build_agent_runtime()