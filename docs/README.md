# 交互式轨迹 Viewer

此目录只包含静态查看器，不附带实验记录。打开 viewer/，点击“导入 Trace”选择本地 merged.json；数据只在当前浏览器解析，不上传服务器。

运行轨迹使用 `python -m maslab view <Run>` 查看，默认地址 `http://localhost:8771`；`--port` 可指定其他端口，终端会打印网址。原始数据保留在 `runs/<Run>/`，不加入 Git。

如需发布经过检查的示例，可使用 tools/build_public_viewer.py 生成静态版本；输出默认脱敏本机路径和凭据字段，发布前仍应检查内容。

界面源文件位于 trace_viewer/，第三方声明与许可证随 viewer 目录保留。
