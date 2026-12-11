# 本机运行后端

在项目根目录启动：

```sh
python3 -m maslab.web --port 8766
```

打开 `http://localhost:8766/` 进入 TruAgent 首页，或打开 `http://localhost:8766/quick-start.html`，选择 Open Library、选择任务，在第五步 Run 选择 harness（Pi / dsh）、模型服务商并输入 API Key 后启动。Pi 的模型名称使用下拉菜单，选项随服务商切换；dsh 沿用 DeepSeek 默认 profile。无需手写 runtime JSON；当前不支持自定义模型 API 地址。普通 `python3 -m http.server` 不提供环境检查或运行接口。

## 与当前后端保持一致

服务调用本仓库 `maslab.engine`、`maslab.scenario`、`maslab.observability`，不依赖旧项目的 `maslab.app` 或 `maslab.analysis`。
`/builder/presets/openlibrary/` 直接提供当前 `scenarios/openlibrary_sampled/` 的清单和资源。
静态发布前执行 `python3 tools/build_frontend.py` 更新打包预设；不要手动维护另一套 world 权限、handler 或任务状态机。
提交运行时仍使用服务端安装的 world 与 task_machine 定义；网页可编辑角色说明、任务、Channel 权限和交付说明，最终由当前场景加载器校验。Task 使用 `eligible`，不支持旧的静态 `assignee`。

创建 Run 时，以现有 Raft 创建接口为准。后端自带的非共享私有频道按 ID 记录在 `backend_channels`，与场景 `channels` 分开；它们不会被调度、复制到 Agent 工作区或加入场景 Trace。恢复未初始化的 Run 时核对初始频道记录，拒绝静默接管新增对象。额外 Agent、共享频道及已有任务仍阻止初始化，并返回固定的可读错误。此适配不修改 Raft 的数据库或自动引导策略，也不保证后端后来启动的自动 Agent 不会影响实验。

## 已实现

- `GET /api/health?harness=pi`（或 dsh）：按所选 harness 检查依赖、Raft 配置、隔离助手、端口及实际 Raft 登录/空间列表接口，返回 runtime_options 和 workspace_note。Pi 不要求 dsh/zstd。
- `POST /api/runs`：接收 manifest、api_key、duration 和 runtime，校验可信模板后创建独立 worker。
- `GET /api/runs`：最近 20 次网页运行。
- `GET /api/runs/:id`：状态、任务、Agents、最近 200 条控制器事件；页面每 1.5 秒刷新。
- `POST /api/runs/:id/stop`：请求 worker 停止并清理运行进程。
- `GET /api/runs/:id/artifacts`：Agent 写入的受控文档、已提交的工作区产物及历史 Run 的 output 文件。
- `/runs/:id/view/`：嵌入统一 viewer；支持新窗口和 JSON 下载。

`runtime` 是不含密钥的 `{ "harness": "pi", "provider": "google", "model": "gemini-2.5-flash" }`。省略时兼容旧 dsh 请求。仅允许 Pi/dsh 与内置服务商，不接受命令、环境变量和任意 runtime 配置。服务以 `--agent-runtimes` 启动时进入固定绑定模式，前端显示操作者绑定并隐藏选择器，后端拒绝网页覆盖。

所有 POST 带 `X-Quickstart-Request: 1`，服务只监听 127.0.0.1，并检查 Host/Origin，不开放 CORS。它是单用户本机开发服务，不能直接部署到公网作为多租户平台。

## 数据与凭据

配置版本位于 `state/web-runs/<id>/scenario`，运行位于 `runs/<id>`。只复制服务端安装的 Open Library world/handler、数据库、资料与状态机；不执行上传的 handler。当前要求保留原有 Agent、Channel 名称和顺序，Group 从 Agent 声明推导，可修改职责、权限、共享说明、任务、事件和产物描述。自定义环境上传尚未接入；新增文件事件缺少源文件时会由服务端校验拒绝。

Key 在请求体传入，通过 stdin 交给 worker，不放入命令行、localStorage 或持久化 Key 配置。沿用运行环境的临时受保护凭据文件，输入框在启动请求成功后清空。worker 不允许在 HTTP 后台交互索取管理员密码；环境管理员权限需要先在终端完成配置。

## 运行与 Trace

worker 使用现有 RunController、initialize 和调度循环。任务全部进入 terminal 才显示 completed；到达时限或静默退出但仍有未完成任务时显示 incomplete。每次最多一个网页运行；重启 Web 服务不自动恢复模型执行，失去 worker 的活动记录显示失败。

结束后调用现有 export_snapshot 合并 Trace。原生日志权限不足时，现有导出器会标注 partial，查看器保留这些警告。网页提供任务状态、Agent 筛选、事件选择及 JSON 详情；完整交互图使用统一 viewer，没有模拟模型内部激活图。交付下载使用当前 Run 的文档与工作区产物索引，并兼容历史 output 目录，排除符号链接，单文件上限 20 MiB。

## 环境准备

沿用项目根 README 的 Raft/dsh/隔离运行环境安装流程。当前控制器的 Raft 地址为 localhost:13055，配置位于 ~/code/raft-source/.dev-env-maslab.json。缺失检查项会在运行页列出。

验证：`python3 -m unittest discover -s tests -p test_web.py -v`、`node tests/test_frontend_contract.mjs`。契约测试将网页生成的配置交给当前场景加载器校验，并检查静态预设与后端一致。完整真实模型运行还需要本机环境就绪和用户输入有效 Key；没有用模拟结果代替真实运行。

## 首次配置隔离助手

停止旧网页服务后，在项目根目录执行 `python3 -m maslab.web --setup --port 8767`。命令在终端读取管理员密码（不回显），安装或更新 root 所有的助手并移除旧 sudoers 配置。沿用项目现有凭据机制，密码保存在 `state/admin-password`，权限为 0600，由 askpass 供隔离运行使用。不要在聊天或网页 API Key 输入框填写管理员密码。

Raft 使用容器依赖时，先运行 `colima start`，再到 `~/code/raft-source` 执行 `./raftdev start maslab`。完成后在网页点击检查环境。
