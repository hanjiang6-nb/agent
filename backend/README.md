# Agent Workbench 后端

飞书项目助理从群讨论和任务表发现需要跟进的事项。打开工作台可以查看来源、选择接收私聊提醒，或者直接提问。使用与代码入口见[主动提醒与连续追问](docs/主动提醒与连续追问.md)。

最新业务主线见 [群会话、口头任务与双向同步](docs/conversation-two-way-sync.md)：原始消息 → 话题划分 → 口头任务 → 表格对照 → 持久化同步账本 → 飞书写入与反向通知。阅读时以该文档为当前业务实现入口。

当前实现：请求校验、健康检查、真实千问问答、工具循环及轮次记录、任务创建与查询持久化。
任务存取已采用 SQLAlchemy ORM，并实现原子领取与条件结果提交模块。
独立 Worker、60 秒任务租约、15 秒心跳及过期提交拦截已实现。
检查点写入和按任务关联的 JSON 阶段日志已实现；函数调用图与排错命令见
[执行流程与排错](docs/EXECUTION_FLOW.md)。
已支持过期任务原子接管，以及 model_ready 和 completed 两种检查点恢复。
工具阶段无法安全核验时进入人工处理。现有管理密钥鉴权、风险审核、LangGraph 业务编排和本地 CI/CD 已实现；完整 SSO、通用 RBAC、生产发布及任意工具自动恢复仍不具备。

## 目录与职责

```text
backend/
├── app/
│   ├── main.py                  # 创建 FastAPI 应用
│   ├── worker.py                # Worker 入口：轮询和领取
│   ├── execution/
│   │   ├── run_executor.py     # 已领取任务的执行、失败分类、收尾
│   │   ├── heartbeat.py        # 定时续租，丢失执行权时抛出异常
│   │   └── checkpoint_writer.py # 将 Agent 检查点写入数据库
│   ├── api/
│   │   ├── router.py            # 汇总 HTTP 路由
│   │   ├── dependencies.py      # 组装模型、工具和执行器
│   │   └── routes/
│   │       ├── agent.py         # Agent 问答接口
│   │       ├── runs.py          # 任务输入校验接口
│   │       └── health.py        # 存活和数据库就绪检查
│   ├── schemas/task.py          # HTTP 请求数据结构
│   ├── agent/
│   │   ├── runtime.py          # 模型与工具的循环
│   │   ├── state.py            # 每次执行独立的上下文、步骤和快照
│   │   ├── checkpoint.py       # 检查点结构与写入协议
│   │   ├── contracts.py        # 模型工具调用结构校验
│   │   └── prompts.py          # Agent 系统提示词
│   ├── llm/
│   │   ├── base.py             # 模型客户端协议
│   │   └── openai_compatible.py # 当前千问网关适配器
│   ├── tools/
│   │   ├── base.py             # 工具定义约定
│   │   ├── registry.py         # 工具目录，拒绝重复名称
│   │   ├── executor.py         # 参数校验与执行
│   │   └── builtin/calculator.py # 计算工具
│   ├── core/
│   │   ├── settings.py         # 模型环境配置，密钥不进入 repr
│   │   ├── observability.py    # 任务关联、阶段耗时、安全异常栈
│   │   └── errors.py           # 模型和执行流程的错误
│   ├── models/run.py           # SQLAlchemy 任务模型
│   ├── repositories/
│   │   ├── runs.py             # ORM 创建与查询
│   │   ├── run_execution.py    # 原子领取、版本校验与结果提交
│   │   ├── run_lease.py        # 续租和有效执行权条件
│   │   └── run_checkpoint.py   # 检查点条件写入
│   └── db/
│       ├── base.py             # DeclarativeBase
│       ├── connection.py       # Engine、SQLAlchemy 健康查询
│       └── session.py          # Session 工厂
├── alembic/versions/           # 版本化数据库迁移
├── alembic.ini
├── scripts/create_app_user.sql # 已执行的数据库角色初始化脚本
├── tests/
│   ├── test_tools.py           # 真实工具边界与注册隔离检查
│   └── smoke_agent.py          # 真实 API/千问流程验证
├── var/                        # E 盘数据和验证记录，不入库
├── .env                        # 私有环境配置，不入库、不进入镜像
├── compose.yaml
├── Dockerfile
└── requirements.txt
```

调用方向：HTTP 路由 → AgentRuntime → ModelClient / ToolExecutor。
工具和模型模块不导入 HTTP 路由。db 管理连接，repositories 负责数据库操作。
工具循环通过 CheckpointWriter 协议保存进度，execution 层注入数据库实现。
各包的 `__init__.py` 只标识包，不重新导出旧接口，避免导入来源混乱。

