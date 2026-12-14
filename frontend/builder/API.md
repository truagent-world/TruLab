# 本机运行后端

在项目根目录启动本机预览服务。

```sh
python3 -m trulab.web --port 8766
```

运行自带 L2 领域处理器 `WorldHandler` 的自定义场景时，启动服务的操作者需显式启用 `--allow-custom-handler`。

```sh
python3 -m trulab.web --port 8766 --allow-custom-handler
```

打开 `http://localhost:8766/` 进入 TruLab 首页，或打开 `http://localhost:8766/quick-start.html`。普通 `python3 -m http.server` 只能预览静态页面并在浏览器本地解析 Custom Code，不提供环境检查、服务端 Custom Code 校验或运行接口。

## Quick Start 五步构建器

Quick Start 按 **Scenario → Agents → World → Tasks → Run** 五步组织实验。

- 基本配置围绕 Agent（执行主体）、World（受控世界）和 Task（任务）三类正交原语展开。分组、数据库规则、文件集合、Git 分支、只读外部挂载、协作频道和定时事件可按需配置。
- 连接本机后端时，构建器从 `GET /api/scenarios` 读取目录，展示 Open Library、Retail Operations、Scientific Research 和本地保存的场景（Scenario）及场景变体（Case）。仓库中的 `cooperbench` 和 `scenario_template` 可从 CLI 使用。
- 离线预览仅内置 Open Library。点击 **Create Custom Scenario** 可以新建空白场景。

### Custom Code

Quick Start 用一个可选的 `.py` 文件编辑 L1 声明式规则与 L2 领域处理器。

1. 在 `#custom-code-dialog` 对话框点击 `Download Current .py`，浏览器会用 `buildCurrentCustomCodePy(draft, uploads)` 把当前场景的完整非 UI `OVERRIDES` 和现有 `WorldHandler` 源码重建为 `scenario_custom_code.py`，可直接在此状态上继续编辑。空场景仍可请求 `GET /api/custom-code/template?title=<scenario title>` 获取带注释的空白模板。
2. 在本地编辑器修改该文件，再通过 `Upload .py File` 上传；前端调用 `POST /api/custom-code/parse` 做无副作用的解析，返回 `overrides`、`has_handler`、`handler_class`、`override_keys` 与结构化 `handler_summary`。
3. L1 `OVERRIDES` 使用 `ast.literal_eval` 读取，永不执行代码，并按 key 合并进 `scenario.json`。纯 L1 文件只留下合并后的 `scenario.json`，不会把未引用的 `world/handler.py` 打进 ZIP。
4. L2 `WorldHandler` 子类会打包为 `world/handler.py`，并在 `scenario.json` 写入 `config.world.handler = "world/handler.py"`。它只在服务以 `--allow-custom-handler` 启动时才会通过校验并执行；否则 `POST /api/runs` 返回 400 与固定的 `CUSTOM_HANDLER_DISABLED` 错误。
5. 无冲突时直接合并。有冲突时，**Confirm Custom Code merge** 会列出待替换或删除的字段。选择 **Apply & Merge** 应用本次上传，选择 **Cancel** 保留原草稿。`world` 与 `task_templates` 递归合并，嵌套的 `None` 删除对应条目，其余字段按节替换。
6. 合并后，表单可以表达的 L1 字段会回填到可编辑控件。后续表单修改直接更新同一份配置。其他规则可在 **Defined in Code** 或 **Rules** 中查看。点击 **Code** 可重新下载当前配置中的扩展规则与处理器。

## 与当前后端保持一致

服务直接调用本仓库 `trulab.engine`、`trulab.scenario`、`trulab.observability`。
`/builder/presets/openlibrary/` 直接提供当前 `scenarios/openlibrary_sampled/` 的清单和资源。静态发布前执行 `python3 tools/build_frontend.py` 刷新打包预设；不要手动维护另一套 world 权限、handler 或任务状态机。

未修改世界配置的 Open Library 预设可提交场景清单和可选的替换数据库。修改世界配置后，前端会像其他场景和 Case 一样提交完整 ZIP。两条路径共用同一个场景加载器。

## API

所有 POST 请求带 `X-Quickstart-Request: 1`（`POST /api/custom-code/parse` 除外，它无副作用），服务只监听 127.0.0.1 并检查 Host/Origin，不开放 CORS。

- `GET /api/health?harness=pi`（或 `dsh`）：检查依赖、Raft 配置与登录、沙盒 helper、本地管理员授权和所选 harness；返回 `runtime_options`、`workspace_note`、`ready`、`checks`，以及 `capabilities`：
  - `database_upload`：始终为 `true`。
  - `custom_scenarios`：始终为 `true`，表示支持 `package_zip_base64` 完整场景包。
  - `custom_handler`：仅在服务以 `--allow-custom-handler` 启动时为 `true`。
  - `custom_code`：始终为 `true`，表示支持 `.py` Custom Code 与相关端点。
