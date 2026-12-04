from pydantic import ValidationError

from app.tools.registry import ToolRegistry


class ToolExecutor:
    def __init__(self, registry: ToolRegistry):
        self.registry = registry

    async def execute(self, name: str, arguments: str) -> dict:
        spec = self.registry.get(name)
        if spec is None:
            return {
                "ok": False,
                "error": {
                    "code": "UNKNOWN_TOOL",
                    "message": f"工具未注册：{name}",
                },
            }

        try:
            args = spec.input_model.model_validate_json(arguments)
        except ValidationError:
            return {
                "ok": False,
                "error": {
                    "code": "INVALID_ARGUMENTS",
                    "message": "参数不符合工具定义，请检查参数后重新调用",
                },
            }

        return await spec.handler(args)
