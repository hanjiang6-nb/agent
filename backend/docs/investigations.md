# 持续调查：从新证据到下一轮执行

消息归属由 Agent 结合项目上下文判断，详情见[对话理解与事项关联](conversation-association.md)。此处说明调查版本、Worker、检查点和发布机制。

交付日期：2026-12-09。当前业务是跟进授权飞书项目任务：任务说明变化、明确关联的群消息和引用回复都可以让同一调查事项继续执行。页面地址为 http://127.0.0.1:18180/employee.html 。

调查事项标识业务问题，证据版本标识它依赖的群消息和任务表快照。执行记录描述一次模型或工具调用过程。

## 从启动顺序读代码

1. `app/worker.py:main` 启动任务执行循环，同时为各项后台工作分别启动 `poll_job`。
2. `poll_job` 周期性调用调查协调器。模型正在回答用户问题时，调查仍可发现新证据。
3. 原有飞书 collector 和 task-sync 仍是独立后台服务，约十五秒拉取。协调器只读它们的本地投影，不再次访问飞书。
4. Worker 的 `run_once` 仍使用 `claim_next_run` 领取 Run，调用 `execute_run`，继续由心跳与检查点保障执行。

数据库恢复后协调器可再次扫描；没有只放在内存里的待续查队列。关闭网页不会停止调查。

## 一条消息进来，实际走哪些函数

```mermaid
flowchart TD
    A[collector.sync_chat 获取真实消息] --> B[events.ingest_message 保留 parent_id/root_id]
    B --> C[feishu.persist_message 去重保存当前观测]
    C --> D[worker.poll_job 调度调查]
    D --> E[investigations.coordinate 锁定调查事项]
    E --> F[advance → observe]
    F --> G[investigation_evidence.collect_evidence]
    G --> H{证据摘要是否变化}
    H -->|没有变化| I[不创建新 Run]
    H -->|变化| J[证据版本递增 保存快照和变化记录]
    J --> K[settle 核对上一轮执行]
    K --> L{当前是否还有执行}
    L -->|有| M[保留最新证据 等当前轮结束]
    L -->|没有| N[schedule 创建下一轮 Run]
    N --> O[claim_next_run → execute_run]
    O --> P[ProjectAnalysisRuntime.run]
    P --> Q[get_project_evidence → submit_project_analysis]
    Q --> R[finish_run 保存受租约保护的结果]
    R --> D
    K --> S[只发布与当前证据版本一致的结果]
```

建议在 PyCharm 按以下顺序阅读，不要一开始把所有文件都打开：

1. `app/models/investigation.py`：事项、快照、事件三张表分别存什么。
2. `app/repositories/investigations.py:advance`：主流程只有观察、收尾、安排下一轮三个步骤。
3. `app/services/investigation_evidence.py:collect_evidence`：什么算新证据，什么消息属于这个任务。
4. `investigations.py:schedule`：创建 Run 时怎样冻结输入、带入上轮报告和人工意见。
5. `app/agent/project_analysis.py`：模型怎样通过工具提交 follow_up，而程序怎样校验。
6. `investigations.py:settle`：旧结果为什么不能成为事项当前结论。
7. `frontend/src/components/InvestigationPanel.vue`：如何把事项状态、证据版本、时间线显示出来。

之后再回看原有 `run_executor.py`、`heartbeat.py`、`run_checkpoint.py`。这些执行基础没有另起一套。

## 如何判断“有新证据”

证据摘要包含任务记录与任务版本、关联消息的观测标识及是否仍可使用。轮询时间、采集心跳和页面刷新时间不参与摘要，避免每五秒都调用模型。

消息归属有三种可解释依据：同群唯一任务编号、唯一完整任务名称、指向已关联消息的真实回复关系。回复祖先同样必须在当前应用和当前授权群内，不能仅凭一个陌生 parent_id 就放行。

采集器原有 `last_observation_id` 用于识别内容变化；重叠窗口读到同一条消息不会创建新证据。升级时允许在同一消息版本上补齐缺失的回复关系，重复回填仍然幂等。

