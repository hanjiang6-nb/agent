# CI/CD 与本地部署

## 本机验证 CI

在仓库根目录 PowerShell 执行：

```powershell
$env:CI_DATABASE_PASSWORD = [guid]::NewGuid().ToString('N')
docker compose -p agent-engineering-ci -f ci/compose.yaml up --abort-on-container-exit --exit-code-from check
docker compose -p agent-engineering-ci -f ci/compose.yaml down
```

CI 数据库用独立网络和临时内存存储，没有对外端口，不操作业务库。JUnit 报告输出到 `backend/var/ci/backend.xml`。核心 CI 不调用模型、不需要飞书凭证；真实飞书/模型业务验收是额外的受控集成验证，不用伪造响应代替。

## 正常升级

先检查现有镜像、容器和数据目录。当前后端使用本地已缓存依赖，前端使用既有构建缓存：

```powershell
cd ./backend
docker compose ps
docker build --build-context wheels=./var/wheels --build-arg DEPENDENCY_STAGE=offline-dependencies -t agent-workbench-learning-api .
cd ../frontend
docker build -t agent-workbench-learning-frontend .
cd ..
& ./.venv/Scripts/python.exe scripts/deploy_local.py --root . --backend-image agent-workbench-learning-api --frontend-image agent-workbench-learning-frontend
```

部署脚本用于升级已初始化的本地 Docker 环境。先记录实际运行镜像 ID，停止并等待 Worker，备份数据库，使用管理账号执行迁移，替换服务，再通过本机前端代理读取飞书项目助理接口。Worker 数量沿用当前配置。

部署与回退共用同一组只读检查。脚本先访问后端 `/readyz`、`/healthz`，再使用管理者身份通过前端代理访问 `/api/v1/feishu/status` 和 `/api/v1/feishu/messages?limit=1`，检查响应结构和消息所属群是否在授权范围，最后读取工作台 HTML 及其静态资源。允许列表为空时消息总数应为零，授权群暂时没有消息也可以通过。报告只记录授权群数量、可见消息数和采集进程心跳状态，不记录群 ID 或消息正文。

以上检查验证本地存储、鉴权接口、前端代理及应用资源可用。飞书事件投递、任务分派、表格写回和页面交互仍须分别核对实际业务记录。旧部署报告保留当时执行的验证项。

记录在 `backend/var/deployments/<UTC时间>/report.json`，备份在同目录。API 与 Worker 使用应用数据库账号，迁移使用管理账号。

自动回退仅恢复原镜像，不自动 downgrade 或覆盖数据库。迁移必须向后兼容；不兼容迁移需要另行安排维护窗口。真正恢复数据库之前必须停止所有写入者，包括 API、采集器和同步服务，并确认备份后数据损失范围。当前正常升级的备份使用 PostgreSQL 一致性快照，不代表做过恢复演练。

## 接入 GitLab 时

1. 在确定的项目仓库提交源码；不要提交 `.env`、`var/`、数据、需求附件或本地凭证。
2. 配置掩码变量 `CI_DATABASE_PASSWORD`。容器镜像仓库须启用，使用 GitLab 提供的短期 Registry 身份，不把个人密码写入脚本。
3. 构建 Runner 需要支持 Docker-in-Docker 及 TLS。前端 Node 24，后端 Python 3.13，PostgreSQL 17。
4. 部署作业只允许专用、受保护的 Linux shell Runner 执行，标签 `agent-local-deploy`，配置 `AGENT_DEPLOY_ROOT` 指向已初始化的本地演示目录；该 Runner 不能接受不可信合并请求。
5. 默认分支部署为手动动作，并用 `resource_group` 防止两个发布并发修改同一环境。镜像使用提交 SHA 标签。

GitLab 官方语法：[CI/CD YAML](https://docs.gitlab.com/ci/yaml/)。需要在目标项目中做 CI Lint 并实际执行，才能确认该实例和 Runner 的兼容性。
