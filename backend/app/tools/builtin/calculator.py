from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.tools.base import ToolSpec


class CalculateInput(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    operation: Literal["add", "subtract", "multiply", "divide"]
    a: float = Field(ge=-1e12, le=1e12)
    b: float = Field(ge=-1e12, le=1e12)


async def calculate(args: CalculateInput) -> dict:
    if args.operation == "add":
        result = args.a + args.b
    elif args.operation == "subtract":
        result = args.a - args.b
    elif args.operation == "multiply":
        result = args.a * args.b
    else:
        if args.b == 0:
            return {
                "ok": False,
                "error": {
                    "code": "DIVISION_BY_ZERO",
                    "message": "除数不能为零",
                },
            }
        result = args.a / args.b
    return {"ok": True, "result": result}


CALCULATOR = ToolSpec(
    name="calculate",
    description=(
        "执行两个数字的加、减、乘、除运算。"
        "涉及多步计算时，可以根据上一步结果继续调用。"
        "subtract 表示 a-b，divide 表示 a/b。"
    ),
    input_model=CalculateInput,
    handler=calculate,
)
