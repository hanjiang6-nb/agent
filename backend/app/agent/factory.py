from app.agent.prompts import SYSTEM_PROMPT
from app.agent.runtime import AgentRuntime
from app.core.settings import ModelSettings
from app.llm.openai_compatible import OpenAICompatibleClient
from app.tools.builtin.analyze_text import ANALYZE_TEXT
from app.tools.builtin.calculator import CALCULATOR
from app.tools.builtin.search_documents import SEARCH_DOCUMENTS
from app.tools.executor import ToolExecutor
from app.tools.registry import ToolRegistry


def build_agent_runtime() -> AgentRuntime:
    registry = ToolRegistry([
        CALCULATOR,
        ANALYZE_TEXT,
        SEARCH_DOCUMENTS,
    ])

    return AgentRuntime(
        model=OpenAICompatibleClient(ModelSettings.from_env()),
        executor=ToolExecutor(registry),
        system_prompt=SYSTEM_PROMPT,
    )