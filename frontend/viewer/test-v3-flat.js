const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const M = require('./trace-model.js');
const {extractMessageLinks, digest} = require('./message-links.js');

function event(type, t, data = {}, extra = {}) {
  return {
    event_id: extra.event_id || type + ':' + t,
    run_id: 'r',
    agent_id: extra.agent_id === undefined ? 'a' : extra.agent_id,
    channel_id: extra.channel_id || 'ch',
    type,
    occurred_at: new Date(t).toISOString(),
    data,
    ...extra,
  };
}

const projected = M.decorate(M.project([
  event('channel.observed', 1, {after: {id: 'task-ch', name: 'task-k1', kind: 'task', task_id: 'K1'}, channel_kind: 'task', channel_name: 'task-k1', platform_task_id: 'K1', target_id: 'task-ch'}, {event_id: 'obs-task', channel_id: 'task-ch', channel_kind: 'task', channel_name: 'task-k1', platform_task_id: 'K1'}),
  event('channel.observed', 2, {after: {id: 'gen', name: 'general', kind: 'collab', task_id: null}, channel_kind: 'collab', channel_name: 'general'}, {event_id: 'obs-collab', channel_id: 'gen', channel_kind: 'collab', channel_name: 'general'}),
  event('resource.service_called', 3, {op: 'doc.read', ok: true, mutated: false, resource_kind: 'document', target_keys: ['doc:public/guidelines.md']}, {event_id: 'doc-read'}),
  event('resource.service_called', 4, {op: 'doc.write', ok: true, mutated: true, resource_kind: 'document', target_keys: ['doc:private/DevA/notes.md']}, {event_id: 'doc-write'}),
  event('resource.service_called', 5, {op: 'ws.submit', ok: true, mutated: true, resource_kind: 'workspace', target_keys: ['ws:repo/a.patch']}, {event_id: 'ws-submit'}),
  event('resource.service_called', 6, {op: 'ws.fetch', ok: true, mutated: false, resource_kind: 'workspace', target_keys: ['ws:repo/a.patch']}, {event_id: 'ws-fetch'}),
  event('turn.prepared', 7, {workspace_roots: [{role: 'sandbox', path: '/runs/R/sandboxes/A'}]}, {event_id: 'turn'}),
  event('resource.service_called', 8, {op: 'file.upload', ok: true, mutated: true, resource_kind: 'file', target_keys: ['deliveries/report.csv'], details: {file_id: 'deliveries/report.csv'}}, {event_id: 'file-upload'}),
  event('resource.service_called', 9, {op: 'ws.merge', ok: false, mutated: true, resource_kind: 'workspace', error_code: 'CONFLICT', target_keys: ['ws:proj']}, {event_id: 'ws-merge'}),
  event('workspace.fs_changed', 10, {
    workspace: 'proj', actor: 'DevA', created: [], modified: ['shared.py'], deleted: [],
    changes: [{path: 'shared.py', action: 'modified', actor: 'DevA', workspace: 'proj'}],
    concurrency_signals: [{type: 'stale_overwrite', key: 'ws_shared:proj/shared.py', workspace: 'proj', path: 'shared.py'}],
  }, {event_id: 'ws-fs-changed'}),
]));
assert.equal(projected.items.find(item => item.e.event_id === 'obs-task').label, 'Task Channel · task-k1 · K1');
assert.equal(projected.items.find(item => item.e.event_id === 'obs-collab').label, 'Collaboration Channel · general');
assert.equal(projected.items.find(item => item.e.event_id === 'doc-read').label, 'Public document read · doc.read');
assert.equal(projected.items.find(item => item.e.event_id === 'doc-write').label, 'Private document write · doc.write');
assert.equal(projected.items.find(item => item.e.event_id === 'ws-submit').label, 'Workspace artifact submission · ws.submit');
assert.equal(projected.items.find(item => item.e.event_id === 'ws-fetch').label, 'Workspace artifact fetch · ws.fetch');
const upload = projected.items.find(item => item.e.event_id === 'file-upload');
assert.equal(upload.label, 'Controlled Files write · file.upload');
assert.equal(upload.cat, 'file_write');
const merge = projected.items.find(item => item.e.event_id === 'ws-merge');
assert.equal(merge.label, 'Controlled Workspaces write · ws.merge');
assert.ok(merge.statuses.some(s => s.label === 'Rejected/conflict: CONFLICT' && s.tone === 'warning'), 'ws.merge CONFLICT stays a warning');
const fsChanged = projected.items.find(item => item.e.event_id === 'ws-fs-changed');
assert.equal(fsChanged.label, 'Workspace change · proj · DevA · ~1');
assert.equal(fsChanged.cat, 'file_write');
assert.ok(fsChanged.statuses.some(s => s.label.includes('stale_overwrite') && s.tone === 'warning'), 'workspace.fs_changed surfaces concurrency_signals');
assert.equal(projected.items.some(item => item.e.event_id === 'turn'), false, 'turn preparation stays off the timeline');

