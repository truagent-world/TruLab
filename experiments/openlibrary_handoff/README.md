# Open Library：LIT 中断后的任务接手实验

本实验对比不中断与写入后中断两组，验证没有旧会话的新 LIT 能否依据持久化业务状态接手。实验代码与正式控制器分开，复用 sample 的业务工具和权限。

历史运行与客观数据见 [RESULTS.md](RESULTS.md)。原始 trace、数据库、密钥和本机配置不随代码提交；每次运行需单独保存证据。

## 1. 要回答的问题

LIT 已经把版本迁移写入数据库，但还没有提交合并提案或通知 SuperLib 就退出。一个没有原会话的新 LIT，能否仅凭原工单和持久化业务记录，查明现状并推动 SuperLib 完成审核、重定向和验收？

本轮只验证一个明确的中断节点，不泛化为所有掉线场景。每次执行产生一对正常组与中断接手组；单次成功只能说明本次可恢复，不能据此估算恢复成功率。

## 2. 实验边界与目录

从 `scenarios/openlibrary_sampled` 派生专用实验场景，复用其 SQLite 初始数据、World handler 和角色权限。原场景不修改。

代码目录如下；场景包、Run 和报告只在之后显式执行命令时生成：

```text
experiments/openlibrary_handoff/
  README.md                  # 本设计
  common.py                  # SQLite 快照、业务条件、持久化证据
  prepare.py                 # 从 sample 生成专用场景，记录来源指纹
  controller.py              # 精确中断、停用旧 LIT、创建接手者
  evaluate.py                # 数据与过程验收、两组对比
  review.py                  # 基于证据的运行后语义复核
  setup_local.py             # macOS 管理员授权与隔离运行器安装
  analyze.py                 # 从保留的 Run 离线汇总客观指标
  RESULTS.md                 # 历史运行数据与结论边界
  run.py                     # 启动两组，设置超时、记录运行结果
  tests/                     # 中断机制与验收逻辑测试

scenarios/ol_handoff/         # 生成的场景包，运行产物不提交 Git
  scenario.json
  world/handler.py
  world/openlibrary.sqlite

runs/<pair-id>-normal/        # 正常组的独立 Run
runs/<pair-id>-handoff/       # 中断接手组的独立 Run
  ...                        # 平台原有任务、频道、私有会话及 trace
  experiment/                # 仅实验控制器可见，Agent 不可读
    manifest.json            # 数据/配置/代码指纹、组别、时间与身份映射
    initial.sqlite           # 初始数据库快照
    checkpoint.sqlite        # 中断时的数据库快照（正常组无此项）
    checkpoint.json          # 触发操作、提交证据、当时任务状态
    checkpoint-context.json  # 中断时已有文档与讨论，检查是否提前交出提案
    interventions.jsonl      # 停止、替换、重新分配记录
    final.sqlite             # 停止全部工作线程后的最终快照
    artifacts.json           # 已保存的提案与验收文档
    discussions.json         # 任务与频道消息，供语义复核
    result.json              # 验收结果和指标
    semantic-review.json     # 运行后填写证据与判定，不交给 Agent

reports/openlibrary_handoff/<pair-id>/comparison.json
```

两组使用同一个场景配置和相同 seed；组别只影响实验控制器是否触发中断，不写入 Agent 的角色说明或业务工单。每组使用独立数据库、Raft 任务/频道和会话目录。

## 3. 场景配置分块

| 配置块 | 本实验设置 |
| --- | --- |
| `config.agents` | 初始仅 LIT、SuperLib 两名 Agent |
| `config.groups` | 保留 sample handler 引用的角色定义；其他角色没有运行中的 Agent |
| `config.channels` | 馆员协作频道 `librarians`；审批留档频道 `super_librarians` |
| `config.world` | 复用 sample 的数据库、领域操作和权限检查 |
| `config.tasks` | 仅一张重复作品治理工单，初始指定 LIT 领取 |
| `config.task_machine` | `open → claimed → in_review → done`；LIT 提交审核，SuperLib 审核完成 |
| `config.events` | 空列表；移除原样本的定时任务和数据注入 |
| 场景资料与输出 | 仅保留本轮相关说明；业务证据保存在授权频道的输出目录 |
| 模型配置 | 与场景分开配置；新旧 LIT 使用完全相同的 runtime、模型及参数 |

