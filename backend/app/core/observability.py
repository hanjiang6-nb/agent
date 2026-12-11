"""按任务关联的 JSON 日志；仅记录允许的元数据和无消息体的异常栈。"""
import asyncio
import json
import logging
import time
import traceback
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone


_context = ContextVar("execution_log_context", default={})
_logger = logging.getLogger("app.execution")
_fields = {
    "run_id", "request_id", "worker_id", "execution_version", "stage",
    "round_number", "tool", "checkpoint_sequence", "checkpoint_phase",
    "duration_ms", "status", "error_code", "http_status", "timeout_kind",
}


@contextmanager
def log_context(**fields):
    token = _context.set({**_context.get(), **fields})
    try:
        yield
    finally:
        _context.reset(token)


def exception_details(exc):
    """保留异常类型、文件/行号/函数和因果链；不输出异常文本、源码或局部变量。"""
    chain = []
    seen = set()
    while exc is not None and id(exc) not in seen and len(chain) < 8:
        seen.add(id(exc))
        frames = traceback.extract_tb(exc.__traceback__)
        chain.append({
            "type": type(exc).__name__,
            "frames": [
                {"file": f.filename, "line": f.lineno, "function": f.name}
                for f in frames
            ],
        })
        exc = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)
    return chain


class JsonLogFormatter(logging.Formatter):
    def format(self, record):
        data = {
            "time": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "event": record.getMessage(),
        }
        metadata = {**_context.get(), **getattr(record, "event_fields", {})}
        data.update({k: v for k, v in metadata.items() if k in _fields and v is not None})
        if record.exc_info and record.exc_info[1] is not None:
            data["exception_chain"] = exception_details(record.exc_info[1])
        return json.dumps(data, ensure_ascii=False, default=str)


def configure_logging():
    logger = logging.getLogger("app")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if not any(getattr(h, "agent_json_handler", False) for h in logger.handlers):
        handler = logging.StreamHandler()
        handler.agent_json_handler = True
        handler.setFormatter(JsonLogFormatter())
        logger.addHandler(handler)


def log_event(event, *, level=logging.INFO, exception=None, **fields):
    if exception is not None:
        for name in ("error_code", "http_status", "timeout_kind"):
            value = getattr(exception, name, None)
            if value is not None:
                fields[name] = value
    _logger.log(
        level, event, extra={"event_fields": fields},
        exc_info=(type(exception), exception, exception.__traceback__) if exception else None,
    )


@contextmanager
def log_stage(stage, **fields):
    """覆盖一个真实操作：开始、完成、失败或协作式取消。"""
    with log_context(stage=stage, **fields):
        started = time.monotonic()
        log_event("started")
        try:
            yield
        except asyncio.CancelledError:
            log_event("cancelled", level=logging.WARNING,
                      duration_ms=round((time.monotonic() - started) * 1000, 2))
            raise
        except Exception as exc:
            log_event("failed", level=logging.ERROR, exception=exc,
                      duration_ms=round((time.monotonic() - started) * 1000, 2))
            raise
        else:
            log_event("completed", duration_ms=round((time.monotonic() - started) * 1000, 2))
