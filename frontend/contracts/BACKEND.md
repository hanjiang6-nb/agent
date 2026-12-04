# Agent Workbench 接口说明

后端版本 0.3.0。openapi.json 从运行中的 FastAPI 导出，路径统一以 /api/v1 开头。Vue 通过 Nginx 同源代理访问，不在前端保存模型密钥。

## 身份

POST /auth/register 或 /auth/login，提交 username 和 password。用户名 3—32 位字母/数字/下划线，密码 10—128 位。成功后服务端设置 agent_session HttpOnly / SameSite=Strict Cookie。GET /auth/me 获取身份，POST /auth/logout 撤销当前会话。页面已有登录、注册和退出入口。

任务、审批和笔记按账号隔离，客户端不能指定可信 owner_id。当前所有注册用户拥有相同的个人工作空间工具集合；团队角色权限尚未实现。写请求需要精确匹配允许的 Origin，Content-Type 为 application/json。

## 任务

POST /runs：goal 必填，title 可选；approval_policy 只能是 require_write_confirmation。必须提供 Idempotency-Key。创建事务提交后返回 202，模型执行在独立 Worker 进行。只有自然语言目标，不要求固定项目或日期。

GET /runs 返回 items、total、summary；total 受筛选影响，summary 是当前账号全部任务的统计。progress.completed 统计 SUCCEEDED/SKIPPED 节点，失败节点不冒充完成。GET /runs/{id} 包含节点、计划版本、question、conversation_version。

WAITING_INPUT 时 POST /runs/{id}/messages，提交 text、expected_version 和 Idempotency-Key。回复落库后任务重新排队。过期会话版本返回 409。

GET /runs/{id}/events 返回最近 limit 条事件，按时间推进顺序排列，total 为全部事件数。GET /runs/{id}/result 在结果未生成时返回 ready=false；生成后返回 markdown 文本。页面按纯文本展示，避免执行模型 HTML。

## 审批和工具

GET /tools 只列出现有五个工具：system.time、math.calculate、notes.list、notes.read、notes.create。没有注册 GitLab、飞书或 MCP；不能把未接入系统展示成可用。

保存笔记会暂停任务，进入 WAITING_APPROVAL。GET /approvals?status=PENDING 展示实际参数、版本和 SHA-256 摘要。POST /approvals/{id}/decision 提交 decision、reason、expected_version、payload_hash，并提供 Idempotency-Key。拒绝必须填写原因。

审批回执表示决定已持久化，不表示笔记已经执行。Worker 校验批准内容后，将实际笔记、执行输出和上下文原子保存；拒绝则不写入。重复审批同键同体返回原回执；不同内容、过期版本、摘要篡改返回 409。

## 错误和边界

错误为 error.code/message/request_id；未登录 401、跨账号资源 404、冲突 409、参数无效 422。前端遇到业务 401 返回登录页，并清除当前账号的内存草稿。

网络失败或写请求 5xx 不能被解释成“未执行”。相同内容重试沿用幂等键，先查询实际状态。当前写工具仅针对本地数据库笔记；外部系统未知写入核对、多角色协作、并行 DAG 仍未实现。

GET /health 检查数据库/业务表并报告 worker_online。它不验证每次远端模型调用，也不能替代完整业务验收。实际证据见后端 reports/BUSINESS-VERIFICATION.md。
