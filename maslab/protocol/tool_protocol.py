from __future__ import annotations

"""Constants shared by the tools.sock transport and its command-line client."""

LIMIT = 262144
# Escaped JSON can use six bytes per byte of world tool output.
WORLD_REPLY_LIMIT = 2 * 1024 * 1024

ACTIONS = (
    "channels",
    "channel-open",
    "read",
    "send",
    "list",
    "create",
    "transition",
    "task-schema",
    "world",
)
# list --status / --phase / --eligible-only travel in params.
# create uses eligible as a selector list and never together with assignee.
REQUEST_FIELDS = frozenset({
    "action",
    "task",
    "transition",
    "note",
    "eligible",
    "assignee",
    "title",
    "instruction",
    "request_id",
    "target",
    "body",
    "after",
    "limit",
    "op",
    "params",
    "members",
    "topic",
    "tags",
    "template",
})