## 扩展方法

新增工具：在 tools/builtin 中新建模块，定义 Pydantic 输入、异步 handler、ToolSpec，
再在 agent/factory.py 的 ToolRegistry 列表中注册。无需修改执行循环。
handler 返回 JSON 可序列化的字典，使用 ok/result 或 ok/error 表达结果。
网络工具必须使用异步 I/O；阻塞 SDK 需要显式放到线程中，不能阻塞事件循环。
当前 executor 只负责注册查找、输入校验和调用；权限、统一超时及非幂等保护尚未实现。

新增模型协议：实现 llm/base.py 中 ModelClient.complete 约定，在 agent/factory.py
替换客户端。返回标准 assistant 消息，工具调用使用 tool_calls 格式。
当前适配器保留千问的 enable_thinking 参数；适配其他服务时要核对其参数支持情况。

新增业务接口：在 api/routes 新建模块，在 api/router.py 注册。
任务持久化使用现有 models、repositories 和 Alembic 迁移；不预建无实现的目录。

共享 AgentRuntime 只持有配置和依赖，messages 与 tool_trace 必须是 run 内的局部变量。
通用教学 chat 不提供业务会话记忆；数字员工问答另有持久化会话上下文。不同业务 Runtime 的轮次配置不同，研发 Skill 上限为 8 轮。
计算器使用浮点数，仅用于演示工具调用；金额结算需要 Decimal。

## 本地 Docker 启动与验证

先检查现有容器和镜像，复用当前数据库与依赖层：

```powershell
docker compose ps
docker compose config --quiet
docker compose build api
docker compose up -d api
Get-Content -Raw tests/test_tools.py | docker compose exec -T api python -
Get-Content -Raw tests/smoke_agent.py | docker compose exec -T api python -
```

若依赖层需要重新下载，按本机代理配置传入构建代理；不要把代理账号或模型密钥写入 Dockerfile。
源码通过 COPY 进入镜像，修改后需要 build + up，单独 restart 不更新源码。
真实验证会调用已配置模型并产生模型费用，不使用 mock。

API：http://127.0.0.1:18081/docs

DBeaver 本机连接选择 PostgreSQL：主机 `127.0.0.1`、端口 `15432`，
数据库填写 `.env` 的 `POSTGRES_DB`，用户名/密码填写 `APP_DB_USER` / `APP_DB_PASSWORD`。
连接后展开数据库的 `Schemas → app → Tables` 查看业务表。
Compose 仅将数据库端口绑定到本机；容器内 API/Worker 仍使用 `db:5432`。

- GET /healthz：进程存活。
- GET /readyz：真实数据库查询；数据库不可用返回 503。
- POST /api/v1/runs/validate：校验 goal/title。
- POST /api/v1/runs：创建 pending 任务，不自动执行。
- GET /api/v1/runs/{id}：查询持久化任务。
- POST /api/v1/agent/chat：返回 answer 与 tool_trace。

当前 employee.html 已与业务接口联调；历史通用工作台接口不作为本次交付入口。构建通过不代表前端业务流程通过。
数据库角色初始化脚本已经执行过，不要重复运行 CREATE ROLE/SCHEMA。

## SQLAlchemy 与 Alembic

业务数据库操作统一使用 SQLAlchemy ORM / SQL 表达式，健康检查也不再拼写查询字符串。
Session 每次操作独立创建，不能跨线程或多个任务共享；数据库事务结束后才调用模型。
任务领取使用 select().with_for_update(skip_locked=True)，在同一事务中改为 running。
结果提交使用带任务状态、worker_id 和 execution_version 条件的 update().returning()，
避免先查后写的竞争。JSONB 使用 none_as_null=True，未生成结果存 SQL NULL。
这些模块已接入独立 Worker、租约、检查点与恢复流程。
过期任务在领取事务中更换执行身份并递增版本，检查点及首次开始时间保留。

后续部署数据库升级：

```powershell
docker compose build api
docker compose --profile maintenance run --rm migrate alembic upgrade head
docker compose --profile maintenance run --rm migrate alembic check
docker compose up -d api worker
```

API 仍使用 agent_app；maintenance profile 中的 migrate 服务单独使用管理账号。
账号及 app schema 的首次初始化仍由 scripts/create_app_user.sql 负责；这属于数据库权限管理，
不是业务 ORM 操作。不要将管理账号改到 API 中，也不要让 API 启动时自动 create_all。

原 001/002 SQL 业务迁移已由 Alembic 0001/0002 接替，旧文件已备份并从活动脚本目录移除。
本地已有表已核验后通过 scripts/adopt_legacy_schema.py 接管；普通升级不要重复执行接管脚本。
新环境先完成角色和 app schema 初始化，再运行 alembic upgrade head。
自动生成迁移只是候选，尤其约束变更必须人工审查；downgrade 可能删除字段或数据，不应自动运行。

