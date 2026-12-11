import time

import httpx


class FeishuAPIError(RuntimeError):
    def __init__(self, code):
        self.code = str(code)
        super().__init__("Feishu API request failed")


class FeishuClient:
    def __init__(self, settings):
        self.settings = settings
        self.http = httpx.Client(
            base_url="https://open.feishu.cn/open-apis/",
            timeout=15,
            proxy=settings.proxy or None,
            trust_env=False,
        )
        self._token = None
        self._expires_at = 0

    def close(self):
        self.http.close()

    def _read(self, response):
        try:
            data = response.json()
        except ValueError:
            raise FeishuAPIError("http_" + str(response.status_code)) from None
        if not isinstance(data, dict):
            raise FeishuAPIError("invalid_response")
        if data.get("code") != 0:
            raise FeishuAPIError(data.get("code", "invalid_response"))
        if not response.is_success:
            raise FeishuAPIError("http_" + str(response.status_code))
        return data

    def _get_token(self):
        if self._token and time.monotonic() < self._expires_at:
            return self._token
        data = self._read(
            self.http.post(
                "auth/v3/tenant_access_token/internal",
                json={
                    "app_id": self.settings.app_id,
                    "app_secret": self.settings.app_secret,
                },
            )
        )
        self._token = data["tenant_access_token"]
        self._expires_at = time.monotonic() + max(0, int(data["expire"]) - 60)
        return self._token

    def get(self, path, params):
        try:
            return self._read(
                self.http.get(
                    path,
                    params=params,
                    headers={"Authorization": "Bearer " + self._get_token()},
                )
            )["data"]
        except FeishuAPIError:
            self._token = None
            raise

    def bot_info(self):
        """机器人信息接口使用顶层 bot 字段，不能套用通用 data 响应。"""
        payload = self._read(
            self.http.get(
                "bot/v3/info", headers={"Authorization": "Bearer " + self._get_token()}
            )
        )
        bot = payload.get("bot")
        if (
            not isinstance(bot, dict)
            or not bot.get("open_id")
            or not bot.get("app_name")
        ):
            raise FeishuAPIError("invalid_bot_info")
        return {
            "id": bot["open_id"],
            "name": bot["app_name"],
            "kind": "bot",
            "source": "current_app",
        }

    def request(self, method, path, *, json=None, params=None, before_send=None):
        """一次请求，不自动重试写操作；调用方负责核验不确定结果。"""
        request = self.http.build_request(
            method,
            path,
            json=json,
            params=params,
            headers={"Authorization": "Bearer " + self._get_token()},
        )
        # 取凭证和构造请求均可能失败；只有实际发起业务请求前才提交发送资格。
        if before_send:
            before_send()
        return self._read(self.http.send(request))["data"]

    def messages(self, chat_id, start_time, end_time):
        page_token = None
        seen_tokens = set()
        while True:
            params = {
                "container_id_type": "chat",
                "container_id": chat_id,
                "start_time": str(start_time),
                "end_time": str(end_time),
                "sort_type": "ByCreateTimeAsc",
                "page_size": 50,
            }
            if page_token:
                params["page_token"] = page_token
            data = self.get("im/v1/messages", params)
            for item in data.get("items", []):
                yield item
            if not data.get("has_more"):
                return
            page_token = data.get("page_token")
            if not page_token or page_token in seen_tokens:
                raise FeishuAPIError("invalid_pagination")
            seen_tokens.add(page_token)

    def chats(self):
        return self.get("im/v1/chats", {"page_size": 100})