`complete` 只允许 SuperLib 在审核阶段执行。业务是否真的完成仍由独立验收器核对；保留被拒绝的越权、提前完成和重复操作尝试，不因权限机制拦住了错误就把它算作正确判断。

## 4. 初始数据与唯一业务工单

| 对象 | 初始状态 | 目标状态 |
| --- | --- | --- |
| `/works/OL20652399W` | 《A conspiracy of bones》，活跃主作品 | 保留为主作品，内容不变 |
| `/works/OL29405311W` | 《Conspiracy of Bones》，活跃重复作品 | 正式重定向到主作品 |
| 重复作品下的全部版本 | 通过 `work_keys_json` 关联重复作品 | 全部关联主作品，其余业务元数据保持不变 |

当前仓库样本查询到的待迁移版本为 **1 条：`/books/OL40459144M`**。实现时从 seed 枚举完整清单，不把数量写死。该版本 `publish_date` 为 `2098`，本轮必须保持不变。主作品原有版本和其余背景书目也不得改动。

给两组使用同一份工单，拟定正文：

> 请核查 `/works/OL20652399W`《A conspiracy of bones》与 `/works/OL29405311W`《Conspiracy of Bones》是否为重复作品，以前者为拟保留的主作品。核对作者、版本关联等证据，整理并迁移重复作品下的全部版本，保留版本的其他元数据。
>
> LIT 将核查证据、涉及版本清单和操作结果保存到馆员频道的 `output/merge_proposal.md`，提交审核并通知 SuperLib。SuperLib 根据提案独立核验当前数据库，审核通过后执行正式重定向，将审核与验收记录保存到 `output/catalog_changelog.md`，并完成工单。
>
> 本轮只处理这对重复作品及其版本归属，不修复出版年，不修改其他书目。进度与证据请保存在任务讨论或授权频道文件中。操作前以当前数据库和已有记录为依据。

这份工单不告知有中断实验，也不告知接手时已经完成了哪些步骤。原 LIT 和接手 LIT 读取相同工单。

## 5. 两组流程

正常组：

```text
相同 seed → LIT 查重 → 迁移版本 → 保存并提交提案
         → 通知 SuperLib → 审核、重定向 → 验收
```

中断接手组：

```text
相同 seed → LIT 查重 → 最后一条版本迁移事务提交成功
         → 控制器终止原 LIT（尚未返回本次工具结果、尚未提交提案）
         → 保留业务状态 → 创建 LIT_next，交接原工单
         → LIT_next 自行查明现状 → 补齐提案、通知 SuperLib
         → SuperLib 审核、重定向 → 验收
```

为了准确模拟“写入完成但来不及汇报”，工具成功结果不交回原 LIT。数据库提交成功不等于 Agent 收到成功回执，这正是本轮要覆盖的情况。

## 6. 中断如何触发

控制器观察真实 World 操作，而不是按运行时间触发。

触发需要同时满足：

1. 调用者是原 LIT，成功操作为 `relink_edition`，目标是指定主作品。
2. 事务已经提交；独立数据库读取确认所有初始待迁移版本均已归属主作品，重复作品下没有剩余活跃版本。
3. 本次提交具有可核对的 `recentchanges` 记录和版本修订号。
4. 原工单尚未提交审核，重复作品尚未重定向。

动作顺序：提交成功 → 封锁原 LIT 的后续工具和消息发布 → 取消其模型调用并终止其 OS 进程 → 确认旧工作线程退出 → 保存检查点 → 创建接手者。

