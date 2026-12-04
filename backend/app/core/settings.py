import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class ModelSettings:
    base_url: str
    model: str
    api_key: str = field(repr=False)
    proxy: str | None = field(default=None, repr=False)

    @classmethod
    def from_env(cls) -> "ModelSettings":
        return cls(
            base_url=os.getenv("LLM_BASE_URL", "").rstrip("/"),
            model=os.getenv("LLM_MODEL", ""),
            api_key=os.getenv("LLM_API_KEY", ""),
            proxy=os.getenv("LLM_PROXY") or None,
        )
