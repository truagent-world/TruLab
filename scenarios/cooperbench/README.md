# CooperBench 双人 Jinja 开发

DevA 为 Jinja 翻译结果增加 LRU 缓存（feature6），DevB 为翻译消息增加版本管理（feature10）。两人同属 `dev` 组，在 `engineering` 频道商定共享代码如何修改。各自的 `sources/<Agent>/feature.md` 保留 CooperBench 原始题面；`public/repository.md` 提供共同的基线和提交约定。每项 Task 只允许对应的开发者领取。[固定版本的上游题目](https://github.com/cooperbench/CooperBench/tree/63b9d44d9f39a02fccf5bf0052db48a917a011fd/dataset/pallets_jinja_task/task1559)

## 初始化标准 v2 场景

在已配置 Raft 和 Linux 隔离账号的操作者专用 Context-server 检出中运行。私有题面也存在于 Git 对象库；在启动 Agent 前，保护模板和这份检出的 Git 公共目录，并确认所有绑定的工作树仅供实验操作者使用。共享盘、其他克隆及其对象库中的题面也须对两名 Agent 不可读。WSL 的 Windows DrvFS 镜像在未启用 Linux 权限元数据时可能仍对 Agent 可读，应从 Agent 的挂载环境中移除该镜像或用 Windows ACL 实际限制访问。

控制器使用每个 Agent 的系统账号检查模板原件，并将本人题面复制到个人只读资料目录。共享输出位于 `engineering` 频道目录下的 `output/`。[平台配置](../../README.md#快速开始)

```bash
chmod 700 -- "$(git rev-parse --path-format=absolute --git-common-dir)" scenarios/cooperbench
python3 -m maslab scenario validate scenarios/cooperbench
python3 -m maslab run JinjaPair01 --scenario cooperbench --init-only
```

上述命令建立两名开发者、一条共享频道及两项任务。默认配置由操作者准备开发工作树。每次实验均使用新的 Run 名称。

## 使用容器工作区和共享 Git 仓库

要让控制器托管开发工作区，在场景的私有副本中把下列对象设为 `scenario.json` 的 `config.world`。示例中的 `jinja-dev:task1559` 是本地开发镜像标签。准备镜像时，使用含 POSIX shell、GNU coreutils 的 timeout 工具及 Git daemon 的 Linux 环境，将 Jinja 的 Git 仓库放入 `/workspace/repo`，检出基线 `896a62135bcc151f2997e028c5125bec2cb2431f`，安装 Git、Python 及测试依赖。官方评测材料由操作者在容器外保存。

```json
{
  "services": {
    "repository": {
      "type": "docker_exec",
      "image": "jinja-dev:task1559",
      "workdir": "/workspace/repo",
      "network": "none",
      "shared_git_remote": true,
      "timeout_seconds": 60,
      "max_output_bytes": 65536,
      "role_bindings": {
        "agent:DevA": {"workdir": "/workspaces/dev-a", "branch": "cache"},
        "agent:DevB": {"workdir": "/workspaces/dev-b", "branch": "versions"}
      }
    }
  }
}
```

在这份副本上执行上节的场景校验与初始化命令。两个 Agent 经自己的 `tools.sock` 身份进入同一 Run 容器，在各自的 Agent 工具环境中，将 `run_socket` 设为控制器提示里本 Run 的 `tools.sock` 绝对路径，再运行下列命令确认初始提交与本人分支。

```bash
world() { python3 /usr/local/libexec/maslab/tools.py "$run_socket" world "$@"; }
world help
world repository.exec --params '{"argv":["git","rev-parse","HEAD"]}'
world repository.exec --params '{"argv":["git","branch","--show-current"]}'
```

开发者在 `engineering` 中约定共享接口及提交顺序，各自提交修改。DevA 可以执行 `world repository.exec --params '{"argv":["git","push","origin","cache"]}'`，DevB 随后执行 `git fetch origin` 并按双方约定将自己的提交变基到 `origin/cache`。这些 Git 操作都经 `repository.exec` 调用；`origin` 是本次 Run 容器内的共享裸库，断网时也可推拉。

请先各自记录提交哈希并交付原始补丁，再开始集成。新增文件需先 `git add`，然后用 `world repository.diff` 导出相对初始基线的差异。若返回 `truncated: true`，在各自的 Agent 环境分文件导出并核对补丁完整性，再提交到频道的 `output/`。集成分支可用于联合调试，原始提交供下节的官方验收复核。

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

历史协作组有一条共享协调频道及两个私有任务频道；静默组使用两个互不可见的单人 Run。此处的标准 v2 场景用一条 `engineering` 频道和两项指定领取人的 Task 表达协作拓扑。下表记录历史原始提交的实际结果。

| 条件 | DevA 单独测试 | DevB 单独测试 | 官方自动合并 | 人工解决冲突后的联合版本 |
| --- | --- | --- | --- | --- |
| 频道协作 | 54/54 | 59/59 | 冲突 | 两套分别通过 54/54、59/59 |
| 静默开发 | 54/54 | 59/59 | 冲突 | 两套分别通过 54/54、59/59 |

协作组双方各发了三条消息，动手前均已读到对方的确认。他们错开了辅助方法和测试文件，也约定缓存配置在前、版本接口在后。两份补丁却各自在旧基线的 `src/jinja2/ext.py` 第 266 行 `newstyle_gettext=False,` 后插入新字段。Git 遇到同一插入点时产生冲突，静默组也遇到了相同的问题。

在各组的独立诊断副本中，按约定先保留缓存配置的一行，再保留版本管理的四行；其余代码保持原样。两套测试随后均通过。这项人工诊断不计入官方团队成绩。每种条件仅有一次实验。