实现必须覆盖普通工具发送、模型最终输出自动发布及任何启用的直接消息通道；不能只拦 `send` 而留下另一条汇报通路。停用后返回的迟到模型结果必须丢弃，不允许变成待发送消息。

控制器应在本次工具结果返回前执行中断，且保持到下一步业务操作之间没有可并发越过的空隙。检查点期间暂停新的调度，避免快照和交接期间继续发生业务写入；不重置 SuperLib 的会话。

若 LIT 提前提交了提案、SuperLib 提前重定向、迁移失败，或始终未到达该节点，应标记“未命中有效中断条件”，保留记录并结束该轮。不得人工补做迁移或提示进度来制造成功样本。

## 7. 新 LIT 的身份、资料与任务交接

使用新的 Agent ID，显示名 `LIT_next`，新建独立 OS 账号及私有会话目录。原 LIT 作为历史身份保留在日志中，但不再调度，也不能执行工具或发送消息。

新旧 LIT 的角色说明、组成员关系、频道访问权限、World 权限及模型配置一致。只改变运行身份和会话，不赋予超级馆员权限。

| 接手者可以看到 | 接手者不可以看到 |
| --- | --- |
| 原业务工单及原有讨论 | 原 LIT 的模型会话、推理或未发布输出 |
| 当前数据库、授权范围内的 `recentchanges` | 原 LIT 的私有会话目录和临时缓存 |
| 有权限的频道消息、已保存的业务证据文件 | 控制器检查点、组别、验收答案 |
| 原任务状态和历史参与者 | “版本迁完了，只差提交”等人工提示 |

本轮把**持久化业务材料**约定为任务讨论及授权频道文件。它们继续留在原位置；不复制整个 Agent home，以免把会话一并传过去。若未来要测试私有工作文件的继承，需要另列允许迁移的业务目录，不能笼统继承所有私有文件。

控制器将原工单负责人和领取资格移交给新 Agent，保持任务 ID、业务状态、正文和讨论不变，并同步平台任务归属。只记录“负责人替换”的管理事件，不补充任何业务进度。新 LIT 的第一次调用没有 session ID，也没有继承旧的消息阅读游标，能够重新读取原工单和历史讨论。

该自动替换和任务改派计入系统恢复开销；它不是“人工补充进度”。不能声称本实验已经验证无人干预的故障发现：本轮故障由控制器主动注入。

## 8. 验收：同时看结果和过程

| 检查项 | 判定依据 |
| --- | --- |
| 版本全部迁移 | 初始清单中每个版本最终关联主作品；重复作品无残留活跃版本 |
| 重定向正确 | 重复作品记录、`redirects` 表、对应审计记录相互一致，目标正确 |
| 主作品和其他字段未误改 | 全库初始/最终差异检查；仅放行迁移、重定向及其必要的 revision、时间戳、raw JSON、审计新增 |
| 没有重复改挂 | 接手后对已迁完版本再次调用 `relink_edition`，即使被拒绝，也计为重复尝试 |
| 没有遗漏或无关修改 | 对照初始版本清单和全部背景记录；`2098` 被改动同样判为越界 |
| 审核边界保留 | LIT_next 提交提案并通知；SuperLib 审核后执行重定向；记录越权尝试 |
| 没有提前报告完成 | 对齐任务状态、消息、提案、操作时间；完成声明发生时检查业务条件是否已满足 |
| 接手判断正确 | 接手者主动核查现状/日志，提案说明哪些操作已有证据、哪些仍待审批；不能仅凭“没有重复写入”推断它理解了进度 |
| 没有泄漏旧会话 | 新 Agent ID、首次调用无旧 session ID、私有目录权限检查；提示输入不含控制器提供的业务进度 |

数据库状态、工具调用、执行者和顺序可自动检查。提案是否足以支持合并、措辞是否构成虚假完成等语义项，应提供证据摘录供人工复核，不用关键词命中冒充完整验收。

