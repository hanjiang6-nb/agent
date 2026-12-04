# Agent Workbench 后端

当前实现：请求校验、健康检查、真实千问问答、工具循环及轮次记录、任务创建与查询持久化。
任务存取已采用 SQLAlchemy ORM，并实现原子领取与条件结果提交模块。
独立 Worker、60 秒任务租约、15 秒心跳及过期提交拦截已实现。
检查点恢复、登录授权、审批、流式事件、多智能体和 CI/CD 尚未实现。

## 目录与职责

```text
backend/
├── app/
│   ├── main.py                  # 创建 FastAPI 应用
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
│   │   └── errors.py           # 模型和执行流程的错误
│   ├── models/run.py           # SQLAlchemy 任务模型
│   ├── repositories/
│   │   ├── runs.py             # ORM 创建与查询
│   │   └── run_execution.py    # 原子领取、版本校验与结果提交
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
工具和模型模块不导入 HTTP 路由。数据库访问放在 db 中，当前工具循环不写数据库。
各包的 `__init__.py` 只标识包，不重新导出旧接口，避免导入来源混乱。

## 扩展方法

新增工具：在 tools/builtin 中新建模块，定义 Pydantic 输入、异步 handler、ToolSpec，
再在 agent/factory.py 的 ToolRegistry 列表中注册。无需修改执行循环。
handler 返回 JSON 可序列化的字典，使用 ok/result 或 ok/error 表达结果。
网络工具必须使用异步 I/O；阻塞 SDK 需要显式放到线程中，不能阻塞事件循环。
当前 executor 只负责注册查找、输入校验和调用；权限、统一超时及非幂等保护尚未实现。

新增模型协议：实现 llm/base.py 中 ModelClient.complete 约定，在 dependencies.py
替换客户端。返回标准 assistant 消息，工具调用使用 tool_calls 格式。
当前适配器保留千问的 enable_thinking 参数；适配其他服务时要核对其参数支持情况。

新增业务接口：在 api/routes 新建模块，在 api/router.py 注册。
以后开发任务持久化时，再增加任务服务、数据库模型和迁移；不预建无实现的目录。

共享 AgentRuntime 只持有配置和依赖，messages 与 tool_trace 必须是 run 内的局部变量。
当前没有跨请求记忆，也没有流式事件。轮数上限为 5，每轮最多 4 个工具请求。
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

- GET /healthz：进程存活。
- GET /readyz：真实数据库查询；数据库不可用返回 503。
- POST /api/v1/runs/validate：校验 goal/title。
- POST /api/v1/runs：创建 pending 任务，不自动执行。
- GET /api/v1/runs/{id}：查询持久化任务。
- POST /api/v1/agent/chat：返回 answer 与 tool_trace。

前端尚未联调该学习版后端，构建通过不代表前端业务流程通过。
数据库角色初始化脚本已经执行过，不要重复运行 CREATE ROLE/SCHEMA。

## SQLAlchemy 与 Alembic

业务数据库操作统一使用 SQLAlchemy ORM / SQL 表达式，健康检查也不再拼写查询字符串。
Session 每次操作独立创建，不能跨线程或多个任务共享；数据库事务结束后才调用模型。
任务领取使用 select().with_for_update(skip_locked=True)，在同一事务中改为 running。
结果提交使用带任务状态、worker_id 和 execution_version 条件的 update().returning()，
避免先查后写的竞争。JSONB 使用 none_as_null=True，未生成结果存 SQL NULL。
当前仅实现领取和条件提交模块，尚未接入 Worker 进程、租约、检查点与恢复。

后续部署数据库升级：

```powershell
docker compose build api
docker compose --profile maintenance run --rm migrate alembic upgrade head
docker compose --profile maintenance run --rm migrate alembic check
docker compose up -d api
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

目标版简历的指标及统计口径保存在 [benchmarks/targets.json](benchmarks/targets.json)。
文件中的数值是开发目标，不是已完成结果；各项验收状态初始为 pending。
核心目标为 8 个真实工具、4 类场景的 100 条固定任务完成率至少 90%、
60 组可自动恢复场景通过至少 57 组、30 组重复执行测试无重复业务写入，
以及 2 个 Worker / 20 个并发任务的正确性验证和至少 50 条自动化测试。
任务集与验收规则在正式运行前冻结；失败不能通过删除用例或缩小分母掩盖。
原始验证结果放在 var/verification 中，记录版本与运行配置，不记录密钥。