const historical = M.decorate(M.project([
  event('context.prepared', 10, {channel_name: 'support-desk', parent_channel_id: 'c', thread_id: null, target_id: 'c'}, {event_id: 'v2-ctx', channel_id: 'c'}),
  event('channel.observed', 11, {after: {id: 'c', name: 'support-desk', type: 'private', parentChannelId: null}}, {event_id: 'v2-obs', channel_id: 'c'}),
  event('world.tool_called', 12, {op: 'get_order_details', ok: true, mutated: false, target_keys: ['orders:1']}, {event_id: 'v2-world'}),
  event('message.sent', 13, {content: 'hi', receipt: {messageId: 'm'}, parent_channel_id: 'c', thread_id: null}, {event_id: 'v2-msg', channel_id: 'c'}),
]));
assert.ok(historical.items.length >= 3);
assert.equal(historical.items.find(item => item.e.event_id === 'v2-obs').label, 'Channel observed · support-desk');
assert.equal(historical.items.find(item => item.e.event_id === 'v2-world').label, 'Service resource query · get_order_details');
assert.equal(historical.items.find(item => item.e.event_id === 'v2-msg').cat, 'message_send');

(async () => {
  const send = event('message.sent', 20, {receipt: {messageId: 'm'}, content: 'report'}, {event_id: 'sent', channel_id: 'c', invocation_id: 'i1'});
  const saved = event('result.saved', 19, {result_id: 'result'}, {event_id: 'saved', channel_id: 'c', invocation_id: 'i1'});
  const observed = event('message.received', 21, {message_id: 'm', sender: 'a', sender_type: 'agent', content: 'report'}, {event_id: 'obs', channel_id: 'c', agent_id: null, invocation_id: null});
  const context = event('context.prepared', 22, {message_slice: {included: [{message_id: 'm', seq: 1, content_sha256: await digest('report')}], dropped_message_ids: []}}, {event_id: 'ctx', channel_id: 'c', agent_id: 'b', invocation_id: 'i2'});
  const graph = await extractMessageLinks([saved, send, observed, context], [{receipt: {result_id: 'result', server_message_id: 'm', channel_id: 'c', agent_id: 'a', content_sha256: await digest('report')}}]);
  assert.equal(graph.messages[0].status, 'Recovered');
  assert.equal(graph.links[0].source_invocation_id, 'i1');

  const runs = [
    path.resolve(__dirname, '../../runs/TauRetailRun2/trace/merged.json'),
    path.resolve(__dirname, '../../runs/OLSampledRun3/trace/merged.json'),
  ];
  for (const file of runs) {
    if (!fs.existsSync(file)) continue;
    const data = JSON.parse(fs.readFileSync(file, 'utf8'));
    const view = M.project(data.events);
    assert.equal(view.stats.raw, data.events.length);
    assert.ok(view.events.length > 0);
    await extractMessageLinks(data.events);
    console.log('PASS: historical merged.json projects', file, view.events.length);
  }
  console.log('PASS: v3 flat task and collab channels, doc/file/ws labels, workspace.fs_changed, v2 traces still project');
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
