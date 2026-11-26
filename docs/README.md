# 文档与静态轨迹查看器

本目录包含平台级文档与静态轨迹查看器：

- [abstraction-observations.md](abstraction-observations.md)：真实场景实跑下的平台抽象观察与工程基线演进记录。
- `viewer/`：静态轨迹查看器（不附带实验记录）。打开 `viewer/` 点击“导入 Trace”选择本地 `merged.json` 即可在浏览器离线解析。

日常查看运行轨迹请使用 `python -m maslab view <Run>`（默认 `http://localhost:8771`，可用 `--port` 指定端口）。原始数据保留在 `runs/<Run>/`，不加入 Git。如需导出脱敏后的公开静态示例，使用 `tools/build_public_viewer.py`；界面源文件位于 `trace_viewer/`。
