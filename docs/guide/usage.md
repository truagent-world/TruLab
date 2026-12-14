# Token 统计口径

每次导出 Trace 时，平台都会更新 `runs/<id>/usage.json`。在 **Quick Start → Run** 中，运行条显示最新快照。展开已保存 Run 的 Token 行可查看明细，在 **Other Artifacts** 中可下载 JSON。批跑结果中每个 Run 的 `usage` 包含同样的统计。

## 查看和比较实验

```bash
python3 -m maslab runs list
python3 -m maslab runs show DemoRun
python3 -m maslab report DemoRun
```

`report` 从已有的合并轨迹和控制器事件生成 `report.md` 和 `usage.json`，不调用模型。若历史 dsh 记录需要从原生会话补齐，可先执行 `python3 -m maslab trace DemoRun`。

| 字段 | 含义 |
| --- | --- |
| `input_tokens` | 非缓存输入 |
| `cache_read_tokens` | 缓存读取 |
| `cache_write_tokens` | 缓存写入 |
| `output_tokens` | 输出 |
| `total_tokens` | 以上四项之和 |

混用多个模型时，查看 `by_model` 下按 `provider/model` 分开的明细。同名模型在不同服务商下分别统计。没有记录服务商或模型时，对应名称显示为 `unknown`。

比较各组结果前，先看 `partial`。若为 `true`，说明轨迹或用量记录不完整。`metered / records` 表示有有效 Token 数据的记录数与总记录数。没有有效数据时，JSON 中的用量为 `null`，页面显示横线。

## 计数与去重

推理 Token 已包含在输出时不重复加总。dsh 使用 assistant/message，Pi 使用助手 message_end。计入工具循环、重试以及失败前已观察到的回复，不重复累计流式片段、回合汇总和原生会话副本。

`by_agent`、`by_model`、`by_task` 分别从不同角度统计同一批记录。任务按 `platform_task_id` 归属，未绑定任务的协作开销单列在 `unknown` 下。不同维度不可相加。一次执行可以有多次模型回复。若某次执行没有观察到任何回复或用量记录，只记为一次 `missing_attempts`。

### 自定义 command Runtime

可在最终 result 前每次模型请求输出一条 JSONL 用量记录。请发送增量，避免将会话累计值当作本次消耗。

```json
{"type":"usage","provider":"example","model":"my-model","usage":{"input":120,"cacheRead":30,"cacheWrite":0,"output":20}}
{"type":"result","status":"completed","text":"NO_REPLY"}
```

也可将 provider、model 和 usage 放在唯一的 result 上，作为本轮合计。有明细时忽略 result 上的重复汇总。`input` 仅指非缓存输入。使用 OpenAI 格式的 `prompt_tokens` 时，其中的 `prompt_tokens_details.cached_tokens` 会先从普通输入中扣除。