为了避免消息随着时间滑出窗口引发假续查，初始历史起点固定为事项创建前七天。每轮检查最新 500 条，并保留已关联消息和必要的已知祖先；模型最多接收最新 20 条，每条 1000 字符。关联观测累计超过 1000 条会显式要求人工整理。

已观测到撤回的消息不会继续供模型引用；回复祖先失效时，会重新判断其回复的关联关系。采集器仍有历史编辑与撤回的观测窗口限制，不能声称完整捕获飞书全部历史变化。

## 最值得理解的并发边界

假设 Run A 使用证据 v1，执行中收到新消息，事项变为证据 v2：

```text
A 的结果正常写入 runs，作为执行历史保留。
settle 发现 A.evidence_version != case.evidence_version。
记录 result_superseded，不更新当前结论指针。
schedule 创建使用 v2 的 Run B。
B 完成且版本仍为 v2，才更新 published_run_id / published_version。
```

如果忙碌期间连续收到 v2、v3，只为最新 v3 安排下一次执行；v2 快照仍保留，执行历史可以出现 1、3，证据历史仍是 1、2、3。

数据库 `(scope, task_record_id)` 唯一约束保证每个任务只有一个事项；`(investigation_id, evidence_version)` 唯一约束保证一份证据不会安排两次不同执行。协调器用 `FOR UPDATE SKIP LOCKED`，手动入口锁同一事项；统一锁顺序为事项 → 分析，避免与审核形成反向锁等待。

结果发布与模型执行采用分开的事务。进程若在 finish_run 后退出，下一轮协调会从已持久化的 Run 继续发布，不需要重新问模型。若在创建证据或 Run 时事务失败，整笔回滚，不留下半个事项或孤立执行。

## 续查与检查点恢复的区别

新证据续查创建新的 Run，使用新上下文，不把新消息塞进旧 Run 的检查点。旧 Run 的历史报告和人工意见作为明确标注的背景传给新 Run；模型只能用当前证据做引用。

检查点恢复发生在同一个 Run 内，用来处理执行中断，沿用原来的固定输入、轮次和工具记录。这保留了已有恢复协议，也避免恢复时悄悄换题。

## 人工审核如何接上

新报告仍显示在原有分析审核区。审核和写回前调用 `assert_current_evidence`，既核对事项证据版本，也重新计算当前观测摘要。因此即使新消息刚入库、协调器尚未轮询，旧结论也不能被批准写入。

已经完成的旧审核和飞书记录不被删除。相同审核重放仍复用旧结果；它是历史事实，不会被伪装成最新调查结论。未知写入的核验也继续复用原写入账本。

上一轮没有人工审核时，续查会在事项历史中找最近被审核的分析，带入其意见与最多五条补充反馈，不因自动执行了一轮就遗忘人工意见。相同证据不再触发新 Run，驳回后需要新证据才能自动重新调查。

## 状态与 API

| 状态 | 含义 |
|---|---|
| investigating | 已安排或正在执行一轮调查 |
| waiting_evidence | 信息仍不足，或人工已处理，等待来源变化 |
| needs_review | 模型提交了需人工处理的发现 |
| monitoring | 当前没有待处理发现，继续观察 |
| needs_attention | 当前执行失败或结果结构需要处理，可使用原有重试入口 |
| source_unavailable | 任务删除、授权变化或采集过期，暂停发布与新执行 |

`follow_up` 由模型提交 disposition、reason、questions。等待证据必须有具体问题；存在未解决发现时不能提交 monitoring。这里只表达当前判断，不自动对领导发通知，也不自动认定业务事故。

接口均继承本地管理者鉴权：

- GET `/api/v1/feishu/project/investigations`：事项当前状态、报告指针、版本、时间线、执行历史。
- POST `/api/v1/feishu/project/tasks/{record_id}/analysis`：保留原路径，开启或查看持续调查；返回事项与 Run 身份、事项证据版本和执行所用证据版本。
- GET `/api/v1/feishu/project/analyses`：原执行详情增加 investigation_id、evidence_version；旧证据显示为历史分析。
- 原 review、feedback、retry 与 writeback/retry 接口继续使用。