- `GET /api/custom-code/template?title=<title>`：返回 `text/x-python` 模板附件 `scenario_custom_code.py`；模板只包含注释与空的 `OVERRIDES = {}`。
- `POST /api/custom-code/parse`：请求体 `{"source": "<python>"}`；成功返回 `{"ok": true, "overrides": {...}, "has_handler": bool, "handler_class": str|null, "override_keys": [...], "handler_summary": {...}|null}`，其中 `handler_summary` 为 `{class_name, actions, queries, guards, invariants}`；语法、未知 key、非字面量或重复 handler 会返回 400。
- `POST /api/runs`：支持两种互斥载荷。
  - Open Library：`manifest` + 可选 `database`（base64），服务端只做受控编辑与固定交付集合校验。
  - 自定义场景 / 任意 Custom Code：`package_zip_base64`（完整 ZIP，含 `scenario.json`、`world/` 资源、`events/` payload 与可选的 `world/handler.py`）。此时 `manifest` 与 `database` 不参与构建。
  - 两种载荷都需要 `api_key`、`duration`（60–3600 秒）与可选 `runtime = {"harness": "pi", "provider": "google", "model": "gemini-2.5-flash"}`。
- `GET /api/runs?scenario=<scenario>`：Run 列表，按 `updated_at` 从新到旧；可选 `scenario` 过滤 `GET /api/runs?scenario=<scenario>/<case>` 形式的当前 Scenario 或 Case。每项包含 `run_id`、`status`、`scenario`、`task_summary`、`size_bytes`、`updated_at`、`worker_active` 与 `files`。
- `GET /api/runs/:id`：状态、任务、Agents、最近 200 条控制器事件、`chat_url`、`trace_url`、`trace_json_url`、`task_summary` 与 `worker_active`；页面每 1.5 秒刷新。
- Run 列表与详情的 `usage` 返回最新用量快照，尚未生成时可能为空。字段与下载文件 `usage.json` 一致，见 [Token 统计口径](../../docs/guide/usage.md)。
- `POST /api/runs/:id/stop`：请求 worker 停止并清理运行进程。
- `DELETE /api/runs/:id`：删除整个 Run bundle（`runs/<id>` 与 `state/web-runs/<run_id>`），需要 `X-Quickstart-Request: 1`；worker 仍活动时返回 409。`GET /api/runs/:id/artifacts` 返回可下载文件索引（`artifacts/chat.html`、`artifacts/trace.html`、`files/...`、`report.md`、`usage.json`、`trace/merged.json`、`events.jsonl`、`state.json`）；`GET /api/runs/:id/artifact?path=...` 下载单个文件。
- `GET /runs/:id/chat.html`：独立的 Chat 页面（频道、消息、任务活动），首次访问时按 `state.json` 与事件日志生成。
- `GET /runs/:id/trace.html`：独立 Trace HTML 页；`GET /runs/:id/trace.json` 提供同一 Trace 的 JSON。
- `/runs/:id/view/`：嵌入统一 viewer；支持新窗口和 JSON 下载。

## Scenario 与 Case Web API

Scenario 是 `scenarios/<name>/` 下的完整 v3 包；Case 是 `scenarios/<scenario>/cases/<case>/` 下的完整包。两者的地址都是 `<scenario>` 或 `<scenario>/<case>`。

- `GET /api/scenarios`：返回 `{"scenarios": [...]}`，每项含 `name`、`id`、`title`、`description`、`version`、`agents_count`、`tasks_count`、`has_handler` 与 `cases` 数组；`cases` 每项含 `name`、`parent`、`ref`、`id`、`title`、`description`、`agents_count`、`tasks_count`、`has_handler`。目录不可用时返回 404。
- `GET /api/scenarios/<scenario>`：返回 Scenario bundle，字段为 `kind`、`scenario`、`case`（null）、`ref`、`manifest`、`files`（包内相对路径，不含 `cases/`）、`handler_summary`。
- `GET /api/scenarios/<scenario>/cases/<case>`：返回 Case bundle，`kind` 为 `case`，`case` 与 `ref` 指向该 Case。
- `GET /api/scenarios/<scenario>/files/<path>` 与 `GET /api/scenarios/<scenario>/cases/<case>/files/<path>`：下载包内资源；拒绝路径穿越、`cases/` 子目录与符号链接。
- `POST /api/scenarios/save`：请求体 `{"target_kind": "scenario"|"case", "scenario_name": "...", "case_name": "...", "overwrite": false, "editing_origin": {"kind": "scenario"|"case", "scenario": "...", "case": "..."} | null, "package_zip_base64": "..."}`，需要 `X-Quickstart-Request: 1`。`editing_origin` 指向当前打开的 Scenario/Case 时允许覆盖同一目标；其余同名目标返回 409。保存成功返回 `{"ok": true, "kind", "name", "ref", "path", "content_fingerprint", "warnings": [...]}`。Case 保存到 `scenarios/<scenario>/cases/<case>`；内容指纹与父 Scenario 或同级 Case 相同的只返回 `DUPLICATE_PARENT_CONTENT` / `DUPLICATE_CASE_CONTENT` 警告，不阻止保存。
- `POST /api/runs` 的 `scenario_ref` 可选，取值为 `<scenario>` 或 `<scenario>/<case>`；持久化到 `state/web-runs/<run_id>/status.json` 与 Run 的 `state.json`，并用于 `GET /api/runs?scenario=` 过滤与 `runs list|show`。

