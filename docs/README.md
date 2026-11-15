# 交互式轨迹 Viewer

上传此 docs 目录后，在仓库 Settings → Pages → Build and deployment 选择 Deploy from a branch，分支 main，目录 /docs，保存。部署成功后访问 GitHub 显示的站点地址，或在地址后加 viewer/。

默认加载 trace.json 中已清理本机身份和路径的仓储历史运行。它是离线快照，不连接 Raft、不调用模型、不包含数据库。导入新 JSON 只在当前浏览器中解析。原始本地日志保持不变；公开文件中的路径与身份替换值不能直接当命令执行。

静态生成脚本：tools/build_public_viewer.py。使用 --trace 指定合并日志，--dest 指定输出目录；可重复使用 --redact 删除嵌入文本中的本机身份。生成后先检查输出内容，再自行发布。

页面复用 trace_viewer 的界面与模型，更新代码后需要重新生成静态文件。第三方声明与许可证随 viewer 目录保留。
