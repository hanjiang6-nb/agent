class ModelError(Exception):
    """模型服务错误；消息可以安全返回给调用者。"""

    def __init__(self, message, *, error_code="MODEL_ERROR", http_status=None, timeout_kind=None):
        super().__init__(message)
        self.error_code = error_code
        self.http_status = http_status
        self.timeout_kind = timeout_kind


class AgentError(Exception):
    """Agent 执行流程无法继续。"""

    error_code = "AGENT_ERROR"


class LeaseLostError(Exception):
    """执行权失效或无法确认；不能继续提交任务结果。"""

    error_code = "LEASE_LOST"


class CheckpointRecoveryError(Exception):
    """检查点无法安全恢复，需要人工处理；消息不包含检查点正文。"""

    error_code = "CHECKPOINT_RECOVERY_ERROR"


class CheckpointWriteError(Exception):
    """检查点没有确认保存成功，不能继续推进任务。"""

    def __init__(self, message, *, error_code="CHECKPOINT_WRITE_ERROR"):
        super().__init__(message)
        self.error_code = error_code
