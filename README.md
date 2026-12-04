# Agent Runtime Workbench

以 Python、FastAPI、SQLAlchemy、PostgreSQL 和 Vue 构建的 Agent 执行平台学习项目。
当前重点是原生 Tool Calling 执行循环，以及后台任务执行的可靠性。

## 当前能力

- OpenAI 兼容接口接入千问模型，支持多轮工具调用与步骤记录。
- 三个真实工具：计算、文本统计、文件关键词检索。
- 任务创建、查询和 PostgreSQL 持久化。
- 独立 Worker 原子领取任务、执行版本校验、条件结果提交。
- 60 秒任务租约、15 秒心跳、过期续租和结果提交拦截。
- Alembic 数据库迁移、健康检查及真实数据库测试。
- 保留 Vue 前端源码；其旧接口契约尚未与当前学习后端完成联调。

检查点恢复、自动接管、工具写入幂等、用户隔离和 CI/CD 是后续目标，尚未完成。
`backend/benchmarks/targets.json` 记录验收目标，不代表已达到的指标。

## 代码阅读路线

```text
POST /api/v1/runs
  → repositories/runs.py：创建 pending 任务
  → worker.py：后台轮询
  → repositories/run_execution.py：原子领取
  → worker_heartbeat.py：并行运行 Agent 和心跳
  → agent/runtime.py：模型 → 工具 → 模型
  → repositories/run_execution.py：校验租约并保存结果
GET /api/v1/runs/{id}
```

`POST /api/v1/agent/chat` 是直接执行路径，不经过后台任务队列。

## 本地配置与部署

本地服务使用 Docker Compose。后端目录为 `backend/`，默认 API 地址为
`http://127.0.0.1:18081`，接口文档为 `/docs`。

1. 将 `backend/.env.example` 复制为 `backend/.env`，填写独立的数据库密码和模型配置。
2. 首次部署须初始化数据库应用账号和 schema；相关脚本为
   `backend/scripts/create_app_user.sql`，应用账号密码须与 `.env` 一致。
3. 构建后端镜像，以管理账号执行 Alembic 迁移，再启动 API 和 Worker。
   现有环境升级前先停止旧 Worker，确认没有未处理的 running 任务。
4. 文件检索读取 `backend/var/knowledge` 中自行放入的 Markdown 或文本文件。

详细配置与学习记录见 [backend/README.md](backend/README.md)。
Vue 源码见 [frontend/](frontend/)，其历史说明与接口契约不代表当前后端能力。
根目录旧 `run.py` 依赖已移除的历史模块，不作为当前项目入口上传。

## 验证

在后端目录使用已构建的镜像：

```sh
docker compose exec -T api python -m unittest discover -s tests -p test_tools.py -v
docker compose --profile maintenance run --rm -T migrate python -m unittest discover -s tests -p test_run_repository.py -v
```

数据库测试使用独立临时 schema。`tests/verify_worker_lease.py` 是真实模型验收及故障注入脚本，
会创建任务并对专用测试任务注入租约过期；它不是无副作用的健康检查。

当前已验证正常执行、心跳续租、过期提交拒绝及行锁等待期间租约过期边界。
租约丢失不会自动重新执行任务；取消本地协程也不能撤销已发生的外部操作。

密钥、数据库文件、虚拟环境、依赖、日志、验证数据和需求附件不进入仓库。
