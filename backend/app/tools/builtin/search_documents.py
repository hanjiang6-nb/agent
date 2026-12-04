from pydantic import BaseModel, Field, ConfigDict
from app.tools.base import ToolSpec
from pathlib import Path
import asyncio
class SearchDocumentInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: str = Field(min_length=1, max_length=100)
    limit: int = Field(
        default=5,
        ge=1,
        le=20,
        description="return result"
    )

KNOWLEDGE_DIR = Path("/data/knowledge")
MAX_FILE_BYTES = 1024 * 1024


def collect_documents() -> tuple[list[Path], list[dict]]:
    files = []
    skipped = []

    for path in sorted(KNOWLEDGE_DIR.iterdir()):
        try:
            # 不跟随指向其他位置的链接。
            if path.is_symlink():
                skipped.append({
                    "file": path.name,
                    "reason": "不支持符号链接",
                })
                continue

            # 只处理文件，不进入子目录。
            if not path.is_file():
                continue

            # 只接受 txt 和 md，兼容大写扩展名。
            if path.suffix.lower() not in {".txt", ".md"}:
                continue

            if path.stat().st_size > MAX_FILE_BYTES:
                skipped.append({
                    "file": path.name,
                    "reason": "文件超过 1 MiB",
                })
                continue

            files.append(path)

        except OSError:
            skipped.append({
                "file": path.name,
                "reason": "无法访问文件信息",
            })

    return files, skipped

def search_documents_sync(args: SearchDocumentInput) -> dict:
    try:
        files, skipped = collect_documents()
    except OSError:
        return {
            "ok": False,
            "error": {
                "code": "KNOWLEDGE_UNAVAILABLE",
                "message": "知识库目录不存在或无法访问",
            },
        }

    matches = []
    keyword = args.query.casefold()

    for path in files:
        try:
            # 最多读取上限 + 1 字节，防止筛选后文件变大。
            with path.open("rb") as file:
                data = file.read(MAX_FILE_BYTES + 1)

            if len(data) > MAX_FILE_BYTES:
                skipped.append({
                    "file": path.name,
                    "reason": "文件超过 1 MiB",
                })
                continue

            content = data.decode("utf-8")

        except UnicodeDecodeError:
            skipped.append({
                "file": path.name,
                "reason": "文件不是有效的 UTF-8 编码",
            })
            continue

        except OSError:
            skipped.append({
                "file": path.name,
                "reason": "文件读取失败",
            })
            continue

        for line_number, line in enumerate(
            content.splitlines(),
            start=1,
        ):
            if keyword not in line.casefold():
                continue

            matches.append({
                "file": path.name,
                "line_number": line_number,
                "text": line[:300],
            })

            if len(matches) >= args.limit:
                return {
                    "ok": True,
                    "result": {
                        "query": args.query,
                        "matches": matches,
                        "skipped": skipped,
                    },
                }

    return {
        "ok": True,
        "result": {
            "query": args.query,
            "matches": matches,
            "skipped": skipped,
        },
    }
async def search_documents(args: SearchDocumentInput) -> dict:
    return await asyncio.to_thread(search_documents_sync, args)

SEARCH_DOCUMENTS = ToolSpec(
    name="search_documents",
    description=(
        "在本地知识库的 TXT 和 Markdown 文档中按关键词搜索，"
        "忽略大小写，返回命中文件名、行号和文本。"
        "用于查找本地笔记和文档，不搜索互联网。"
    ),
    input_model=SearchDocumentInput,
    handler=search_documents,

)