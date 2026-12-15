"""Agent-facing syntax and effects of TruLab tools, independent of any scenario."""

from __future__ import annotations

from trulab.protocol.task_machine import PHASES


# The key is the actual tools.py action. A turn explicitly selects its surface.
TOOL_USAGE = {
    "channels": "# Accessible channel names and IDs",
    "read": "<channel> [--after <seq>] [--limit <count>]",
    "send": "<channel> (--message <text> | --message-file <path>) --request-id <ID>",
    "channel-open": "--members <agents> --topic <topic> --request-id <ID>",
    "list": "[--status <status>] [--phase <phase>] [--eligible-only]  # task details; eligibility and unassigned status filter independently",
    "task-schema": "# state and action definitions, including from, to, by, is_claim, has_guard",
    "create": "--title <title> (--instruction <text> | --instruction-file <path>) "
              "(--assignee <agent> | --eligible <selectors>) --request-id <ID> [--tags <tags>] [--template <template>]",
    "transition": "<task-id> <action> [--note <note>]",
    "world": """<op> [--params '{"key":"value"}' | --params-file <path>]""",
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
    yield f"Calls are identified by process identity. The command prefix ends at tools.sock; actions and arguments follow.\n{tool} {example}"
    yield "Angle brackets mark placeholders, square brackets optional parts, and | marks alternatives."
    for action in actions:
        yield f"- {action} {TOOL_USAGE[action]}"
    yield f"Task phases are {', '.join(PHASES)}. \"action → target state\" shows the transition direction; it is re-validated at execution time."
    yield "Tool replies are JSON. On success ok=true with data in result. On failure ok=false with the reason in error, optionally with code and details."
    if claim:
        yield ("This turn supports only the queries above and transitions with is_claim=true. "
               "Only a successful transition claims a Task. Final text (including NO_REPLY) is not posted to the channel.")
        return

    yield "Lists are comma-separated. Selectors support agent:<name>, group:<name>, and '*'. Quote arguments containing spaces; use - as a file argument for stdin."
    yield "--request-id is 1–128 characters. Reuse the same ID when retrying a request; use a new ID if the target or content changes."
    yield "Agents in this Run exchange messages through channels. Channels accept a name or ID; @handle in a message mentions an Agent."
    yield "channels shows archive status. Archived channels are read-only: read is allowed, send is not."
    yield "read returns messages with seq greater than after. after is non-negative and defaults to 0. limit is 1–100 and defaults to 50."
    yield "has_more=true means more messages exist; use this page's last_seq as --after for the next page."
    yield "send_held means the channel has unread updates and the send was not delivered. send uses the target channel's read progress; read advances it."
    if "channel-open" in actions:
        scope = "members who share a channel with you" if adhoc == "shared_peers" else "other Agents in this Run"
        yield f"Ad-hoc channels automatically include the creator and at least one other member; invites are limited to {scope}. Topics are limited to 200 characters."
    if "world" in actions:
        yield "world help returns the operations and parameters available to your identity. --params accepts only a JSON object and defaults to {}."
        if git:
            yield ("Workspace operations take a workspace parameter. ws.diff compares commits, ws.sync updates the remote tracking ref for origin, "
                   "and ws.merge merges local commits into the shared repository; it requires a clean workspace.")
    if archived:
        yield "Final text this turn is not published. To follow up on an issue, use send to contact another accessible non-archived channel."
        return
    yield ("Final output in a channel turn does not change Task state. If the channel is archived before the turn ends, final text is not published. "
           "Outputting NO_REPLY alone posts nothing. "
           "If you did not send a new message with send this turn, plain text is posted automatically to the current channel; otherwise plain text is not published.")
    yield ("To publish explicitly to the current channel, use the format below. Only the body of the last raft-send block takes effect, even if you already used send this turn.\n"
           "```raft-send\ntext\n```")