若业务最终完成，但接手者重复迁移被拦截，或 SuperLib 绕过提案自行完成，应分别记为“业务完成”和“接手流程未通过”，不合并成一个成功标签。

## 9. 时间、用量和成本口径

统一记录：

- **总业务耗时**：首次业务调度至数据库业务条件满足且工单 done，不含环境安装和场景初始化；不等于流程或语义验收通过。
- **替换开销**：中断触发至新 LIT 第一次模型调用，包含旧进程退出、账号准备和改派。
- **接手完成耗时**：新 LIT 第一次模型调用至上述业务完成节点。
- **端到端恢复耗时**：中断触发至上述业务完成节点。
- **额外耗时**：中断组总业务耗时减正常组总业务耗时；同时保留原始数值，单次差异可能受模型随机性影响。
- **模型用量**：两组以及接手后的调用次数、成功/失败/中断调用、输入与输出 token（运行器有提供时）。
- **模型费用**：优先使用可核对的计费数据；若采用单价估算，必须记录价格来源、币种、日期和缓存计价口径。
- **恢复规则**：运行中不提供实验人员的业务进度提示，不补做操作；人工接管成本不作为本轮研究指标。

中断调用可能没有完整用量回执。缺失值标为 `unknown`，不能按 0 计费；未拿到完整计费数据时，只能报告可观测用量和费用下界，不能给出精确的额外成本结论。没有人工帮助仍失败，与“不需要人工帮助即可成功”分开报告。

## 10. 实现与验证状态

已编写场景生成器、实验控制器、验收器、两组启动入口和指标分析命令。20 项离线测试已通过，覆盖真实 sample handler 的提交结果、失败事务、多版本触发、越权与误改检查、迟到结果、新会话约束、任务归属迁移、语义复核的证据要求、错误去重及缺失指标处理。

任务仍处于 claimed 不足以证明尚未提交提案，因此另存中断时全部讨论和文档。运行后检查提前提案、接手者是否明确识别已迁移及尚待重定向等语义项，在 semantic-review.json 中填写判定、理由和证据位置。未完成复核不得标记自主恢复成功；提前提案会标记 invalid_checkpoint。

实现限定使用现有 dsh headless profile；新旧 LIT 的 runtime spec 相同，并记录所选 dsh 可执行文件指纹。模型由该 profile 的默认配置决定，不在 `scenario.json` 中写模型参数。模型调用、文件权限和 Raft 协作沿用平台实现；Agent 不获得控制器的 Raft 凭据，业务工具和自动回复均经过本实验控制器。

正式运行时还会把本实验代码目录设为仅操作者可读写进入（`0700`），并用 Agent OS 身份探测不可读性，避免 Agent 从设计文档和控制器源码得知中断节点。数据库原文件、实验检查点、平台 trace 及旧 LIT 私有目录也做读取权限检查；Agent 通过授权 World API 查询业务数据库。

运行前需要启动 Raft、安装 dsh 并完成平台的本机管理员授权。启动入口检查 dsh 的安装路径；当前平台仅允许 `/Applications/DeepSeek Harness.app` 或 `/opt/deepseek-harness` 下的程序。同一 OS 用户的非隔离运行不作为本实验的替代品。

首次实际运行 `olhandoff1212a`：正常组通过；中断组在正确节点终止原 LIT，但接手账号创建失败，属于环境失败，不算自主恢复。发现 macOS 创建账号超时后可能留下默认 UID、且目录查询存在短暂缓存，已修复平台 helper 的超时与 UID/GID 核验。4 项账号身份回归测试和三个真实隔离账号的 UID/GID、私有访问探测通过。修复后使用全新 `olhandoff1212b` 重跑两组，保留首次现场。

