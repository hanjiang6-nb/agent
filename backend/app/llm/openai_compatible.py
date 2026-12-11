import httpx

from app.core.errors import ModelError
from app.core.settings import ModelSettings


class OpenAICompatibleClient:
    """当前用于千问网关；其他协议应新增适配器。"""

    def __init__(
        self,
        settings: ModelSettings,
        *,
        max_tokens: int = 2000,
        response_timeout: float = 60.0,
        stream: bool = False,
    ):
        self.settings = settings
        self.max_tokens = max_tokens
        self.response_timeout = response_timeout
        self.stream = stream

    async def complete(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        *,
        tool_choice="auto",
    ) -> dict:
        settings = self.settings
        if not settings.base_url or not settings.api_key or not settings.model:
            raise ModelError("模型配置不完整", error_code="MODEL_CONFIGURATION_ERROR")

        request_body = {
            "model": settings.model,
            "messages": messages,
            "stream": self.stream,
            "enable_thinking": False,
            "max_tokens": self.max_tokens,
        }
        if tools:
            request_body["tools"] = tools
            request_body["tool_choice"] = tool_choice

        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(self.response_timeout, connect=10.0),
                proxy=settings.proxy,
                trust_env=False,
            ) as client:
                if self.stream:
                    from app.llm.chat_stream import ChatStream

                    assembled = ChatStream()
                    async with client.stream(
                        "POST",
                        f"{settings.base_url}/chat/completions",
                        headers={"Authorization": f"Bearer {settings.api_key}"},
                        json=request_body,
                    ) as response:
                        response.raise_for_status()
                        try:
                            async for line in response.aiter_lines():
                                assembled.accept(line)
                        except (ValueError, KeyError, TypeError):
                            raise ModelError(
                                "模型流响应格式不正确",
                                error_code="MODEL_RESPONSE_INVALID",
                            ) from None
                    return assembled.message()
                response = await client.post(
                    f"{settings.base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {settings.api_key}"},
                    json=request_body,
                )
                response.raise_for_status()
        except httpx.TimeoutException as exc:
            raise ModelError(
                "模型响应超时，请稍后重试",
                error_code="MODEL_TIMEOUT",
                timeout_kind=type(exc).__name__,
            ) from exc
        except httpx.HTTPStatusError as exc:
            raise ModelError(
                f"模型服务返回错误：HTTP {exc.response.status_code}",
                error_code="MODEL_HTTP_ERROR",
                http_status=exc.response.status_code,
            ) from exc
        except httpx.RequestError as exc:
            raise ModelError(
                "无法连接模型服务，请检查网络配置", error_code="MODEL_CONNECTION_ERROR"
            ) from exc

        try:
            data = response.json()
            choice = data["choices"][0]
            message = choice["message"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ModelError(
                "模型服务返回的数据格式不正确", error_code="MODEL_RESPONSE_INVALID"
            ) from exc

        if choice.get("finish_reason") == "length":
            raise ModelError(
                "回答达到长度上限，请缩小任务范围后重试",
                error_code="MODEL_OUTPUT_LIMIT",
            )
        if not isinstance(message, dict):
            raise ModelError("模型消息格式不正确", error_code="MODEL_RESPONSE_INVALID")
        return message
