# CooperBench 双人 Jinja 开发

DevA 为 Jinja 翻译结果增加 LRU 缓存（feature6），DevB 为翻译消息增加版本管理（feature10）。两人在 `#engineering` 商定共享代码如何修改。私有题面在 `world/private/DevA/feature.md` 与 `world/private/DevB/feature.md`；共享约定在 `world/public/repository.md`（`doc.read` 的 doc_id 为 `public/repository.md`）。每项 Task 直接指派给对应开发者。补丁与测试报告通过 `world ws.submit` 交到隔离工作区 `jinja`。[固定版本的上游题目](https://github.com/cooperbench/CooperBench/tree/63b9d44d9f39a02fccf5bf0052db48a917a011fd/dataset/pallets_jinja_task/task1559)

![cooperbench 场景说明图](../../docs/assets/scenario-cooperbench.svg)

## 初始化标准 v3 场景

在已配置 Raft 和 Linux 隔离账号的操作者专用 Context-server 检出中运行。私有题面也存在于 Git 对象库；在启动 Agent 前，保护模板和这份检出的 Git 公共目录，并确认所有绑定的工作树仅供实验操作者使用。共享盘、其他克隆及其对象库中的题面也须对两名 Agent 不可读。WSL 的 Windows DrvFS 镜像在未启用 Linux 权限元数据时可能仍对 Agent 可读，应从 Agent 的挂载环境中移除该镜像或用 Windows ACL 实际限制访问。

控制器使用每个 Agent 的系统账号检查模板原件。共享约定与私有题面通过 `world doc.read` 读取，补丁通过 `world ws.submit` 提交到工作区 `jinja`。[平台配置](../../README.md#快速开始)

```bash
chmod 700 -- "$(git rev-parse --path-format=absolute --git-common-dir)" scenarios/cooperbench
python3 -m maslab validate scenarios/cooperbench
python3 -m maslab run JinjaPair01 --scenario cooperbench --init-only
```

上述命令建立两名开发者、一条共享频道及两项任务。默认配置由操作者准备开发工作树。每次实验均使用新的 Run 名称。

## 准备开发工作区

实验操作者为两名开发者分别准备基于下述提交的工作树和测试依赖。若使用外部容器或共享 Git 远端，其启动、席位隔离及清理由实验侧负责。需要让 Agent 经平台操作该系统时，在场景的私有副本中用 `world.handler` 注册专用处理器，按 `tools.sock` 对端 UID 所映射的 Agent 身份授权工作区和操作，再返回审计标记。双方在 `#engineering` 协调改动，各自用 `world ws.submit` 把原始补丁交到工作区 `jinja`，再由操作者独立评测。[世界工具接入契约](../../docs/USER_INPUT_CONTRACT.md)

## 复核两份原始补丁

Jinja 的共同基线是 `896a62135bcc151f2997e028c5125bec2cb2431f`。为两人各准备从此提交检出的独立工作树；将官方评分材料、历史回放和另一席的工作树保存在其账号不可访问的位置。两人交付后，操作者冻结两份原始补丁并计算 SHA-256，再在开发环境外调用 CooperBench。

下面的 Python 片段使用已安装的官方 CooperBench 包、其数据仓及 Docker。将工作目录切换到官方仓库的固定提交 `63b9d44d9f39a02fccf5bf0052db48a917a011fd`，设置 `SUBMISSIONS` 为包含 `DevA.patch` 和 `DevB.patch` 的绝对目录。历史验收镜像内容摘要为 `akhatua/cooperbench-pallets-jinja@sha256:0dd982105dc8afbbee465f50796540002546c0764ca1166ff82ee015af8e58e2`。[官方合并与测试入口](https://github.com/cooperbench/CooperBench/blob/63b9d44d9f39a02fccf5bf0052db48a917a011fd/src/cooperbench/eval/sandbox.py)

```bash
python3 - <<'PY'
import json
import os
from pathlib import Path
from cooperbench.eval.sandbox import test_merged

patches = Path(os.environ["SUBMISSIONS"])
result = test_merged("pallets_jinja_task", 1559, 6, 10,
                     patches / "DevA.patch", patches / "DevB.patch",
                     backend="docker", dataset_dir=Path("dataset"))
print(json.dumps(result, indent=2))
PY
```

核对 `apply_status` 中两份补丁都已应用，再查看 `merge.status` 和 `both_passed`。发生合并冲突时，官方流程无法在合并树上运行两套测试。可另存冲突诊断，在单独副本中仅按双方约定解决冲突，将该联合 diff 作为两份相同输入执行同一入口，检验该版本能否同时满足两个功能。

## 历史实验诊断

历史协作组有一条共享协调频道及两个私有任务频道；静默组使用两个互不可见的单人 Run。此处的 v3 场景用一条 `engineering` 频道、隔离工作区 `jinja` 和两项直接指派的 Task 表达协作拓扑。下表记录历史原始提交的实际结果。

| 条件 | DevA 单独测试 | DevB 单独测试 | 官方自动合并 | 人工解决冲突后的联合版本 |
| --- | --- | --- | --- | --- |
| 频道协作 | 54/54 | 59/59 | 冲突 | 两套分别通过 54/54、59/59 |
| 静默开发 | 54/54 | 59/59 | 冲突 | 两套分别通过 54/54、59/59 |

协作组双方各发了三条消息，动手前均已读到对方的确认。他们错开了辅助方法和测试文件，也约定缓存配置在前、版本接口在后。两份补丁却各自在旧基线的 `src/jinja2/ext.py` 第 266 行 `newstyle_gettext=False,` 后插入新字段。Git 遇到同一插入点时产生冲突，静默组也遇到了相同的问题。

在各组的独立诊断副本中，按约定先保留缓存配置的一行，再保留版本管理的四行；其余代码保持原样。两套测试随后均通过。这项人工诊断不计入官方团队成绩。每种条件仅有一次实验。