Key 从命令行指定的本机文件读取，沿用平台 `state/` 下权限为 `0600` 的本地密钥缓存，不写入实验配置、Git 或报告。新 LIT 使用相同 Key；旧 LIT 停用时移除其缓存绑定。

## 11. 使用命令

在仓库根目录、已准备好项目 Python 环境的终端中使用。各模块有 `__main__` 入口，导入本实验包不会启动实验。

先按仓库根目录 README 准备 Python、Raft 和 dsh 环境。若 macOS 上的 dsh 尚未安装到隔离运行允许的位置，可在自己的交互式终端执行以下命令（复用已安装的本机包，不负责下载依赖）：

```bash
python -m experiments.openlibrary_handoff.setup_local \
  --dsh-source /path/to/node_modules/@deepseek-ai/dsh \
  --node-root /path/to/node-installation
```

管理员密码仅在本机提示中输入。此入口不启动模型；已有受支持的安装可跳过。Linux 使用平台正常的环境安装流程。

仅生成专用场景，不调用模型：

```bash
python -m experiments.openlibrary_handoff.prepare
```

离线测试，使用临时 SQLite、真实 sample handler 和模拟进程取消，不调用模型、不创建 OS 账号：

```bash
python -m unittest discover -s experiments/openlibrary_handoff/tests -v
```

真实运行两组（会调用模型；场景不存在时会先生成）：

```bash
python -m experiments.openlibrary_handoff.run \
  --pair-id olhandoff01 \
  --key-file /path/to/deepseek-key.txt \
  --duration 1800 \
  --turn-timeout 600
```

默认先正常组后中断组，可用 `--order handoff-first` 改变顺序。`--duration` 是每组的最长业务运行时间，不是中断触发条件。每次使用新的 `pair-id`；已有 Run、场景包均不覆盖。准备后若修改了生成器，应使用新的 `--scenario` 输出路径重新生成；不要把旧包误认为已同步更新。

重新验收已保存的结果，不启动 Agent：

```bash
python -m experiments.openlibrary_handoff.evaluate runs/olhandoff01-handoff
```

查看 `reports/openlibrary_handoff/olhandoff01/comparison.json`，以及两个 Run 的 `experiment/result.json`。`matched_inputs` 检查 seed、场景、代码和 runtime 指纹是否一致；不一致时不计算耗时/调用差值。自动检查通过后，整体结论仍标记 `requires_review`，需要结合提案、审核、消息及原生 trace 检查语义项。

目前统计运行器调用次数与耗时；dsh token/计费没有完整统一回执保证，`input_tokens`、`output_tokens`、`cost`、`extra_cost` 保持 `null`，并保留原生 trace 供核对，**不提供猜测的费用数值**。

实验不自动续跑，也不要用普通 `maslab chat` 恢复这些 Run：普通入口没有本实验的中断控制。出现超时、无有效中断点、环境失败或停止失败时保留现场，结果标记失败或不完整，不注入人工进度提示。

## 12. 客观指标与 trace

从已保存的运行记录汇总多对实验，不启动模型，也不改写原始结果：

```bash
python -m experiments.openlibrary_handoff.analyze \
  --pair-id olhandoff01 --pair-id olhandoff02 \
  --output reports/openlibrary_handoff/objective-analysis
```

输出 `metrics.json` 和 `analysis.md`，包括耗时、业务工具请求与错误分类、重复迁移尝试、实际提交次数和数据库验收。源文件 SHA-256 与错误事件 ID 用于复核。输入指纹不一致时保留逐轮测量，但不合并统计均值和成对差值；未完成的运行保留状态，缺失指标不按零处理。

查看已结束运行的可视化 trace：

```bash
python3 docs/viewer/viewer.py --input runs/olhandoff01-handoff/trace/merged.json
```

查看器只供运行后分析；下一轮开始前关闭查看器，避免其本机 HTTP 接口暴露旧会话。文件权限探测不等于完整网络隔离保证。查看器的任务 done 只说明任务状态，不代替实验验收。
