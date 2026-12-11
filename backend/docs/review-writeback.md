# 人工审核、反馈与飞书风险写回

本次交付（2026-12-09）：任务变更触发分析后，管理者在工作台选择发现、编辑风险说明、填写意见，确认后由 Worker 写入飞书风险表。驳回只记录理由，不创建风险。追加反馈保存为操作历史。

打开 http://127.0.0.1:18180/employee.html ，用本地管理者令牌登录；在“Agent 项目分析”查看每个分析的审核区。令牌不保存在浏览器持久存储，刷新整页后需要重新连接。

## 为什么需要这次改造

此前模型分析结果只有 `pending_review` 展示标记，缺少持久化的审核决定、驳回理由及反馈历史；风险写入接口和分析结果之间也没有业务关联。因此模型完成不等于业务处理完成。

现在将审核视为独立业务事实，存入 `app.analysis_reviews`；确认记录同时充当待写回任务。操作历史存入 `app.review_events`。已有 Worker 消费待写回记录，复用 `app.board_writes` 和飞书客户端，而不是由页面直接调用飞书或重新让模型决定是否写入。

这是一条完整的数据生命周期：输入证据 → 模型建议 → 版本绑定的审核 → 固定写入内容 → 写入账本 → 外部记录 → 可查询历史。无需增加 Redis 或新的服务。

## 按业务顺序读代码

```mermaid
flowchart TD
    A[任务变更 → ProjectAnalysisRuntime → 分析报告] --> B[AnalysisReviewPanel.vue 核对发现与填写意见]
    B --> C[POST analyses/run_id/review]
    C --> D[submit_review 锁定分析 校验报告摘要和任务版本]
    D -->|驳回| E[decision=rejected / write_state=not_required]
    D -->|确认| F[decision=confirmed / write_state=pending]
    E --> G[review_events 保存操作]
    F --> G
    F --> H[Worker.run_once → process_next_writeback]
    H --> I[preflight 核对最新任务与引用消息]
    I --> J[deliver_risk → reserve ready]
    J --> K[查询风险编号 → claim_send 争取唯一发送权]
    K --> L[ProjectBoard.create_risk]
    L --> M[账本 succeeded / 审核 written / 保存 record_id]
    M --> N[页面展示飞书链接与操作历史]
    B --> O[POST feedback → append_feedback → 追加事件]
```

先读这六处即可：

1. `frontend/src/components/AnalysisReviewPanel.vue`：确认、驳回、追加反馈的表单和状态。
2. `app/api/routes/project_analyses.py`：路由、鉴权和业务错误映射。
3. `app/repositories/analysis_reviews.py`：审核事务、版本校验、幂等冲突、反馈记录。
4. `app/worker.py` → `app/services/review_writeback.py`：后台领取与写回前核验。
5. `app/services/project_board.py` → `app/repositories/board_writes.py`：外部副作用的发送与核验协议。
6. `app/models/analysis_review.py` 与 `alembic/versions/0009_analysis_review.py`：表结构及迁移。

`app/repositories/project_analyses.py:list_analyses` 把不可变的模型报告与可变化的审核状态组合给页面。不要修改 `runs.result` 里的模型原始报告来表示人工结论。

## 两种状态为什么分开

| 审核决定 | 写回状态 | 含义及后续动作 |
|---|---|---|
| confirmed | pending | 审核已提交，等待后台写回；关闭网页不影响 |
| confirmed | written | 已取得远端记录 ID，可打开飞书核对 |
| confirmed | failed | 读取或核验失败达到三次，可恢复处理 |
| confirmed | blocked | 数据版本、授权或目标发生变化，禁止提交旧内容 |
| confirmed | needs_confirmation | 外部写入可能发生，只允许查询核验，不再次发送 |
| rejected | not_required | 驳回理由已保存，不生成风险写回内容 |

审核决定每份分析只有一次。相同请求重复提交复用原结果，不同决定或不同内容返回 409；需要补充意见时追加反馈。历史分析可以驳回归档，不能确认写入。

审核绑定 `expected_report_hash` 与 `expected_task_version`，不能把旧页面上的结论批准到新版本任务。确认时选择具体 finding；写入的消息证据来自所选 finding，客户端不能任意指定消息或飞书表格。

## 外部写入为什么不直接重试

确认与创建飞书记录不可能处在一个数据库事务里。因此先持久化确认，再处理外部效果。

- 风险编号为 `REVIEW-{run_id 去除横线}`，同一分析始终相同。
- `board_writes` 的 `(target, key)` 唯一，参数摘要不同则拒绝。
- `ready` 表示尚未获取发送权；远端读取失败可安全重试。
- `claim_send` 使用条件 UPDATE，把 ready 原子改成 sending，并在 POST 前提交这一意图；只有一个执行者能成功。
- sending / needs_confirmation 表示可能已发送。恢复时先查飞书相同编号，审核写回需核对全部九个字段；不能确认则转人工处理。
- 成功账本直接复用 record_id。迟到的错误不能把成功改回失败。
- Worker 用 `FOR UPDATE SKIP LOCKED` 领取审核行，避免两个 Worker 同时处理；重启会释放行锁，持久化账本仍保留。

若 POST 成功但本地保存失败，恢复后查到同一条匹配记录即可完成；如果没查到，不能凭“查不到”断定未写入，因此不会盲目再次 POST。不要将这个方案描述成跨系统 exactly-once。

本地审核已成功与飞书写回成功是两件事。页面会分别展示，不会把网络错误当作人工决定丢失。

## 接口

以下接口都要求 `Authorization: Bearer EMPLOYEE_OPERATOR_TOKEN`，响应不缓存。

| 接口 | 作用 |
|---|---|
| GET `/api/v1/feishu/project/analyses` | 报告、摘要、审核状态、写回状态、反馈历史 |
| POST `/api/v1/feishu/project/analyses/{run_id}/review` | 提交 confirmed 或 rejected 决定 |
| POST `/api/v1/feishu/project/analyses/{run_id}/feedback` | 追加反馈，携带 UUID request_id 防重复 |
| POST `/api/v1/feishu/project/analyses/{run_id}/writeback/retry` | 恢复读取处理；未知写入仅核验 |

确认请求包含 `decision`、`expected_report_hash`、`expected_task_version`、`feedback`、`selected_findings`、`summary` 和 `level`。驳回不带所选发现或风险说明。400/422 表示输入问题，409 表示业务状态冲突，401 表示缺少有效令牌。不要对所有错误统一“重试一次”。

## 边界与尚未验证项

- 追加反馈保存在工作台；飞书“人工反馈”保存最初确认意见。没有做反馈双向同步或覆盖远端人工编辑。
- 当前只有本地管理者令牌，actor 为 `local_operator`，不是企业用户身份认证；不伪造具体审核人姓名。
- 幂等范围是同一分析。跨任务版本的“同一个业务风险”合并尚未实现。
- 任务读取核验与飞书 POST 之间无法锁住远端，期间仍可能被人修改；消息核验依据采集器当前观测，其重叠窗口不能保证捕获更早消息的全部编辑撤回。
- Worker 处理写回后才领取下一分析，当前正在执行的分析会延迟写回；未新增独立高并发写回队列。
- 自动审批拒绝了临时代理切换的故障注入命令，仅返回 blocked by policy；本次未执行该断网恢复验证。写入超时、POST 后崩溃恢复分支保留实现，但不计为已完成故障注入测试。
- 成功账本复用历史结果；远端记录被人为删除或改写后，不自动重建。风险表展示会读取远端当前值，历史审核不会随之改写。
- 没有发送飞书群消息，没有改变任务状态、负责人或截止日期。
