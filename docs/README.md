# 文档、架构图与静态轨迹查看器

本目录包含平台级文档、架构与场景矢量图以及静态轨迹查看器：

- [abstraction-observations.md](abstraction-observations.md)：真实场景实跑下的平台抽象观察与工程基线演进记录。
- `assets/`：由 [tools/render_docs_diagrams.py](../tools/render_docs_diagrams.py) 自动生成的平台与场景矢量图（运行 `python3 tools/render_docs_diagrams.py` 可一键重新生成）：
  - [platform-architecture.svg](assets/platform-architecture.svg)：平台架构（逻辑抽象层 · 控制平面 · 运行实现层）
  - [environment-objects.svg](assets/environment-objects.svg)：实验环境（Environment）与三大可交互语义对象模块
  - [scenario-openlibrary-env.svg](assets/scenario-openlibrary-env.svg)：`openlibrary_sampled` 环境结构（5 角色分工、空间/世界库双重权限矩阵与可交互资源）
  - [scenario-openlibrary-workflow.svg](assets/scenario-openlibrary-workflow.svg)：`openlibrary_sampled` 协作流程（5 角色联动与 6 条实时工单闭环）
  - [scenario-tau-retail.svg](assets/scenario-tau-retail.svg)：`tau_retail_fulfillment` 场景全景（原味零售底座、弹性客服池与工单闭环）
- `viewer/`：静态轨迹查看器（不附带实验记录）。打开 `viewer/` 点击“导入 Trace”选择本地 `merged.json` 即可在浏览器离线解析。

日常查看运行轨迹请使用 `python -m maslab view <Run>`（默认 `http://localhost:8771`，可用 `--port` 指定端口）。原始数据保留在 `runs/<Run>/`，不加入 Git。如需导出脱敏后的公开静态示例，使用 `tools/build_public_viewer.py`；界面源文件位于 `trace_viewer/`。
