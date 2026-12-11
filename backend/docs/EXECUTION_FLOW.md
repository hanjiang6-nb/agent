# 执行流程与排错

## 从一个问题开始

后台任务入口是 `POST /api/v1/runs`。HTTP 接口只保存 pending 任务并返回 ID，
Worker 在另一个进程领取它。两者通过数据库串起来，而不是 HTTP 函数直接调用 Worker。

```mermaid
flowchart TD
    A[POST /api/v1/runs] --> B[repositories.runs.create_run 保存 pending]
    B -. 数据库队列 .-> C[worker.main → run_once]
    C --> D[claim_next_run 领取 pending 或租约过期的 running]
    D --> E[execute_run 分类失败、提交结果]
    E --> F[run_with_heartbeat 协调两个协程]
    F --> G[AgentRuntime.run]
    F --> H[heartbeat_loop → renew_lease]
    G --> I[AgentState.persist]
    I --> J[DatabaseCheckpointWriter.__call__ → save_checkpoint]
    G --> K[ModelClient.complete]
    K --> L{模型返回什么}
    L -->|工具调用| M[ToolExecutor.execute]
    M --> N[记录 observation → 保存 tool_observed]
    N --> G
    L -->|最终回答| O[保存 completed 检查点]
    O --> P[停止心跳 → finish_run 条件提交]
    P --> Q[GET /api/v1/runs/id 查询结果]
```

`POST /api/v1/agent/chat` 则直接调用 `AgentRuntime.run`，不创建后台任务、租约或数据库检查点。
它的日志用 request_id 关联；后台任务日志用 run_id、worker_id、execution_version 关联。

## 只按这个顺序阅读

1. `app/worker.py`：main 如何轮询，run_once 如何领取。
2. `app/execution/run_executor.py`：execute_run 如何收尾，run_with_heartbeat 如何协调两个协程。
3. `app/agent/runtime.py`：模型、工具、反馈循环。
4. `app/agent/state.py`：上下文和步骤如何组成检查点；序号只有写入成功才增加。
5. `app/execution/checkpoint_writer.py`：如何调用数据库保存、如何解释保存失败。
6. `app/execution/heartbeat.py`：正常停止与续租失败的区别。
7. `app/repositories/run_execution.py`：领取与最终提交；`run_lease.py`：续租与执行权条件；
   `run_checkpoint.py`：检查点写入条件。

AgentRuntime 不持有某次任务的 messages；每次 run 创建独立 AgentState，避免不同任务串上下文。
execution 负责执行权和持久化，agent 负责模型与工具循环，repository 负责 SQLAlchemy 事务。

## 按任务定位错误

在 PowerShell 进入 `backend`，把下面的 UUID 换成 API 返回的任务 ID：

```powershell
$runId = '实际任务 UUID'
Invoke-RestMethod "http://127.0.0.1:18081/api/v1/runs/$runId"
docker compose exec -T api python -m scripts.inspect_run $runId
docker compose logs --no-color --no-log-prefix worker | Select-String -SimpleMatch $runId
```

第一条读 API 状态，第二条直接读数据库的执行元数据，第三条看该任务的阶段日志。
inspect_run 不打印任务正文、上下文或工具参数。数据库内完整检查点仍保存执行上下文。

每个阶段记录 started，以及 completed、failed 或 cancelled；包含 duration_ms。
先找到该任务第一条 failed，再看 stage 和 exception_chain 的文件、行号、函数。
日志中的容器路径 `/app/app/...` 对应本地 `backend/app/...`。

| stage | 负责什么 | 优先查看 |
|---|---|---|
| task_claim | 从队列领取任务 | worker.py、run_execution.py |
| checkpoint_save | 写入阶段快照 | checkpoint_writer.py、run_checkpoint.py |
| checkpoint_restore | 校验并恢复快照 | recovery.py、runtime.py |
| model_call | 请求模型网关 | openai_compatible.py |
| model_response | 校验模型返回 | runtime.py、contracts.py |
| tool_call | 校验并执行工具 | tools/executor.py、对应 builtin 工具 |
| lease_renew | 心跳续租 | heartbeat.py、run_lease.py |
| task_finish | 条件提交最终状态 | run_executor.py、run_execution.py |
| execution | 整个任务的收尾结果 | run_executor.py |