CLI 用 `trulab scenario` 管理场景，用 `trulab scenario case` 管理变体。`trulab runs list --scenario` 可按场景或变体筛选，`trulab runs show` 和 `trulab runs delete` 接受 Run ID。示例见[快速开始](../../README.md)。

`runtime` 不含密钥。仅允许 Pi/dsh 与内置服务商，不接受命令、环境变量和任意 runtime 配置。服务以 `--agent-runtimes` 启动时进入固定绑定模式，前端显示操作者绑定并隐藏选择器，后端拒绝网页覆盖。

## 场景包与安全边界

- ZIP 仅在内存中校验后解包到 `state/web-runs/<run_id>/scenario`，拒绝路径穿越、绝对路径、隐藏文件、符号链接、特殊文件、重复路径与超出 500 个条目/50 MiB 的包。
- 场景包必须含根级 `scenario.json`；解包后先应用 Custom Code，再调用 `load_template` 完整校验，失败则删除整个 job 目录并返回 400。
- L1 数据库可以只声明 `defaults.read_by`，加载器会从上传的 SQLite 文件自动 introspect 所有用户表；表名不是必填项。
- Open Library 预设与自定义场景加载都只接受 `schema_version: "3.0"`；旧的 v2 结构、`world.documents`、`isolated_copy` 与 `outputs` 不存在回退。

## 数据与凭据

场景副本位于 `state/web-runs/<run_id>/scenario`，Run 产物位于 `runs/<run_id>/`。每个 Web Run 只允许一个活动 worker。重启 Web 服务不会自动恢复模型执行，失去 worker 的活动记录显示失败。

API Key 从请求体经标准输入传给 worker，命令行、localStorage 和持久化配置中均不保存该密钥。管理员授权由终端处理。Python 3.11+ 可以使用 `python3 -m trulab.web --session-admin --port 8766` 开启[临时授权会话](../../docs/reference/agent-runtime.md#web-快速选择)。

## 运行与 Trace

Web worker 与 CLI 共用 `RunController.is_quiescent` 和调度循环，网页使用 `idle_timeout=30`。任务进度 `selected_tasks` 包含计划投递的场景任务，排除 Agent 临时创建的后续任务。进度只用于展示及汇总，达到 100% 后调度仍可继续。

`exit_reason` 记录 `converged`、`duration_limit`、`manual_stop` 或 `error`。自然收敛和达到时限时，若所选任务非空且全部进入终态、没有待触发的阻塞事件，`status` 为 `completed`，其余为 `incomplete`。手动停止和异常分别为 `cancelled` 与 `failed`。

结束后调用现有 `export_snapshot` 合并 Trace。原生日志权限不足时，现有导出器会标注 partial，查看器保留这些警告。网页提供任务状态、Agent 筛选、事件选择及 JSON 详情。完整交互图使用统一 viewer。交付下载使用当前 Run 的受控文件索引（`files/<file_id>`，文本与二进制统一）并兼容历史 output 目录，排除符号链接，单文件上限 20 MiB。

## 环境准备

请按[快速开始](../../README.md)准备 Raft、Agent 运行时与沙盒环境。默认 Raft 地址为 `localhost:13051`，配置位于 `~/code/raft-source/.dev-env-trulab.json`。缺失检查项会在运行页列出。Raft 使用容器依赖时，先运行 `colima start`，再到 `~/code/raft-source` 执行 `./raftdev start trulab`，完成后在网页点击检查环境。

## 验证

```sh
python3 -m unittest discover -s tests -v
node --test tests/test_frontend_contract.mjs frontend/viewer/test-*.js
python3 frontend/viewer/check.py
```

`tests/test_web.py` 中的 Node→Python 端到端测试会用真实 `frontend/builder/model.mjs` 与 `frontend/builder/custom-code.mjs` 生成 ZIP，覆盖纯 L1 自定义场景（零手写表名、public/private files、shared/git workspaces、delivery、自动 introspect）与 L1+L2 `WorldHandler` 的默认拒绝和显式放行，并校验前端静态 `extractHandlerSummary` 与 Python `extract_handler_summary` 的逐字段一致性。`node --test tests/test_frontend_contract.mjs` 还会校验 Open Library 的 5 张表 / public/private 文件 / collections 水合、上传 Custom Code 后的 UI 水合与非 UI JSON 面板、`buildCurrentCustomCodePy` 的 Python 往返，以及清空 Custom Code 后扳手状态复位。完整真实模型运行还需要本机环境就绪和用户输入有效 Key；没有用模拟结果代替真实运行。
