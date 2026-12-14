# 本机运行后端

在项目根目录启动：

```sh
python3 -m trulab.web --port 8766
```

允许自定义场景执行其自带的 L2 `WorldHandler` 时，显式加上操作者开关：

```sh
python3 -m trulab.web --port 8766 --allow-custom-handler
```

打开 `http://localhost:8766/` 进入 TruLab 首页，或打开 `http://localhost:8766/quick-start.html`。普通 `python3 -m http.server` 只能预览静态页面并在浏览器本地解析 Custom Code，不提供环境检查、服务端 Custom Code 校验或运行接口。

## 五步英文构建器

Quick Start 固定为五个英文步骤：`Scenario -> Agents -> World -> Tasks -> Run`。

- **Basic 路径**：只使用三个原语——Agent（执行主体）、World（受控资源）、Task（交付单元）。默认界面只展示完成一次运行所必需的字段。
- **Advanced 层级**：Groups、Database Rules、Dynamic File Collections、Git Branch、External Mounts、Collaboration Channels、Timed Events 等可选能力收在折叠的 `Advanced Settings` 面板中；不展开不影响常规路径，展开后也只有实际编辑才改变配置。
- **Open Library 是唯一内置示例场景**，提供五个馆员角色、受控 SQLite 目录、受控文件、可信 L2 WorldHandler 与定时事件。除它之外，构建器只提供 `Create Custom Scenario` 空白三原语入口。

### Custom Code

整个场景只有一个可选 `.py` 文件，同时承载 L1 和 L2：

1. 在 `#custom-code-dialog` 对话框点击 `Download Current .py`，浏览器会用 `buildCurrentCustomCodePy(draft, uploads)` 把当前场景的完整非 UI `OVERRIDES` 和现有 `WorldHandler` 源码重建为 `scenario_custom_code.py`，可直接在此状态上继续编辑。空场景仍可请求 `GET /api/custom-code/template?title=<scenario title>` 获取带注释的空白模板。
2. 在本地编辑器修改该文件，再通过 `Upload .py File` 上传；前端调用 `POST /api/custom-code/parse` 做无副作用的解析，返回 `overrides`、`has_handler`、`handler_class`、`override_keys` 与结构化 `handler_summary`。
3. L1 `OVERRIDES` 使用 `ast.literal_eval` 读取，永不执行代码，并按 key 合并进 `scenario.json`。纯 L1 文件只留下合并后的 `scenario.json`，不会把未引用的 `world/handler.py` 打进 ZIP。
4. L2 `WorldHandler` 子类会打包为 `world/handler.py`，并在 `scenario.json` 写入 `config.world.handler = "world/handler.py"`。它只在服务以 `--allow-custom-handler` 启动时才会通过校验并执行；否则 `POST /api/runs` 返回 400 与固定的 `CUSTOM_HANDLER_DISABLED` 错误。
5. Custom Code 永远覆盖 UI 选择：`world` 与 `task_templates` 递归合并，嵌套 `None` 删除 UI 生成的条目，其余 section（`agents`、`channels`、`tasks`、`events` 等）整体替换。不存在旧版 handler 或第二套自定义代码路径的兼容回退。
6. 所有 UI 可表达的 L1 字段都会在打开 Scenario/Case 或上传 Custom Code 时直接水合进可编辑控件（briefing、agents、数据库表权限与锁、files/collections、workspaces、mounts、channels、普通 tasks、定时事件）。只有控件无法表达的规则会留在 World 与 Tasks 步骤底部折叠的 `Defined in Code` 面板中：表级 `insert_by` / `update_by` / `delete_by` / `row_policy` / `columns`、文件/集合扩展键、`world.settings`、自定义 `task_machine` / `task_templates` / 模板或带 tag 的 tasks / 非 UI events，以及结构化的 `WorldHandler` 摘要（`class_name`、`actions`、`queries`、`guards`、`invariants`）。面板只渲染格式化 JSON（`<pre class="code-json">`），绝不显示 Python 源码；某一步没有非 UI 规则时不渲染面板。点击任一步骤右上角的 Code 按钮即可打开 Custom Code 对话框。

## 与当前后端保持一致

服务直接调用本仓库 `trulab.engine`、`trulab.scenario`、`trulab.observability`。
`/builder/presets/openlibrary/` 直接提供当前 `scenarios/openlibrary_sampled/` 的清单和资源。静态发布前执行 `python3 tools/build_frontend.py` 刷新打包预设；不要手动维护另一套 world 权限、handler 或任务状态机。

