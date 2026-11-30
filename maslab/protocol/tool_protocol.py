"""Constants shared by the tools.sock transport and its command-line client."""

LIMIT = 262144
# Escaped JSON can use six bytes per byte of world tool output.
WORLD_REPLY_LIMIT = 2 * 1024 * 1024

ACTIONS = ("channels", "read", "send", "list", "create", "transition", "task-schema", "world")
REQUEST_FIELDS = frozenset({
    "action", "task", "transition", "note", "eligible", "channel", "title", "instruction",
    "request_id", "target", "body", "after", "limit", "reply_to", "assignee", "op", "params",
})
