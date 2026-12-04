from typing import Literal
from pydantic import BaseModel, Field, ConfigDict
from app.tools.base import ToolSpec

class AnalyzeTextInput(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    text: str = Field(min_length=1, max_length=5000,description="需要统计的原始文本， 保留空格和换行")

async def Analyzetext(args: AnalyzeTextInput):
    return {
            "ok": True,
            "result": {
                "character_count": len(args.text),
                "non_whitespace_count": sum(1 for character in args.text if not character.isspace()),
                }
            }




ANALYZE_TEXT = ToolSpec(
    name="analyze_text",
    description="统计文本总字符数和排除所有空白字符后的字符数",
    input_model=AnalyzeTextInput,
    handler=Analyzetext,
)