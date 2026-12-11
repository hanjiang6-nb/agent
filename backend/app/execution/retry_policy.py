"""Retry transient model failures only for reads and turn-keyed idempotent actions."""

DELAYS = (30, 120)
RETRYABLE_KINDS = {"conversation_link", "project_question"}


def failure_details(exc):
    code = getattr(exc, "error_code", type(exc).__name__)
    http_status = getattr(exc, "http_status", None)
    transient = code in {
        "MODEL_TIMEOUT",
        "MODEL_CONNECTION_ERROR",
        "MODEL_STREAM_INCOMPLETE",
    } or (
        code == "MODEL_HTTP_ERROR"
        and (
            http_status == 429
            or isinstance(http_status, int)
            and 500 <= http_status <= 599
        )
    )
    return {"code": code, "http_status": http_status, "transient": transient}


def retry_delay(kind, attempt, failure):
    if kind not in RETRYABLE_KINDS or not (failure or {}).get("transient"):
        return None
    return DELAYS[attempt] if 0 <= attempt < len(DELAYS) else None


def retry_view(run):
    return {
        "attempt": run.retry_attempt,
        "max_retries": len(DELAYS),
        "after": run.retry_after.isoformat() if run.retry_after else None,
        "parent_run_id": str(run.retry_parent_id) if run.retry_parent_id else None,
        "state": (run.failure or {}).get("retry_state"),
        "error_code": (run.failure or {}).get("code"),
    }