Open Library 的既有运行路径仍由服务端安装的 world 与 task_machine 定义约束：网页可编辑角色说明、任务、Channel 权限和交付说明，并允许替换数据库；最终由当前场景加载器校验。自定义场景不再套用该预设，而是提交完整 ZIP，由服务端解包、应用 Custom Code 后用同一个加载器完整校验，没有任何 legacy 回退。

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
- `DELETE /api/runs/:id`：删除整个 Run bundle（`runs/<id>` 与 `state/web-runs/<id>`），需要 `X-Quickstart-Request: 1`；worker 仍活动时返回 409。`GET /api/runs/:id/artifacts` 返回可下载文件索引（`artifacts/chat.html`、`artifacts/trace.html`、`files/...`、`report.md`、`usage.json`、`trace/merged.json`、`events.jsonl`、`state.json`）；`GET /api/runs/:id/artifact?path=...` 下载单个文件。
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
- `POST /api/runs` 的 `scenario_ref` 可选，取值为 `<scenario>` 或 `<scenario>/<case>`；持久化到 `state/web-runs/<id>/status.json` 与 Run 的 `state.json`，并用于 `GET /api/runs?scenario=` 过滤与 `runs list|show`。

命令行等价入口：`trulab scenario list|save`、`trulab scenario case list|clone|save|delete`、`trulab runs list|show|delete`；后者同样接受 `<scenario>` / `<scenario>/<case>` 地址。详见根 README 与 `frontend/builder/README.md`。

`runtime` 不含密钥。仅允许 Pi/dsh 与内置服务商，不接受命令、环境变量和任意 runtime 配置。服务以 `--agent-runtimes` 启动时进入固定绑定模式，前端显示操作者绑定并隐藏选择器，后端拒绝网页覆盖。

## 场景包与安全边界

- ZIP 仅在内存中校验后解包到 `state/web-runs/<id>/scenario`，拒绝路径穿越、绝对路径、隐藏文件、符号链接、特殊文件、重复路径与超出 500 个条目/50 MiB 的包。
- 场景包必须含根级 `scenario.json`；解包后先应用 Custom Code，再调用 `load_template` 完整校验，失败则删除整个 job 目录并返回 400。
- L1 数据库可以只声明 `defaults.read_by`，加载器会从上传的 SQLite 文件自动 introspect 所有用户表；表名不是必填项。
- Open Library 预设与自定义场景加载都只接受 `schema_version: "3.0"`；旧的 v2 结构、`world.documents`、`isolated_copy` 与 `outputs` 不存在回退。

## 数据与凭据

配置版本位于 `state/web-runs/<id>/scenario`，运行位于 `runs/<id>`。每次网页运行只允许一个活动 worker；重启 Web 服务不会自动恢复模型执行，失去 worker 的活动记录显示失败。

Key 在请求体传入，通过 stdin 交给 worker，不放入命令行、localStorage 或持久化 Key 配置。worker 不允许在 HTTP 后台交互索取管理员密码；环境管理员权限需要先在终端完成配置（`python3 -m trulab.web --setup --port 8767`）。

## 运行与 Trace

Web worker 与 CLI 共用 `RunController.is_quiescent` 和调度循环，网页使用 `idle_timeout=30`。任务进度 `selected_tasks` 包含计划投递的场景任务，排除 Agent 临时创建的后续任务。进度只用于展示及汇总，达到 100% 后调度仍可继续。

`exit_reason` 记录 `converged`、`duration_limit`、`manual_stop` 或 `error`。自然收敛和达到时限时，若所选任务非空且全部进入终态、没有待触发的阻塞事件，`status` 为 `completed`，其余为 `incomplete`。手动停止和异常分别为 `cancelled` 与 `failed`。

结束后调用现有 `export_snapshot` 合并 Trace。原生日志权限不足时，现有导出器会标注 partial，查看器保留这些警告。网页提供任务状态、Agent 筛选、事件选择及 JSON 详情。完整交互图使用统一 viewer。交付下载使用当前 Run 的受控文件索引（`files/<file_id>`，文本与二进制统一）并兼容历史 output 目录，排除符号链接，单文件上限 20 MiB。

## 环境准备

沿用项目根 README 的 Raft/dsh/隔离运行环境安装流程。当前控制器的 Raft 地址为 localhost:13051，配置位于 ~/code/raft-source/.dev-env-trulab.json。缺失检查项会在运行页列出。Raft 使用容器依赖时，先运行 `colima start`，再到 `~/code/raft-source` 执行 `./raftdev start trulab`，完成后在网页点击检查环境。

## 验证

```sh
python3 -m unittest tests/test_run_artifacts.py tests/test_scenario_cases.py tests/test_web.py -v
node --test tests/test_frontend_contract.mjs
node frontend/viewer/test-v3-flat.js
```

`tests/test_web.py` 中的 Node→Python 端到端测试会用真实 `frontend/builder/model.mjs` 与 `frontend/builder/custom-code.mjs` 生成 ZIP，覆盖纯 L1 自定义场景（零手写表名、public/private files、shared/git workspaces、delivery、自动 introspect）与 L1+L2 `WorldHandler` 的默认拒绝和显式放行，并校验前端静态 `extractHandlerSummary` 与 Python `extract_handler_summary` 的逐字段一致性。`node --test tests/test_frontend_contract.mjs` 还会校验 Open Library 的 5 张表 / public/private 文件 / collections 水合、上传 Custom Code 后的 UI 水合与非 UI JSON 面板、`buildCurrentCustomCodePy` 的 Python 往返，以及清空 Custom Code 后扳手状态复位。完整真实模型运行还需要本机环境就绪和用户输入有效 Key；没有用模拟结果代替真实运行。
