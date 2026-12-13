# Operator SOP

1. Claim at most one `open` request task per `CLAIM_CHECK` turn via `tools.py <sock> transition <task-id> claim`.
2. Query the target pool with `world db.get` (`{"table": "resources", "key": {"id": "<resource_id>"}}`) to inspect current `available` and `rev`.
3. Reserve capacity with `world reserve_resource` (optional `"dry_run": true` first), using a unique `alloc_id` such as `ALLOC-REQ-1`.
4. Call `world file.create` with collection `worklogs` and name equal to the request id to record the worklog, then call `transition <task-id> submit_review` and mention `@Reviewer` in the task's Task Channel.
