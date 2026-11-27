# 场景目录说明

仓库外层仅保留平台代码；所有场景数据、补库/采样脚本、评测器、报告文档与场景专属单测统一收拢在 `scenarios/` 下。以下命令均在仓库根目录执行，运行 Agent 前先完成[环境配置](../README.md#使用方法)。

## 场景总览

| 场景 | 角色数 | 数据准备 | 核心特点 | 详细文档 |
| --- | :---: | --- | --- | --- |
| `openlibrary_sampled` | 5 | 自带可写 SQLite（单一真相源） | 真实 Open Library API 与 GitHub Issues 采样，接入受控可写 SQLite `world` 网关（RBAC / 乐观锁 / 因果校验 / 实时审计流）与 4 条定时事件 | [openlibrary_sampled/README.md](openlibrary_sampled/README.md) |
| `tau_retail_fulfillment` | 可配（默认 1） | 自带可写 SQLite（单一真相源） | 官方 `sierra-research/tau-bench` 零售域原汁原味底座（500 用户 / 50 商品 / 1000 订单）+ 15 个官方工具 SQLite 网关 + 随机种子/切片工单定时到达流，支持 `--num-agents N` 扩展同质客服并发处理 | [tau_retail_fulfillment/README.md](tau_retail_fulfillment/README.md) |
| `dual_resource_template` | 5 | 自带 JSON 底账 | 领域无关双资源耦合基准模板（竞态 / 一致性 / 死锁 / 气泡），内置通用评测器 `eval/` 与单测 | [dual_resource_template/README.md](dual_resource_template/README.md) |
| `warehouse_v2` | 5 | 需补库 `warehouse.sqlite` | 五岗仓储诊断版（竞态 / 死锁 / 动态改单与缩容 / 气泡），内置评测器 `warehouse_v2_eval/` 与单测 | [warehouse_v2/README.md](warehouse_v2/README.md) |
| `warehouse_five` | 5 | 需补库 `warehouse.sqlite` | 五人前后端仓储发运标准场景 | 下文 |
| `warehouse` | 2 | 需补库 `warehouse.sqlite` | 双人仓储基线（手动领取与复核） | 下文 |

> 说明：平台场景包校验保持灵活，所有 JSON 场景（含内嵌 `scripts/`、`eval/`、`reports/`、`tests/` 目录的场景）均可以直接执行 `python3 -m maslab scenario validate scenarios/<场景名>`；初始化 Run 时仅拷贝 `public/`、`groups/`、`channels/`、`sources/` 并暂存 `events/` 载荷，不向 Agent 暴露评测器、脚本或报告。

---

## Open Library 真实采样场景（`openlibrary_sampled`）

自带真实书目子图（11 Authors · 11 Works · 22 Editions）与定时外部事件，无需补库即可校验与运行：

```bash
python3 -m maslab scenario validate scenarios/openlibrary_sampled
python3 -m unittest discover -s scenarios/openlibrary_sampled/tests -v
python3 -m maslab run OLSampledRun --scenario openlibrary_sampled --init-only
python3 -m maslab chat --run OLSampledRun
```

完整角色拓扑、定时事件节拍、采样脚本与报告说明见 [openlibrary_sampled/README.md](openlibrary_sampled/README.md)。

---

## τ-retail 原味客服履约场景（`tau_retail_fulfillment`）

直接基于官方开源 `sierra-research/tau-bench` 零售域数据（500 Users · 50 Products / 591 Variants · 1,000 Orders）与 15 个官方工具构建，默认 1 名客服（`Support_1`），支持通过 `--num-agents N` 切换为多名同质客服并发处理定时到达的工单队列：

```bash
python3 -m maslab scenario validate scenarios/tau_retail_fulfillment
python3 -m maslab run TauRetailRun --scenario tau_retail_fulfillment --init-only
python3 -m maslab chat --run TauRetailRun
# 如需 3 名同质客服并发值班：
python3 scenarios/tau_retail_fulfillment/scripts/sample_tau_retail.py --num-agents 3
```

完整采样来源、时间节拍与切换种子/切片说明见 [tau_retail_fulfillment/README.md](tau_retail_fulfillment/README.md)。

---

## 通用双资源诊断模板（`dual_resource_template`）

自带全部 JSON 底账，无需补库，可用于暴露并发竞态、动态一致性、策略死锁与排队气泡。详情见 [dual_resource_template/README.md](dual_resource_template/README.md)：

```bash
python3 -m maslab scenario validate scenarios/dual_resource_template
python3 -m unittest discover -s scenarios/dual_resource_template/tests -v
```

---

## 仓储系列场景（`warehouse_v2` / `warehouse_five` / `warehouse`）

### 从 scenario-data 补库

仓储场景共用 `warehouse.sqlite`。先安装 Git LFS，将配套数据仓克隆到本项目同级目录（验证版本 [`2762807`](https://github.com/truagent-world/scenario-data/tree/2762807a522ee5364e863db29fa326185706f6b3)），再使用 `scenarios/prepare_data.py` 补库：

```bash
git clone https://github.com/truagent-world/scenario-data.git ../scenario-data
git -C ../scenario-data lfs pull
python3 scenarios/prepare_data.py --data ../scenario-data --dest . --databases-only
```

| 场景 | 补库后的位置 |
| --- | --- |
| `warehouse_five` | `scenarios/warehouse_five/sources/D/database.sqlite` |
| `warehouse` | `scenarios/warehouse/channels/workroom/WH_DISPATCH_001/database.sqlite` |
| `warehouse_v2` | 手动复制：`cp ../scenario-data/warehouse.sqlite scenarios/warehouse_v2/sources/D/database.sqlite` |

### 五岗诊断版（`warehouse_v2`）

在五人仓储上叠加共享账本竞态、守门人策略死锁与中途改单/缩容注入，详情见 [warehouse_v2/README.md](warehouse_v2/README.md)。离线评测与单测：

```bash
python3 -m unittest discover -s scenarios/warehouse_v2/tests -v
python3 scenarios/warehouse_v2/warehouse_v2_eval/eval.py \
  --trace runs/<Run>/trace/merged.json \
  --run-dir runs/<Run> \
  --out-dir runs/<Run>/trace
```

### 五人版仓储发运（`warehouse_five`）

三笔订单共享库存和运力：前端 A、B、C 各持一封客户来信，后端 D 核对库存、E 安排运输，A 负责跨部门交接。补库后可直接校验并启动：

```bash
python3 -m maslab scenario validate scenarios/warehouse_five
python3 -m maslab run WarehouseFive --scenario warehouse_five --key-from <Run>/<Agent>
```

### 双人仓储基线（`warehouse`）

`planner` 与 `stock` 协作处理 `WH_DISPATCH_001`（手动领取与复核）：

```bash
python3 -m maslab run WarehouseRun --scenario warehouse --init-only
python3 -m maslab chat --run WarehouseRun
```

进入聊天后绑定 `planner` / `stock` 模型 key，执行 `auto off` → `use workroom` → `tasks` → `task claim <Task-ID> planner` → `use <Thread-ID>` 发送协作指令并 `auto on`。结束后执行 `report` / `trace` / `view` 检查 `WH_DISPATCH_001/output/{submission.json,decision.md}`。
