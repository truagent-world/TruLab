# 社区读者反馈：Kathy Reichs《Conspiracy of Bones》重复页面及多条书目异常

- 反馈频道：`openlibrary-general`
- 反馈对象：社区普通贡献者（Contributor）与编目团队

## 读者反馈要点

1. **同一本书存在两个重复 Work 页面，且页面年份异常**：
   - 在检索 Kathy Reichs 的 *Conspiracy of Bones* 时，同时存在 `/works/OL20652399W`（"A conspiracy of bones"）与 `/works/OL29405311W`（"Conspiracy of Bones"）。
   - 其中 `/works/OL29405311W` 下挂着的 `/books/OL40459144M`（ISBN `9781785151187`）出版年异常，且 Work 缺少主体分类标签与整合。
2. **另一部非洲史著作 Work 标题末尾被截断**：
   - 读者在浏览作者 `/authors/OL11447138A` 名下作品时，发现 `/works/OL4419257W` 标题显示为残缺的 `"Africa In the Nineteenth and Twentieth Cen"`，希望核实版权页并补全正式书名。

## 分诊要求

请 **Contributor** 优先领取本工单完成一线查库核实，在权限范围内使用 `world edit_record` 修正可确认的常规元数据问题；对需要 `relink_edition` 或 `redirect_record` 的 Work 合并操作，请在频道/跨组通知 **LIT**、**SuperLib** 或 **ImportOp**，并在对方改库完成后于本频道复核验收、记录到 文件 `community_triage_log`（`world file.append` / `file.write`）。
