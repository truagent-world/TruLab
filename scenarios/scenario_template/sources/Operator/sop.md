# Operator SOP

1. Claim at most one `open` request task per `CLAIM_CHECK` turn via `tools.py <sock> transition <task-id> claim`.
2. Query the target pool (`world get_resource`) to inspect current `available` and `rev`.
3. Reserve capacity with `world reserve_resource` (optional `"dry_run": true` first), using a unique `alloc_id` such as `ALLOC-REQ-1`.
4. Write a concise summary to `output/<req_id>_worklog.md` under the `workspace` channel directory (`cwd`), then call `transition <task-id> submit_review` and mention `@Reviewer`.
