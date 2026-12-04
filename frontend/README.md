# Agent Workbench 前端

中文工作台，使用 Vue 3 Composition API、单文件组件和 Vite 构建。视觉参考本地 QwenPaw 的炭黑背景、暖橙强调、紧凑侧栏和目标输入区，采用独立标识、布局及业务文案。

包含登录/注册、目标输入首页、任务空间、执行详情（节点/事件/结果/补充信息）、审批中心、工具目录、服务连接。首页只要求自然语言目标，不强制选择项目或日期；任务名称可选。真实调用 /api/v1，不提供演示任务或 mock 数据。任务建议卡片只填充可编辑目标，不制造任务记录。

## 启动（Docker）

首次使用 Node.js 24 与 npm 安装并构建，然后启动 Docker。依赖已存在且 package-lock.json 未变化时，只需构建：

```powershell
npm ci
npm run build
docker compose -p agent-workbench-ui up -d
```

打开 http://127.0.0.1:18180/#/new 。复用本机 nginx:stable-alpine 镜像，只读挂载 dist 构建产物，端口仅绑定本机。现有 Python Runtime 不会被修改或自动执行。也提供多阶段 Dockerfile，可生成包含构建产物的发布镜像。

当前机器缺少 npm 命令，本次从已有官方 Node Docker 镜像提取 npm 到 .tooling/npm，使用系统代理安装依赖。可用 `node .tooling/npm/bin/npm-cli.js run build` 重建；临时工具与下载缓存都在 E 盘且被 .gitignore 排除。不要将本机代理地址写入版本库。

默认后端地址 host.docker.internal:18081。调整上游后重建容器：

```powershell
$env:AGENT_API_UPSTREAM = 'host.docker.internal:18081'
docker compose -p agent-workbench-ui up -d --force-recreate
```

后端应在 Docker 内部署，映射上述端口，或使用专用共享网络。不能将凭证写入前端。后端未启动时网关返回真实 503，界面保留空状态且统计显示“—”。

## 文件与职责

- index.html / src/main.js：Vite 入口与 Vue 挂载。
- src/App.vue：工作台布局、路由、侧栏和连接状态。
- src/views/：首页、任务、详情、审批、工具、连接六个 Vue 页面。
- src/components/：图标、错误、空状态、状态标签。
- src/composables/useResource.js：数据读取、取消和过期响应防护。
- src/theme.css：统一主题与响应式布局。
- api.js：统一请求、超时、错误和接口方法。
- contracts/openapi.json：由真实 FastAPI 导出的 15 个操作，含独立进程存活接口。
- contracts/BACKEND.md：后端实现和联调约束。
- compose.yaml / nginx.conf.template：本地 Docker 和同源代理。

## 验证

```powershell
node --check api.js
node scripts/check-contract.mjs
npm run build
node --test tests/live.test.mjs
```

live.test.mjs 调用实际 Docker 服务，验收静态资源、数据库与执行器在线状态、未登录 401 和未知路径 404，共 5 项；task-input.test.mjs 有 3 项通用目标输入检查。完整任务执行、审批和恢复另见 ../backend/reports/BUSINESS-VERIFICATION.md。

后端 0.3.0 已接入真实会话、千问规划、五个工具和审批执行器。尚未接入 GitLab、飞书、MCP、并行 DAG 和多角色协作。页面区分未连接、空数据、权限拒绝、任务失败和未知写入结果。活动任务每 5 秒刷新，隐藏页面或展开节点数据时暂停。报告作为文本展示并支持 Markdown 下载，外部内容不会作为 HTML 执行。

未完成的写请求与前端幂等键仅在当前页面内存中保留；刷新或关闭前先查询真实任务状态。后端幂等回执已持久化，登录通过 Cookie 会话恢复，业务 401 会返回登录页并清除内存草稿。
