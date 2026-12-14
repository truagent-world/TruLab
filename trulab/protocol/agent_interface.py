"""Agent-facing syntax and effects of TruLab tools, independent of any scenario."""

from __future__ import annotations

from trulab.protocol.task_machine import PHASES


# The key is the actual tools.py action. A turn explicitly selects its surface.
TOOL_USAGE = {
    "channels": "# 可访问的频道名和 ID",
    "read": "<频道> [--after <序号>] [--limit <条数>]",
    "send": "<频道> (--message <正文> | --message-file <路径>) --request-id <ID>",
    "channel-open": "--members <Agent名或ID列表> --topic <主题> --request-id <ID>",
    "list": "[--status <状态>] [--phase <相位>] [--eligible-only]  # 任务详情，领取资格与未分配状态分开过滤",
    "task-schema": "# 状态和动作定义，含 from、to、by、is_claim、has_guard",
    "create": "--title <标题> (--instruction <说明> | --instruction-file <路径>) "
              "(--assignee <Agent名或ID> | --eligible <选择器列表>) --request-id <ID> [--tags <标签列表>] [--template <模板>]",
    "transition": "<任务ID> <动作名> [--note <备注>]",
    "world": """<操作名> [--params '{"参数名":"值"}' | --params-file <路径>]""",
}


def interface_lines(tool, *, claim=False, adhoc="off", world=False, git=False, archived=False):
    """Describe the exposed CLI and return channel without choosing a workflow."""
    actions = ["list", "task-schema", "transition"]
    if not claim:
        actions = ["channels", "read", "send", *actions, "create"]
        if adhoc != "off":
            actions.append("channel-open")
        if world:
            actions.append("world")
    example = "world help" if "world" in actions else "task-schema"
    yield f"工具按进程身份识别调用者。Shell 示例中的命令前缀到 tools.sock 为止，后面是动作和参数。\n{tool} {example}"
    yield "尖括号表示占位符，方括号表示可选项，| 表示二选一。"
    for action in actions:
        yield f"- {action} {TOOL_USAGE[action]}"
    yield f"任务相位可取 {'、'.join(PHASES)}。“动作名 → 目标状态”表示转换方向，执行时会重新校验。"
    yield "工具回包为 JSON。成功时 ok=true，数据在 result。失败时 ok=false，原因在 error，可能附 code 和 details。"
    if claim:
        yield ("本轮仅支持上述查询和 is_claim=true 的 transition。只有成功的 transition 才会领取任务。"
               "最终文本（含 NO_REPLY）不会发到频道。")
        return

    yield "列表用逗号分隔。选择器支持 agent:名称、group:组名、'*'。含空格的参数需加引号，文件参数用 - 表示标准输入。"
    yield "--request-id 为 1–128 字符。同一请求重试复用原 ID，目标或内容变化需用新 ID。"
    yield "本 Run 的 Agent 通过频道互发消息。频道可用名称或 ID，正文中的 @handle 表示提及。"
    yield "channels 会标明归档状态。已归档的频道可以 read，不能 send。"
    yield "read 返回序号大于 after 的消息。after 非负，默认 0。limit 为 1–100，默认 50。"
    yield "has_more=true 表示还有消息，下一页的 --after 取本页 last_seq。"
    yield "send_held 表示频道有未读更新，本次未发出。send 使用目标频道的已读进度，read 可推进该进度。"
    if "channel-open" in actions:
        scope = "与你有共同频道的成员" if adhoc == "shared_peers" else "本 Run 的其他 Agent"
        yield f"临时频道自动加入创建者，至少另含一人，邀请范围为{scope}。主题上限为 200 字符。"
    if "world" in actions:
        yield "world help 返回当前身份可用的操作和参数。--params 只接受 JSON 对象，省略时为 {}。"
        if git:
            yield ("Git 操作使用 workspace 参数。ws.diff 比较提交，ws.sync 更新 origin 的远端跟踪引用，"
                   "ws.merge 将本地提交合入共享仓库，要求工作区无未提交改动。")
    if archived:
        yield "本轮最终文本不会发布。若发现需要跟进的问题，可用 send 联系其他有权限的未归档频道。"
        return
    yield ("频道轮的最终输出不改变任务状态。若频道在本轮结束前归档，最终文本不会发布。"
           "单独输出 NO_REPLY 不发言。"
           "本轮没有通过 send 新发消息时，普通文本会自动发往当前频道，否则普通文本不再发布。")
    yield ("显式发布到当前频道的格式如下。仅最后一个 raft-send 代码块的正文生效，即使本轮已用 send。\n"
           "```raft-send\n正文\n```")
