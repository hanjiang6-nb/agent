import httpx

from app.core.errors import ModelError
from app.core.settings import ModelSettings


class OpenAICompatibleClient:
    """当前用于千问网关；其他协议应新增适配器。"""

    def __init__(self, settings: ModelSettings):
        self.settings = settings

    async def complete(
        self, messages: list[dict], tools: list[dict] | None = None
    ) -> dict:
        settings = self.settings
        if not settings.base_url or not settings.api_key or not settings.model:
            raise ModelError("模型配置不完整")

        request_body = {
            "model": settings.model,
            "messages": messages,
            "stream": False,
            "enable_thinking": False,
            "max_tokens": 2000,
        }
        if tools:
            request_body["tools"] = tools
            request_body["tool_choice"] = "auto"

        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(60.0, connect=10.0),
                proxy=settings.proxy,
                trust_env=False,
            ) as client:
                response = await client.post(
                    f"{settings.base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {settings.api_key}"},
                    json=request_body,
                )
                response.raise_for_status()
        except httpx.TimeoutException:
            raise ModelError("模型响应超时，请稍后重试") from None
        except httpx.HTTPStatusError as exc:
            raise ModelError(
                f"模型服务返回错误：HTTP {exc.response.status_code}"
            ) from None
        except httpx.RequestError:
            raise ModelError("无法连接模型服务，请检查网络配置") from None

        try:
            data = response.json()
            choice = data["choices"][0]
            message = choice["message"]
        except (ValueError, KeyError, IndexError, TypeError):
            raise ModelError("模型服务返回的数据格式不正确") from None

        if choice.get("finish_reason") == "length":
            raise ModelError("回答达到长度上限，请缩小任务范围后重试")
        if not isinstance(message, dict):
            raise ModelError("模型消息格式不正确")
        return message