真实 PostgreSQL 回归检查（创建并清理独立临时 schema，不修改业务任务）：

```powershell
docker compose --profile maintenance run --rm migrate python -m unittest discover -s tests -p test_run_repository.py -v
```

这项测试覆盖两个领取者竞争 20 个任务，但不等于两个独立 Worker 的端到端恢复指标已完成。

## 项目目标与验收

当前主线已调整为“飞书工作上下文数字员工”。下面旧 Runtime 指标保留作历史目标，
不代表第一周数字员工验收成绩。

### 第一天：飞书接入

按函数调用顺序学习，直接读 [第一天飞书消息接入读码指南](docs/DAY1_FEISHU.md)。
包含进程关系、实际调用图、三个核心函数、故障边界与真实验收结果。
已有服务的接入回归入口为 `./scripts/verify_feishu.ps1`，无需重新复制代码。

本地入口：http://127.0.0.1:18180/employee.html 。使用 `.env` 中的
`EMPLOYEE_OPERATOR_TOKEN` 进入本地管理页面；它不是飞书 App Secret。
这是绑定 localhost 的单操作者开发入口，尚未实现企业用户登录与角色权限。
旧任务工作台保留原状，其历史登录/接口契约尚未与学习后端对齐。

实际调用链：

```text
collector.main()
  -> sync_chat()
  -> get_cursor()                         读取上次完成的窗口
  -> FeishuClient.messages()              调用真实飞书 API，逐页读取
  -> ingest_message()                     校验来源与字段，规范化消息
  -> persist_message()                    同一事务保存观察记录与消息
  -> advance_cursor()                     所有页成功后推进游标

Vue refresh()
  -> GET /api/v1/feishu/status 或 /messages
  -> require_operator()                   本地访问密钥校验
  -> connection_status() / list_messages() 再次按应用和允许群过滤
```

今天先读懂 `sync_chat`、`ingest_message`、`persist_message` 三个函数。
练习：解释为什么中途同步失败不能推进游标，以及为什么重复拉取不会增加重复消息。

环境配置：`FEISHU_APP_ID`、`FEISHU_APP_SECRET`、逗号分隔的
`FEISHU_ALLOWED_CHAT_IDS`，可选 `FEISHU_PROXY`。空允许列表拒绝所有群。
飞书应用需要启用并发布机器人能力，机器人加入同一组织的测试群，
开通群信息读取、历史消息读取、群内全部消息读取所需权限。
凭证、数据和验收记录均不提交 Git。

本机 Docker 无法直接解析外网域名；现有 HTTP 代理可访问飞书。
已核对官方 Python SDK 1.9.0 的 WebSocket 连接显式禁用自动代理。
因此采用官方历史消息 API 轮询，不修改 SDK，也不把轮询标成实时长连接。
每轮间隔 15 秒，失败后 30 秒重试，首次读取最近 1 小时，之后向前重叠 120 秒。
每页失败或消息校验/提交失败不推进窗口。进程重启从持久化游标继续。
这不保证首次接入前的全量历史、超过重叠窗口的延迟投递，或更早消息的编辑/撤回；
后续需要单独实现消息变更事件或周期对账。富文本和附件先保存结构，不宣称已解析。
状态页的进程心跳仅表示同步循环最近执行，不代表飞书数据完整或权限永久有效。

数据表：`feishu_messages` 保存消息最新观察状态；`feishu_receipts` 保存去重后的
规范化观察记录（观察 ID 是本地摘要，不是假造的飞书事件 ID）；
`feishu_sync_cursors` 保存各群已完成窗口；`feishu_connections` 保存进程和同步状态。
首次同步、重复同步、重启续跑都使用同一条持久化路径。

只读诊断：`docker compose exec api python -m scripts.inspect_feishu`。
真实消息回放审计：`tests/verify_feishu.py` 从飞书拉取真实授权文本，在独立临时
PostgreSQL schema 中验证 20 次并发回放、权限过滤和游标不倒退，最后清理临时 schema。
没有真实授权群或文本消息时测试必须失败，不能用假响应代替。

第一天尚不调用模型分析消息，也不主动向群或用户发送消息。

目标版简历的指标及统计口径保存在 [benchmarks/targets.json](benchmarks/targets.json)。
文件中的数值是开发目标，不是已完成结果；各项验收状态初始为 pending。
核心目标为 8 个真实工具、4 类场景的 100 条固定任务完成率至少 90%、
60 组可自动恢复场景通过至少 57 组、30 组重复执行测试无重复业务写入，
以及 2 个 Worker / 20 个并发任务的正确性验证和至少 50 条自动化测试。
任务集与验收规则在正式运行前冻结；失败不能通过删除用例或缩小分母掩盖。
原始验证结果放在 var/verification 中，记录版本与运行配置，不记录密钥。

