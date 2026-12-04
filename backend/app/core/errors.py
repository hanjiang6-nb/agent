class ModelError(Exception):
    """模型服务错误；消息可以安全返回给调用者。"""


class AgentError(Exception):
    """Agent 执行流程无法继续。"""
