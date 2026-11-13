# SchoolTest 示例快照

基于 `school` 场景的文件交接实验，业务数据为仿真数据。

- `writer` 与 `checker` 参与文件交接任务，已记录状态为 `done`；[handoff.txt](channels/86032f9f-7b27-4bc5-a1f8-b50388d062f8/handoff.txt) 内容为 `SCHOOL_DEMO_OK`。
- 学校模板的“整理数学课名单”任务仍为 `open`；[students.csv](groups/G36fb604f741d4db4997c000a12722284/students.csv) 是初始业务数据。
- [report.md](report.md) 记录任务、成员和调用统计；`done` 表示显式完成，不等于业务评分通过。

这里只发布说明、报告和指定共享文件，不含运行状态、私有 Session、凭证或原始日志，不能直接作为可恢复 Run 使用。复现请按照[主 README](../../README.md#使用方法)，从 `school` 模板创建新的 `SchoolRun`。