阶段 completed 只表示该操作返回；只有 execution 的 finished 和数据库终态才能证明任务已提交。
工具返回 ok=false 时另记 tool_returned_error，结果仍反馈给模型；不等于整条任务已失败。

## 如何理解失败

- MODEL_TIMEOUT：看 timeout_kind 判断连接、读取等超时；检查点应停留在最近已保存阶段。
- MODEL_HTTP_ERROR：看 http_status；例如 404 是网关拒绝该请求，不能直接推断为网络超时。
- CHECKPOINT_REJECTED：数据库条件不满足，例如版本变化、租约过期或序号冲突。
  任务执行中止，不能继续调工具或覆盖最终状态。
- CHECKPOINT_DATABASE_ERROR：检查点写入无法确认，保留现场。不能把它当成功继续执行。
- LEASE_LOST：续租失败或无法确认执行权，停止本地 Agent 协程。
- CHECKPOINT_RECOVERY_ERROR：缺少检查点、内容损坏、问题不匹配或阶段不支持，尝试提交 needs_attention。
- 未分类异常：尝试提交 needs_attention；按异常类型、文件与行号排查。

错误日志保留异常类型、因果链和调用栈位置，不打印异常原文、SQL 参数、HTTP 请求体、密钥或源码行。
定位数据库/网络问题时再做针对性诊断，不要为方便调试直接输出环境变量或完整请求。

## 当前边界

Worker 领取 pending 或租约过期的 running，通过 FOR UPDATE SKIP LOCKED 保证同一行不会被同时领取。
接管事务更换 worker_id、增加 execution_version、创建新租约，保留检查点和首次 started_at。
恢复前不清空进度，也不把过期任务先改回 pending。日志中 claimed 表示新领取，reclaimed 表示接管。

model_ready 从已保存轮次继续，使用快照内的上下文与轮数预算；模型请求可能再次发出。
completed 直接复用结果，再由 finish_run 校验新执行权并提交成功。
接管任务检查点为空、校验失败或处于 tool_pending/tool_observed 时转为 needs_attention，
不会据此重跑工具。此处是保守边界，尚未实现工具阶段恢复、外部写入幂等和自动重试次数上限。

abandoned 表示本次执行停止，数据库可能仍显示 running；租约过期后可被接管，
实际恢复结果需要结合后续日志与数据库终态判断。取消协程不能撤销已完成的外部写入，
to_thread 超时也不能强制停止底层线程；数据库写入仍须校验执行版本与有效租约。

## 验证入口

- `tests/test_observability.py`：异步和线程日志关联、敏感字段过滤、异常链、取消事件。
- `tests/test_run_repository.py`：真实 PostgreSQL 的状态、锁、租约、检查点写入边界。
- `tests/test_tools.py`：真实工具校验与执行。
- `tests/verify_worker_checkpoint.py`：真实模型、工具、API 与数据库检查点一致性。
- `scripts/verify_takeover.ps1`：真实进程中断验收，运行前确保队列空闲且只有一个常驻 Worker。
  脚本在两次真实工具结果保存后 SIGKILL Worker，启动新进程，等待原租约自然到期，
  检查版本递增、旧执行者写入拒绝、历史结果复用及 API/数据库一致性。
  它会中断本地 Worker，不能当作生产健康检查；证据保存到 var/verification/takeover-*。
- `tests/verify_takeover_boundaries.py`：停止常驻 Worker 后，在专用新建任务上注入过期状态，
  验证 completed 结果复用，以及缺失、损坏、工具阶段检查点进入待处理。
- `tests/verify_execution_errors.py`：真实无效模型请求和执行版本冲突的故障注入。
  运行前须停止常驻 Worker，显式指定脚本要求的无效模型名，完成后重新启动 Worker。
  该脚本仅人工结案自己的版本冲突测试任务，不代表自动恢复。

构建成功不能替代上述运行验证；测试数据与日志保存在本地 var/verification，不提交仓库。