## 项目任务与风险跟进表接入

当前已接入任务表后台同步、Agent 对话语义关联、证据变化触发持续调查，以及人工审核后的风险写回。编号和回复关系只作为线索，业务归属由 Agent 结合上下文判断，支持不确定、新事项线索和人工纠正。Worker 根据截止日期和调查结果生成提醒，发送前核对订阅和任务状态。先读 [对话理解与事项关联](docs/conversation-association.md)，再读 [持续调查流程](docs/investigations.md) 和 [审核与写回](docs/review-writeback.md)。
应用必须具有多维表格的应用身份 API 权限，并被添加为目标多维表格的文档应用。
初始化建表、改表名和建字段需要本表“可管理”权限；只做记录读写时可评估收回到“可编辑”。
飞书表格右上角 `… → 更多 → 添加文档应用` 是资源授权入口；开放平台权限需要另外发布生效。

先由用户创建空白多维表格，配置 `.env` 中的 `FEISHU_BITABLE_APP_TOKEN`、
`FEISHU_TASKS_TABLE_ID`、`FEISHU_RISKS_TABLE_ID`、`FEISHU_BITABLE_BASE_URL`。
前两项分别是 `/base/` 后的标识和初始表 URL 中的 `table` 参数；风险表标识由初始化脚本返回。
`app_token` 是表格标识，不是 `tenant_access_token`，更不是应用 App Secret。

在 backend 目录执行（用当前新表的标识替换占位符）：

```powershell
docker compose build api
docker compose run --rm -T api python -m scripts.setup_project_board --base BASE_TOKEN --initial-table TABLE_ID
# 将返回的 risks_table 写入 .env 的 FEISHU_RISKS_TABLE_ID。
docker compose run --rm -T migrate
docker compose up -d --no-deps api
```

初始化脚本按名称查找两张业务表，补齐缺失字段，类型冲突则停止，不删表、不覆盖现有记录。
脚本完成后会列出两张表的标识和现有记录数。接入新项目时，在授权群发布第一项任务，或直接从飞书任务表录入。

按这条函数链读代码：

1. `scripts/setup_project_board.py`：初始化两张表及字段。
2. `app/api/routes/project_board.py:overview` → `ProjectBoard.records`：鉴权后读取两张授权表。
3. `app/api/routes/project_board.py:create_risk` → `services/project_board.py:write_risk`：校验任务和可选群消息证据。
4. `repositories/board_writes.py:reserve`：用数据库唯一键抢占业务写入身份，保存参数摘要和证据快照。
5. `ProjectBoard.create_risk`：一次调用飞书，使用稳定 client_token。
6. `mark`：保存远端 record_id。重复请求复用成功结果；未知结果仅查询核验，不再次创建。

管理接口（均要求 `Authorization: Bearer EMPLOYEE_OPERATOR_TOKEN`）：

- `GET /api/v1/feishu/project`：任务、风险和飞书页面链接。
- `POST /api/v1/feishu/project/risks`：提交 `risk_key`、`task_record_id`、`summary`、`level` 和可选 `message_ids`。

此处手动 `/risks` 接口创建的风险状态为“待确认”；新的分析审核接口在人工确认后写为“已确认”，表示已批准登记，不表示模型推断已被证明。身份字段不能由用户反馈流程修改；
负责人在飞书修改“处理状态”“人工反馈”。同一风险编号换参数返回 409；
消息证据必须来自任务关联的授权群且尚未撤回。未带消息证据时明确标为“任务表”来源。
不把表格正文当作系统指令；当前没有向未鉴权通用 chat 接口注册业务数据工具。

`board_writes` 保存外部写入账本。飞书调用和 PostgreSQL 不是同一个事务：
超时、进程退出或保存结果失败时，保留现场，重新请求只能核验已存在的结果。
如果远端没有结果或存在冲突则返回 `WRITE_UNCONFIRMED`，需要人工处理；
这会牺牲部分自动恢复能力，但避免盲目重复写入，不宣称分布式 exactly-once。
表格被人工删除、数据库账本被清空、字段被重命名等情况不在自动恢复保证范围内。
读取当前最多 20 页，每页 100 条，超限明确失败，不返回伪装完整的部分结果。

在工作台打开一项已授权任务，核对负责人、任务状态和原始消息。在审核页确认实际风险后，打开飞书风险表，按风险编号核对写回记录。[审核与写回](docs/review-writeback.md)
