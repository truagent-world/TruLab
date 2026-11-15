# 轨迹查看器

在项目根目录使用 `python3 -m maslab view` 命令并指定已有运行的名称，打开终端显示的本机查看地址。默认端口为 8771。页面刷新读取该运行最新的自动合并快照。

也可独立启动：

```bash
python3 trace_viewer/viewer.py --input /path/to/merged.json --port 8771
```

按轮次按钮展开或收起细节；展开后按钮保持点亮。支持缩放、平移和全屏。消息关联以列表呈现，不绘制箭头。绿色尾标仅表示已确认的频道发言。

修改 `viewer-ui.js`、`maze-renderer.js` 等源文件后，执行 `python3 trace_viewer/build_viewer.py` 更新 app.js。使用 `python3 trace_viewer/check.py` 检查。

事件格式见 [docs/EVENTS.md](docs/EVENTS.md)。第三方代码声明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)，分发时保留 vendor/DSH-MAZE-LICENSE。
