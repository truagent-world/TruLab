# 本机运行后端

在项目根目录启动：

```sh
python3 -m maslab.web --port 8766
```

打开 `http://localhost:8766/quick-start.html`，选择 Open Library、选择任务，在第四步输入 DeepSeek API Key 后启动。当前支持项目现有 DeepSeek dsh 适配器，不支持任意模型 API 地址。不要再使用仅提供静态文件的 8765 服务。

## 已实现

- `GET /api/health`：检查 dsh、zstd、Raft 配置、隔离助手和 Raft 端口。
- `POST /api/runs`：接收 manifest、api_key、duration，校验可信模板后创建独立 worker。
- `GET /api/runs`：最近 20 次网页运行。
- `GET /api/runs/:id`：状态、任务、Agents、最近 200 条控制器事件；页面每 1.5 秒刷新。
- `POST /api/runs/:id/stop`：请求 worker 停止并清理运行进程。
- `GET /api/runs/:id/artifacts`：可下载的 output 文件列表。
- `/runs/:id/view/`：嵌入现有 trace_viewer；支持新窗口和 JSON 下载。

所有 POST 带 `X-Quickstart-Request: 1`，服务只监听 127.0.0.1，并检查 Host/Origin，不开放 CORS。它是单用户本机开发服务，不能直接部署到公网作为多租户平台。

## 数据与凭据

配置版本位于 `state/web-runs/<id>/scenario`，运行位于 `runs/<id>`。只复制服务端安装的 Open Library world/handler、数据库、资料与状态机；不执行上传的 handler。当前要求保留原有 Group、Agent、Channel 名称和顺序，可修改职责、权限、共享说明、任务、事件和产物描述。自定义环境上传尚未接入；新增文件事件缺少源文件时会由服务端校验拒绝。

Key 在请求体传入，通过 stdin 交给 worker，不放入命令行、localStorage 或持久化 Key 配置。沿用运行环境的临时受保护凭据文件，输入框在启动请求成功后清空。worker 不允许在 HTTP 后台交互索取管理员密码；环境管理员权限需要先在终端完成配置。

## 运行与 Trace

worker 使用现有 RunController、initialize 和调度循环。任务全部进入 terminal 才显示 completed；到达时限或静默退出但仍有未完成任务时显示 incomplete。每次最多一个网页运行；重启 Web 服务不自动恢复模型执行，失去 worker 的活动记录显示失败。

结束后调用现有 export_snapshot 合并 Trace。原生日志权限不足时，现有导出器会标注 partial，查看器保留这些警告。网页提供任务状态、Agent 筛选、事件选择及 JSON 详情；完整交互图使用原 trace_viewer，没有模拟模型内部激活图。交付下载限运行 output 目录，排除符号链接，单文件上限 20 MiB。

## 环境准备

沿用项目根 README 的 Raft/dsh/隔离运行环境安装流程。当前控制器的 Raft 地址为 localhost:13055，配置位于 ~/code/raft-source/.dev-env-maslab.json。缺失检查项会在运行页列出。

验证：`python3 -m unittest discover -s tests -p test_web.py -v`、`node --test tests/test_builder.mjs`。完整真实模型运行还需要本机环境就绪和用户输入有效 Key；没有用模拟结果代替真实运行。

## 首次配置隔离助手

停止旧网页服务后，在项目根目录执行 `python3 -m maslab.web --setup --port 8767`。命令在终端读取管理员密码（不回显），安装或更新 root 所有的助手并移除旧 sudoers 配置。沿用项目现有凭据机制，密码保存在 `state/admin-password`，权限为 0600，由 askpass 供隔离运行使用。不要在聊天或网页 API Key 输入框填写管理员密码。

Raft 使用容器依赖时，先运行 `colima start`，再到 `~/code/raft-source` 执行 `./raftdev start maslab`。完成后在网页点击检查环境。
