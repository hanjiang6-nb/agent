# 第二天：让真实任务变化驱动 Agent 分析

## 今天的业务目标

昨天解决“持续获取信息”，今天解决“信息变化后自动形成可核对的分析”。
场景是本项目真实开发任务：任务表有负责人、状态、计划；群里有人报告开始开发。系统关联两者，提出待确认事项。
分析不等于批准执行：今天不自动写风险表，不向飞书发消息，也没有接入人事评判。

## 完整执行链

```mermaid
flowchart TD
    A[飞书任务修改] --> B[task-sync 完整扫描]
    B --> C[project_tasks 和 task_changes 原子提交]
    C --> D[Worker 分发未分析的最新变化]
    D --> E[冻结任务和关联消息证据]
    E --> F[同一事务创建 Run 和 ProjectAnalysis]
    F --> G[Worker 领取 租约 心跳 检查点]
    G --> H[千问调用 get_project_evidence]
    H --> I[千问调用 submit_project_analysis]
    I -->|引用或结构错误| H1[工具返回校验错误 模型限轮修正]
    H1 --> I
    I -->|有效| J[保存最终结果 待人工确认]
    J --> K[受保护 API 和 Vue 展示]
```

## 阅读顺序：跟踪一个任务

1. `app/worker.py`：Worker 先调用 `dispatch_changes()`，再领取 Run，根据 `kind` 选择通用 Agent 或项目分析 Agent。
2. `app/repositories/project_analyses.py`：自动入队和手动分析都调用同一个入队函数。任务行锁和 `change_id` 主键确保一个变化只创建一个 Run；两个表一起提交，避免只有消费标记却没有任务。
3. `app/services/analysis_context.py`：读取当前任务和对应变化，构建只属于此任务的输入快照。冻结输入后，不因新消息到来而改变已经在执行的分析。
4. `app/execution/run_executor.py`：沿用已有租约、心跳、版本条件提交和检查点。没有复制一套新的 Worker 状态机。
5. `app/agent/project_analysis.py`：组装专用工具注册表，复用原生 Tool Calling 循环。模型只能读取固定证据和提交分析，不能任意检索别的群、执行本地命令或写飞书。
6. `app/api/routes/project_analyses.py`：所有业务分析接口都需要管理密钥。
7. `frontend/src/components/ProjectAnalysisPanel.vue`：展示状态、建议、原文引用、覆盖限制和过期版本；首次导入任务可以点击分析。

## 关键设计及原因

### 变化去重和版本

- 同一 `change_id` 只有一条 `project_analyses`，重复点击和后台扫描会复用 Run。
- 初始基线不自动批量调用模型，允许显式手动分析。
- 自动调度只针对尚未分发的当前版本；未分发的中间版本合并，历史变化仍保留在数据库。
- 已经开始的旧版本分析不会偷偷改用新输入，页面会标记为历史结果。
- 当前未实现“群新消息单独触发重新分析”；新消息会进入下一次任务版本分析的证据快照。

### 消息关联与范围

- 只读取任务来源群，且该群必须在允许列表中。
- 消息同步超过 120 秒未成功时，不把群消息当成新鲜证据；任务同步超过 90 秒未成功时拒绝新建分析。
- 仅考虑最近七天、最近 500 条未撤回文字消息；最多保留 20 条关联消息，每条最多 1000 字符。
- 同群内唯一的任务编号支持大小写、连接符和前导零归一化：`AGENT-003` 与 `agent03` 对应同一编号。
- 若同群有两个任务归一化后编号相同，则拒绝仅凭编号关联，避免误配；完整任务名称也需要唯一。
- 保留 `matched_by`，可以解释为什么关联。未匹配到不等于没有讨论，不进行跨群猜测。

### 模型结果不能直接当作业务事实

首次真实模型调用曾把空负责人标成高风险，还生成了没有证据的协作风险。服务器将结果留在 `needs_attention`，没有作为成功报告展示。

为让错误可以在 Agent 循环中得到反馈，增加 `submit_project_analysis` 工具：

- Pydantic 检查字段、枚举、长度和证据必填。
- 程序核验记录 ID、字段名和消息 ID 是否属于冻结输入。
- 引文必须是输入原文的连续片段；空字段只能引用空字符串。
- 信息缺失不能直接标为高风险；有发现项时结论必须为待确认。
- 校验错误返回给模型，允许在最多五轮、总计 240 秒内修正；最终仍不合格则保留失败状态。
- 引文匹配只证明引用存在，不证明推理正确，结果始终待人工核对。

### 访问隔离

旧的通用 `/api/v1/runs/{id}` 没有鉴权，因此仅返回 `kind=general` 的教学任务。
项目分析的上下文和结果必须经过 `/api/v1/feishu/project/analyses` 的管理鉴权，猜中内部 Run ID 也不能从旧接口读取。
这仍是本地管理者模式，不是完整多租户权限系统。

### 恢复与重试边界

- 已完成检查点可以复用，报告会再次进行证据核验。
- 原有工具中间阶段的自动恢复限制仍保留，没有假称支持所有阶段接管。
- 失败和待处理分析允许显式重试，同一 Run 最多三次；此类工具没有外部写操作，清空检查点重新执行不会重复业务写入。
- 任务已产生新版本时拒绝重试旧分析，转而分析当前版本。
- 重试会继续使用原证据快照，而不是悄悄拉取不同输入。

## API

| 方法与路径 | 作用 |
| --- | --- |
| `GET /api/v1/feishu/project/analyses` | 最近 30 条授权范围内分析及证据 |
| `POST /api/v1/feishu/project/tasks/{record_id}/analysis` | 分析当前版本，重复请求返回相同 Run |
| `POST /api/v1/feishu/project/analyses/{run_id}/retry` | 受限重试失败任务 |

## 文件变更

- 新增：`models/project_analysis.py`、`alembic/versions/0008_project_analysis.py`。
- 新增：`services/analysis_context.py`、`repositories/project_analyses.py`、`agent/project_analysis.py`。
- 新增：`api/routes/project_analyses.py`、`ProjectAnalysisPanel.vue`。
- 修改：`models/run.py`、`models/__init__.py`、`repositories/runs.py`、`worker.py`、`api/router.py`、`api/routes/project_board.py`、`ProjectBoardPanel.vue`、`compose.yaml`（Worker 自动重启策略）。

## 今天读懂这五个问题即可

1. 一个飞书变化如何变成一个持久化 Run？为什么不能重复创建？
2. 为什么模型拿到的是固定证据，而不是每次工具调用都读取实时全群数据？
3. `get_project_evidence → submit_project_analysis → 最终回答` 如何构成真实 Tool Calling 循环？
4. 引用核验通过与业务判断正确有什么区别？
5. 为什么业务分析不能直接沿用没有鉴权的旧任务查询接口？
