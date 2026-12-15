import assert from 'node:assert/strict';
import {readFileSync, readdirSync, statSync, existsSync} from 'node:fs';
import {openLibraryDraft, draftFromBundle, hydrateDraft, commitCustomCodeMerge} from '../frontend/builder/bundle.mjs';
import {
  emptyDraft, uid, validate, serialize, buildManifest, buildPackageBytes, zipBytes, unzipEntries,
  showTaskGallery, presetManifestEligible, saveTargetModes, caseParent, allAgents, noAgents,
  pruneCustomCodeResidual, quickStartCatalog, selectTask, taskCards,
} from '../frontend/builder/model.mjs';
import {
  applyCustomCodeOverrides, buildCurrentCustomCodePy, clearCustomCode, extractHandlerSummary, parseCustomCode, renderCustomCodeTemplate,
  stripOverridesFromPython, detectCustomCodeConflicts,
} from '../frontend/builder/custom-code.mjs';
import {renderCodePanel, definedInCodeForStep} from '../frontend/builder/code-view.mjs';
import {residualOverrides, hasNonDefaultCustomCode} from '../frontend/builder/residual.mjs';
import {displayAgentName} from '../frontend/builder/agent-labels.mjs';

const root = new URL('../', import.meta.url);
const read = path => readFileSync(new URL(path, root), 'utf8');
const manifest = JSON.parse(readFileSync(new URL('scenarios/openlibrary_sampled/scenario.json', root)));
const bundled = JSON.parse(readFileSync(new URL('frontend/builder/presets/openlibrary/manifest.json', root)));

class MemoryFile {
  constructor(name, content) {
    this.name = name;
    this.bytes = typeof content === 'string' ? new TextEncoder().encode(content) : new Uint8Array(content);
    this.size = this.bytes.length;
  }
  async arrayBuffer() {
    return this.bytes.buffer.slice(this.bytes.byteOffset, this.bytes.byteOffset + this.bytes.byteLength);
  }
  async text() { return new TextDecoder().decode(this.bytes); }
}

function zipNames(bytes) {
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  let eocd = -1;
  for (let index = bytes.length - 22; index >= 0; index -= 1) {
    if (view.getUint32(index, true) === 0x06054b50) { eocd = index; break; }
  }
  assert.ok(eocd >= 0, 'ZIP has an end-of-central-directory record');
  const count = view.getUint16(eocd + 10, true);
  let offset = view.getUint32(eocd + 16, true);
  const names = [];
  for (let index = 0; index < count; index += 1) {
    assert.equal(view.getUint32(offset, true), 0x02014b50);
    const length = view.getUint16(offset + 28, true);
    const extra = view.getUint16(offset + 30, true);
    const comment = view.getUint16(offset + 32, true);
    names.push(new TextDecoder().decode(bytes.subarray(offset + 46, offset + 46 + length)));
    offset += 46 + length + extra + comment;
  }
  return names;
}

function zipRead(bytes, target) {
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  let eocd = -1;
  for (let index = bytes.length - 22; index >= 0; index -= 1) {
    if (view.getUint32(index, true) === 0x06054b50) { eocd = index; break; }
  }
  assert.ok(eocd >= 0);
  const count = view.getUint16(eocd + 10, true);
  let offset = view.getUint32(eocd + 16, true);
  for (let index = 0; index < count; index += 1) {
    const length = view.getUint16(offset + 28, true);
    const extra = view.getUint16(offset + 30, true);
    const comment = view.getUint16(offset + 32, true);
    const name = new TextDecoder().decode(bytes.subarray(offset + 46, offset + 46 + length));
    if (name === target) {
      const localOffset = view.getUint32(offset + 42, true);
      const nameLength = view.getUint16(localOffset + 26, true);
      const extraLength = view.getUint16(localOffset + 28, true);
      const size = view.getUint32(offset + 20, true);
      const start = localOffset + 30 + nameLength + extraLength;
      return new TextDecoder().decode(bytes.subarray(start, start + size));
    }
    offset += 46 + length + extra + comment;
  }
  return null;
}

function customDraft() {
  const draft = emptyDraft();
  draft.title = 'Release Lab';
  draft.briefing = 'Ship the release together.';
  draft.agents = [
    {id: 'a1', name: 'Editor', role: 'Drafts the release notes.', groups: [], enabled: true, poolCount: 1},
    {id: 'a2', name: 'Reviewer', role: 'Reviews the draft.', groups: [], enabled: true, poolCount: 1},
  ];
  draft.tasks = [{
    id: 't1', title: 'Draft release notes', instruction: 'Write the release notes.',
    acceptance: '', assignment: 'eligible', assigneeId: '', allAgents: true, agentIds: [],
    collectFile: false, deliveryName: 'report.md',
  }];
  return draft;
}

function loadBundle(name, options = {}) {
  const {bundle, assets} = localBundle(name, options);
  const uploads = new Map();
  const draft = draftFromBundle(bundle, assets, uploads);
  return {draft, bundle, assets, uploads};
}

const CUSTOM_CODE_SOURCE = `OVERRIDES = {
    "briefing": "Custom Code briefing.",
    "agents": [{"name": "CodedEditor", "role": "Writes the coded draft.", "groups": ["staff"]}],
    "world": {
        "database": {"db": "world/app.sqlite", "defaults": {"read_by": ["*"]}, "tables": {"tickets": {"read_by": ["*"], "write_by": ["group:staff"], "concurrency": {"mode": "optimistic", "version_column": "rev"}}}},
        "files": {"collections": {"reports": {
            "prefix": "reports/",
            "read_by": ["*"],
            "create_by": ["*"],
            "write_by": ["*"],
            "allowed_extensions": [".md"],
            "concurrency": {"mode": "optimistic"},
        }}},
    },
    "task_machine": {
        "max_claims_per_turn": 2,
        "states": {"open": {"phase": "unassigned"}, "done": {"phase": "terminal"}},
        "transitions": {"finish": {"from": ["open"], "to": "done"}},
    },
    "channels": [{"name": "code-room", "members": ["*"]}],
    "default_channel": False,
    "events": [{"id": "kickoff", "trigger": {"type": "at", "seconds": 5}, "actions": [
        {"type": "world_call", "op": "ingest_entities", "payload_src": "events/seed.jsonl"},
        {"type": "task_transition", "transition": "finish"},
    ]}],
}

from trulab.world_sdk import WorldHandler, action, guard

class Groups:
    STAFF = "group:staff"

class CustomWorld(WorldHandler):
    @guard(summary="At least one record exists")
    def has_record(self, record_id: str) -> bool:
        return True

    @action(roles=[Groups.STAFF], dry_run=False, summary="Ingest one record")
    def ingest_record(self, record_id: str) -> dict:
        return {}
`;

// --- Static preset ---------------------------------------------------------
assert.deepEqual(bundled.manifest, manifest, 'Static preset must match the backend scenario');
for (const file of bundled.files) {
  assert.deepEqual(readFileSync(new URL('frontend/builder/presets/openlibrary/' + file, root)),
    readFileSync(new URL('scenarios/openlibrary_sampled/' + file, root)), file);
}

// --- Open Library preset ---------------------------------------------------
{
  const {bundle, assets} = localBundle('openlibrary_sampled');
  const files = new Map([['database', new MemoryFile('openlibrary.sqlite', 'SQLite format 3\0')]]);
  const draft = draftFromBundle(bundle, assets, files);
  assert.deepEqual(validate(draft, files), []);
  assert.equal(presetManifestEligible(draft), true);
  assert.equal(showTaskGallery(draft), true);
  assert.equal(showTaskGallery(customDraft()), false);
  assert.deepEqual(draft.agents.map(agent => displayAgentName(draft.scenarioRef, agent.name)),
    ['Catalog Editor', 'Librarian', 'Lead Librarian', 'Import Analyst', 'Data Engineer']);
  assert.equal(displayAgentName('openlibrary_sampled/baseline', 'LIT'), 'Librarian');
  assert.equal(displayAgentName('other', 'LIT'), 'LIT');
  assert.equal(draft.libraryTasks.length, 6);
  for (const task of draft.libraryTasks) {
    assert.ok(task.title.length <= 48 && !/\[|#|\/authors\/|[\u4e00-\u9fff]/.test(task.title), task.title);
  }
  const result = serialize(draft, files);
  assert.equal(result.schema_version, '3.0');
  assert.ok(!('outputs' in result) && !('groups' in result.config));
  assert.deepEqual(result.config.world, manifest.config.world);
  assert.deepEqual(result.config.agents, manifest.config.agents);
  assert.deepEqual(result.config.channels, manifest.config.channels);
  assert.deepEqual(result.config.task_machine, {...manifest.config.task_machine, max_claims_per_turn: 1});
  assert.deepEqual(result.config.tasks, manifest.config.tasks.map((task, index) => ({...task, ref: 'initial-' + index})));
  assert.deepEqual(result.config.events, manifest.config.events.map(event => ({...event, blocking: true,
    actions: event.actions.map((action, index) => action.type === 'task_create' ? {...action, ref: event.id + '-' + index} : action)})));
  assert.ok(!JSON.stringify(result).includes('world list_changes'));
  const timedTask = draft.tasks.pop();
  const edited = serialize(draft, files);
  assert.ok(!edited.config.events.flatMap(event => event.actions).some(action => action.title === timedTask.title));
  assert.equal(edited.config.events.length, 3);
  draft.tasks[0].title = 'My edited task';
  for (const task of draft.libraryTasks) selectTask(draft, task.id, false);
  assert.ok(validate(draft, files).some(error => error.message === 'Select at least one task.'));
  for (const task of draft.libraryTasks) {
    selectTask(draft, task.id, true);
    assert.deepEqual(validate(draft, files), []);
    const {tasks, events} = buildManifest(draft, files).config;
    assert.deepEqual([...tasks, ...events.flatMap(event => event.actions.filter(a => a.type === 'task_create'))].map(t => t.ref), [task.id]);
    assert.equal(events.length, task.id.startsWith('initial-') ? 0 : 1);
    assert.ok(events.every(event => event.blocking && event.actions.some(a => a.type === 'world_call')));
    selectTask(draft, task.id, false);
  }
  for (const index of [4, 0, 2]) selectTask(draft, draft.libraryTasks[index].id, true);
  assert.equal(taskCards(draft).length, 6);
  assert.equal(draft.tasks[0].title, 'My edited task');
  assert.equal(buildManifest(draft, files).config.events.length, 2);
}

// --- Custom scenario, assignment, delivery --------------------------------
{
  const draft = customDraft();
  assert.deepEqual(validate(draft, new Map()), []);
  let config = serialize(draft).config;
  assert.deepEqual(config.tasks[0].eligible, ['*']);
  assert.equal(config.default_channel, true);
  assert.equal(config.adhoc_channels, 'off');
  draft.tasks[0].assignment = 'direct';
  draft.tasks[0].assigneeId = 'a2';
  config = serialize(draft).config;
  assert.equal(config.tasks[0].assignee, 'Reviewer');
  assert.ok(!('eligible' in config.tasks[0]));
  draft.tasks[0].assignment = 'eligible';
  draft.tasks[0].allAgents = false;
  draft.tasks[0].agentIds = ['a1'];
  config = serialize(draft).config;
  assert.deepEqual(config.tasks[0].eligible, ['Editor']);
  draft.tasks[0].collectFile = true;
  draft.tasks[0].deliveryName = 'review.csv';
  draft.tasks[0].acceptance = 'Every claim has a source.';
  config = serialize(draft).config;
  assert.deepEqual(config.world.files.collections.deliveries, {
    prefix: 'deliveries/', read_by: ['*'], create_by: ['*'], write_by: ['*'],
    concurrency: {mode: 'none'},
  });
  assert.ok(config.tasks[0].instruction.includes('world file.upload'));
  assert.ok(config.tasks[0].instruction.includes('deliveries/review.csv'));
  assert.ok(config.tasks[0].instruction.includes('Acceptance criteria: Every claim has a source.'));
  assert.ok(!JSON.stringify(config).includes('isolated_copy'));
  assert.ok(!JSON.stringify(config).includes('ws.submit'));
  const single = customDraft();
  single.agents = [single.agents[0]];
  single.tasks[0].assignment = 'auto';
  assert.equal(serialize(single).config.tasks[0].assignee, 'Editor');
  const advanced = customDraft();
  advanced.groups = [{id: 'g1', name: 'reviewers'}];
  advanced.agents[0].poolCount = 3;
  advanced.agents[0].enabled = false;
  advanced.agents[0].groups = ['g1'];
  const advancedAgent = serialize(advanced).config.agents[0];
  assert.equal(advancedAgent.count, 3);
  assert.equal(advancedAgent.enabled, false);
  assert.deepEqual(advancedAgent.groups, ['reviewers']);
  assert.ok(!('count' in serialize(customDraft()).config.agents[0]), 'count is omitted when 1');
}

// --- Database: zero mandatory table names ---------------------------------
{
  const draft = customDraft();
  const files = new Map([['database', new MemoryFile('data.sqlite', 'SQLite format 3\0')]]);
  const config = serialize(draft, files).config;
  assert.deepEqual(config.world.database, {
    db: 'world/data.sqlite',
    defaults: {read_by: ['*']},
  });
  assert.ok(!('tables' in config.world.database), 'table names are never mandatory');
  assert.deepEqual(validate(draft, files), []);
  draft.database.concurrency = 'optimistic';
  draft.database.versionColumn = 'rev';
  assert.deepEqual(serialize(draft, files).config.world.database.defaults.concurrency,
    {mode: 'optimistic', version_column: 'rev'});
  draft.database.tables = [{
    id: 'tb1', name: 'tickets', read: {all: true, names: []},
    write: {all: false, names: ['Editor']}, concurrency: 'optimistic', versionColumn: 'revision',
  }];
  assert.deepEqual(serialize(draft, files).config.world.database.tables.tickets, {
    read_by: ['*'], write_by: ['Editor'], concurrency: {mode: 'optimistic', version_column: 'revision'},
  });
}

// --- Managed files: basic and advanced ------------------------------------
{
  const draft = customDraft();
  const files = new Map([['database', new MemoryFile('data.sqlite', 'SQLite format 3\0')]]);
  const addFile = (id, name, extra) => {
    draft.files.push({id, name, visibility: 'public', ownerId: 'a1',
      readBy: {all: true, names: []}, accessMode: 'readonly', writeBy: {all: false, names: []},
      autoStampActor: false, concurrency: 'none', ...extra});
    files.set('file:' + id, new MemoryFile(name, '# ' + name));
  };
  addFile('public-guide', 'guide.md', {});
  addFile('private-notes', 'notes.md', {visibility: 'private', readBy: {all: false, names: ['Editor']}});
  addFile('multi-notes', 'shared.md', {visibility: 'private', readBy: {all: false, names: ['Editor', 'Reviewer']}});
  addFile('writable', 'plan.md', {visibility: 'private', readBy: {all: false, names: ['Editor']},
    accessMode: 'writable', writeBy: {all: false, names: ['Editor', 'Reviewer']}, autoStampActor: true});
  addFile('appendable', 'audit.md', {visibility: 'public', accessMode: 'append',
    writeBy: {all: true, names: []}, concurrency: 'optimistic'});
  draft.fileCollections = [{
    id: 'reports', prefix: 'reports/', read: {all: true, names: []},
    create: {all: false, names: ['Editor']}, write: {all: false, names: ['Reviewer']},
    extensions: '.md, .csv', concurrency: 'none', autoStampActor: false,
  }];
  const config = serialize(draft, files).config;
  const items = config.world.files.items;
  assert.ok(items['files/shared.md'], 'multi-reader private files use explicit items');
  assert.deepEqual(items['files/shared.md'].read_by, ['Editor', 'Reviewer']);
  assert.deepEqual(items['files/plan.md'].write_by, ['Editor', 'Reviewer']);
  assert.equal(items['files/plan.md'].auto_stamp_actor, true);
  assert.deepEqual(items['files/audit.md'].append_by, ['*']);
  assert.ok(!('write_by' in items['files/audit.md']));
  assert.equal(items['files/audit.md'].concurrency.mode, 'optimistic');
  assert.deepEqual(config.world.files.collections.reports, {
    prefix: 'reports/', read_by: ['*'], create_by: ['Editor'], write_by: ['Reviewer'],
    concurrency: {mode: 'none'}, allowed_extensions: ['.md', '.csv'],
  });
}

// --- Workspaces: all four modes plus git branch ---------------------------
{
  const draft = customDraft();
  const files = new Map();
  draft.workspaces = [
    {id: 'readonly_ws', mode: 'readonly', access: {all: true, names: []}, branch: 'main', seeds: []},
    {id: 'shared_ws', mode: 'shared', access: {all: true, names: []}, branch: 'main', seeds: []},
    {id: 'isolated_ws', mode: 'isolated', access: {all: false, names: ['Editor']}, branch: 'main', seeds: []},
    {id: 'git_ws', mode: 'git', access: {all: true, names: []}, branch: 'release',
      seeds: [{path: 'src/main.py'}]},
  ];
  files.set('workspace:git_ws:src/main.py', new MemoryFile('main.py', 'print(1)'));
  const config = serialize(draft, files).config;
  assert.equal(config.world.workspaces.readonly_ws.mode, 'readonly');
  assert.equal(config.world.workspaces.shared_ws.mode, 'shared');
  assert.equal(config.world.workspaces.isolated_ws.mode, 'isolated');
  assert.equal(config.world.workspaces.git_ws.mode, 'git');
  assert.equal(config.world.workspaces.git_ws.branch, 'release');
  assert.equal(config.world.workspaces.git_ws.src, 'world/workspaces/git_ws');
  assert.deepEqual(config.world.workspaces.isolated_ws.access_by, ['Editor']);
  assert.ok(!JSON.stringify(config).includes('isolated_copy'));
}

// --- Mounts ---------------------------------------------------------------
{
  const draft = customDraft();
  draft.mounts = [
    {id: 'm1', name: 'docs', type: 'web', access: {all: true, names: []},
      allowedDomains: 'example.org, docs.example.org', blockedDomains: 'internal.example.org',
      transport: 'stdio', command: '', url: '', allowTools: ''},
    {id: 'm2', name: 'kb', type: 'mcp', access: {all: false, names: ['Editor']},
      allowedDomains: '', blockedDomains: '', transport: 'stdio', command: 'kb-mcp --stdio',
      url: '', allowTools: 'search, read'},
  ];
  const config = serialize(draft).config;
  assert.deepEqual(config.world.mounts.docs, {
    preset: 'web_readonly', allowed_by: ['*'],
    allowed_domains: ['example.org', 'docs.example.org'],
    blocked_domains: ['internal.example.org'],
  });
  assert.deepEqual(config.world.mounts.kb, {
    type: 'mcp', transport: 'stdio', allowed_by: ['Editor'],
    allow_tools: ['search', 'read'], command: ['kb-mcp', '--stdio'],
  });
}

// --- Channels, default #general, ad-hoc modes, timed events ---------------
{
  const draft = customDraft();
  draft.channels = [{id: 'c1', name: 'review-desk', wakeMode: 'mention_only', access: {all: false, names: ['Reviewer']}}];
  draft.defaultChannel = false;
  draft.adhocChannels = 'any';
  draft.events = [{id: 'e1', seconds: 30, type: 'agent_wake', agentId: 'a1'}];
  const config = serialize(draft).config;
  assert.equal(config.default_channel, false);
  assert.equal(config.adhoc_channels, 'any');
  assert.deepEqual(config.channels, [{name: 'review-desk', wake_mode: 'mention_only', members: ['Reviewer']}]);
  assert.deepEqual(config.events, [{id: 'e1', trigger: {type: 'at', seconds: 30}, actions: [{type: 'agent_wake', agent: 'Editor'}]}]);
  draft.defaultChannel = true;
  draft.adhocChannels = 'shared_peers';
  assert.equal(serialize(draft).config.default_channel, true);
  assert.equal(serialize(draft).config.adhoc_channels, 'shared_peers');
}

// --- Custom Code parsing --------------------------------------------------
{
  const template = renderCustomCodeTemplate('Release Review');
  assert.deepEqual(parseCustomCode(template), {
    overrides: {}, has_handler: false, handler_class: null, override_keys: [], handler_summary: null,
  });
  for (const needle of ['OVERRIDES', 'world.database', 'world.files', 'world.workspaces', 'world.mounts',
    'task_templates', 'task_machine', 'events', 'payload_src', 'class CustomWorld(WorldHandler)',
    '@action', '@query', '@guard', '@invariant', 'Release Review',
    'Custom Code', 'scenario_custom_code.py']) {
    assert.ok(template.includes(needle), 'template documents ' + needle);
  }
  const l1 = parseCustomCode(`OVERRIDES: dict = {
    # a comment
    "briefing": """A multiline
briefing.""",
    'world': {'files': {'collections': {'deliveries': None}}},
    "agents": [{"name": "Editor"},],
  }`);
  assert.equal(l1.has_handler, false);
  assert.equal(l1.handler_summary, null);
  assert.equal(l1.overrides.briefing, 'A multiline\nbriefing.');
  assert.deepEqual(l1.override_keys, ['agents', 'briefing', 'world']);
  assert.equal(l1.overrides.world.files.collections.deliveries, null);
  const l2 = parseCustomCode('from trulab.world_sdk import WorldHandler\n\nclass CustomWorld(WorldHandler):\n    pass\n');
  const dotted = parseCustomCode('import trulab.world_sdk as sdk\nclass CustomWorld(sdk.WorldHandler):\n    pass\n');
  assert.equal(dotted.handler_class, 'CustomWorld');
  assert.equal(l2.has_handler, true);
  assert.equal(l2.handler_class, 'CustomWorld');
  assert.deepEqual(l2.overrides, {});
  assert.deepEqual(l2.handler_summary, {
    class_name: 'CustomWorld', actions: [], queries: [], guards: [], invariants: [],
  });
  const combined = parseCustomCode(`OVERRIDES = {"briefing": "One shared goal."}
from trulab.world_sdk import WorldHandler
class CustomWorld(WorldHandler):
    pass
`);
  assert.equal(combined.has_handler, true);
  assert.equal(combined.handler_class, 'CustomWorld');
  assert.equal(combined.overrides.briefing, 'One shared goal.');
  assert.throws(() => parseCustomCode('OVERRIDES = {"agent": []}'), /Unknown OVERRIDES key/);
  assert.throws(() => parseCustomCode('OVERRIDES = {"briefing": value}'), /literal dict/);
  assert.throws(() => parseCustomCode('OVERRIDES = {"briefing": f"{1}"}'), /literal dict/);
  assert.throws(() => parseCustomCode('OVERRIDES = {"briefing": ("tuple",)}'), /JSON-compatible/);
  assert.throws(() => parseCustomCode('OVERRIDES = {"briefing": {"set"}}'), /JSON-compatible/);
  assert.throws(() => parseCustomCode('OVERRIDES = {}\nOVERRIDES = {}'), /only once/);
  assert.throws(() => parseCustomCode('OVERRIDES += {}'), /augmented assignment/);
  assert.throws(() => parseCustomCode('OVERRIDES = ["not", "a", "dict"]'), /must evaluate to a dict/);
  assert.throws(() => parseCustomCode('from trulab.world_sdk import WorldHandler\nclass A(WorldHandler): pass\nclass B(WorldHandler): pass\n'), /at most one WorldHandler subclass/);
}

// --- Handler summaries mirror the Python parser ---------------------------
{
  const presetSource = readFileSync(new URL('scenarios/openlibrary_sampled/world/handler.py', root), 'utf8');
  const summary = extractHandlerSummary(presetSource);
  assert.deepEqual(summary, bundled.handler_summary,
    'the static JS summary must equal the Python-generated Open Library handler summary');
  assert.equal(summary.class_name, 'OpenLibraryWorldHandler');
  assert.equal(summary.actions.length, 7, '7 actions');
  assert.equal(summary.queries.length, 1, '1 query');
  assert.equal(summary.invariants.length, 2, '2 invariants');
  assert.deepEqual(summary.actions.map(action => action.name), [
    'edit_record', 'relink_edition', 'redirect_record', 'delete_record',
    'batch_update', 'ingest_entities', 'ingest_recentchanges',
  ]);
  assert.deepEqual(summary.actions[0].params,
    ['key: str', 'expected_rev: int', 'patch: dict[str, Any]', 'comment: str']);
  assert.deepEqual(summary.actions[0].roles,
    ['group:contributors', 'group:librarians', 'group:super_librarians', 'group:import_ops', 'group:data_eng']);
  assert.deepEqual(summary.actions[4].params, ['operations: list[dict[str, Any]]', "comment: str = ''"]);
  assert.equal(summary.actions[0].dry_run, true, '@action defaults to dry_run true');
  assert.equal(summary.actions[5].dry_run, false);
  assert.deepEqual(summary.queries[0], {
    name: 'get_record', params: ['key: str'], roles: ['*'],
    summary: 'Read an Author/Work/Edition and its active references by OLID or full key',
  });
  assert.deepEqual(summary.invariants.map(invariant => invariant.id),
    ['positive_revisions', 'no_self_redirects']);

  const variant = extractHandlerSummary(`
import trulab.world_sdk as sdk

class Roles:
    AUDITOR = "group:auditors"

class VariantHandler(sdk.WorldHandler):
    @sdk.action
    def ping(self, actor: sdk.Actor, key: str) -> dict:
        '''Ping the world.'''
        return {}

    @sdk.action(roles=[Roles.AUDITOR], name="rename", summary="Rename a record", dry_run=False)
    def rename(self, key: str, new_name: str = "x") -> dict:
        return {}

    @sdk.query
    def status(self) -> dict:
        return {}
`);
  assert.deepEqual(variant.actions, [
    {name: 'ping', params: ['key: str'], roles: ['*'], summary: 'Ping the world.', dry_run: true},
    {name: 'rename', params: ['key: str', "new_name: str = 'x'"], roles: ['group:auditors'],
      summary: 'Rename a record', dry_run: false},
  ], 'top-level helper class string constants resolve from static source');
  assert.deepEqual(variant.queries, [{name: 'status', params: [], roles: ['*'], summary: ''}]);

  const guarded = extractHandlerSummary(`
from trulab.world_sdk import WorldHandler, guard

class GateHandler(WorldHandler):
    @guard(summary="At least one record exists")
    def has_record(self, record_id: str) -> bool:
        return True
`);
  assert.deepEqual(guarded.guards, [{
    name: 'has_record', params: ['record_id: str'], roles: ['*'],
    summary: 'At least one record exists',
  }]);
  const topLevelConstant = extractHandlerSummary(`
TOP = "agent:Top"
class TopWorldHandler(WorldHandler):
    @action(roles=[TOP])
    def go(self) -> dict:
        return {}
`);
  assert.deepEqual(topLevelConstant.actions[0].roles, ['agent:Top'],
    'top-level string constants also resolve from static source');
  assert.equal(extractHandlerSummary('OVERRIDES = {}\n'), null);

  const parsedPreset = parseCustomCode(presetSource);
  assert.equal(parsedPreset.has_handler, true);
  assert.equal(parsedPreset.handler_class, 'OpenLibraryWorldHandler');
  assert.deepEqual(parsedPreset.handler_summary, summary);
}

// --- H0: hydration into editable controls + JSON-only Defined in Code ----
{
  // Opening openlibrary_sampled hydrates its REAL three optimistic database
  // tables, the public/private world assets, its authentic collection, agents,
  // channels and tasks straight into the editable draft.
  const {draft, uploads} = loadBundle('openlibrary_sampled');
  const tableNames = draft.database.tables.map(table => table.name).sort();
  assert.deepEqual(tableNames, ['authors', 'editions', 'works']);
  assert.equal(draft.database.defaultsRead.all, true, 'defaults.read_by hydrates to *');
  for (const table of draft.database.tables) {
    assert.equal(table.read.all, true, table.name + ' read_by hydrates to *');
    assert.equal(table.concurrency, 'optimistic', table.name + ' keeps optimistic locking');
    assert.equal(table.versionColumn, 'revision', table.name + ' keeps revision');
  }
  const explicitItems = draft.files.filter(file => file.explicitItem);
  assert.equal(explicitItems.length, 5, 'the five authentic world.files.items hydrate');
  assert.deepEqual(explicitItems.map(file => file.itemId).sort(),
    ['catalog_changelog', 'community_triage_log', 'curation_notes', 'import_incident_report', 'schema_fix_proposal']);
  const sources = draft.files.map(file => file.sourcePath).filter(Boolean);
  assert.ok(sources.includes('world/public/cataloging-guidelines.md'), 'world/public asset hydrates');
  for (const owner of ['Contributor', 'ImportOp', 'LIT', 'Maintainer', 'SuperLib']) {
    assert.ok(sources.some(path => path.startsWith(`world/private/${owner}/`)), owner + ' private asset hydrates');
  }
  assert.equal(draft.fileCollections.length, 1, 'no synthetic collection is invented');
  const incoming = draft.fileCollections[0];
  assert.equal(incoming.id, 'incoming_reports');
  assert.equal(incoming.prefix, 'incoming/');
  assert.equal(incoming.read.all, true);
  assert.deepEqual(incoming.create.names, ['super_librarians']);
  assert.equal(incoming.concurrency, 'none');
  assert.equal(incoming.autoStampActor, false);
  assert.deepEqual(validate(draft, uploads), []);

  // Steps 01 and 02 are 100% UI-editable, so they never render a panel.
  assert.equal(definedInCodeForStep(draft, 0, uploads), null);
  assert.equal(definedInCodeForStep(draft, 1, uploads), null);

  const world = definedInCodeForStep(draft, 2, uploads);
  assert.ok(world && world.handler, 'the structured WorldHandler summary is included');
  assert.equal(world.handler.class_name, 'OpenLibraryWorldHandler');
  assert.deepEqual(Object.keys(world.handler), ['class_name', 'actions', 'queries', 'guards', 'invariants']);
  const worldJson = JSON.stringify(world.world);
  for (const hydrated of ['read_by', 'write_by', 'optimistic', 'revision', 'prefix', '"src"', 'auto_stamp_actor']) {
    assert.ok(!worldJson.includes(hydrated), 'hydrated L1 field never repeats in world residual: ' + hydrated);
  }
  assert.ok(worldJson.includes('allowed_formats') && worldJson.includes('max_files'),
    'only non-UI file/collection keys remain in the world residual');

  const tasks = definedInCodeForStep(draft, 3, uploads);
  assert.ok(tasks.task_machine && tasks.events, 'custom task machine and non-UI events are included');
  assert.equal(tasks.events.length, 4);
  assert.ok(!JSON.stringify(tasks).includes('read_by'));

  const worldPanel = renderCodePanel(draft, 2, uploads);
  assert.ok(worldPanel.startsWith('<details class="code-defined-panel">'));
  assert.ok(worldPanel.includes('Defined in Code · JSON (OpenLibraryWorldHandler)'));
  assert.ok(worldPanel.includes('code-json'));
  assert.ok(worldPanel.includes('Preset'));
  assert.ok(worldPanel.includes('To edit these rules, select Code and download the Python file.'));
  assert.ok(!worldPanel.includes('View Python source'), 'no Python source viewer anywhere');
  assert.ok(!worldPanel.includes('class OpenLibraryWorldHandler'));
  assert.ok(!worldPanel.includes('data-edit') && !worldPanel.includes('data-delete'));

  const tasksPanel = renderCodePanel(draft, 3, uploads);
  assert.ok(tasksPanel.includes('Defined in Code · JSON (task_machine, events)'));
  assert.ok(tasksPanel.includes('&quot;task_machine&quot;') && tasksPanel.includes('&quot;events&quot;'));
  assert.ok(!tasksPanel.includes('View Python source'));
  assert.equal(renderCodePanel(customDraft(), 2, new Map()), '');
  assert.equal(renderCodePanel(customDraft(), 3, new Map()), '');
}

// --- H0: uploading Custom Code hydrates the UI and keeps residual JSON ----
{
  const draft = customDraft();
  const parsed = parseCustomCode(CUSTOM_CODE_SOURCE);
  const residual = residualOverrides(parsed.overrides);
  hydrateDraft(draft, parsed.overrides, {merge: true});
  draft.customCode = {
    source: CUSTOM_CODE_SOURCE, fileName: 'scenario_custom_code.py',
    overrides: residual, residualOverrides: residual,
    has_handler: parsed.has_handler, handler_class: parsed.handler_class,
    override_keys: parsed.override_keys, handler_summary: parsed.handler_summary,
  };
  draft.customCodeEdited = true;

  assert.equal(draft.briefing, 'Custom Code briefing.', 'briefing hydrates into the editable control');
  assert.deepEqual(draft.channels.map(channel => channel.name), ['code-room']);
  assert.equal(draft.channels[0].wakeMode, 'all');
  assert.equal(draft.maxClaims, 2, 'max_claims_per_turn hydrates into the queue control');
  const tickets = draft.database.tables.find(table => table.name === 'tickets');
  assert.ok(tickets, 'OVERRIDES world.database.tables hydrates into editable table overrides');
  assert.equal(tickets.read.all, true);
  assert.deepEqual(tickets.write.names, ['staff']);
  assert.equal(tickets.concurrency, 'optimistic');
  assert.equal(tickets.versionColumn, 'rev');
  assert.ok(draft.fileCollections.some(collection => collection.id === 'reports' && collection.prefix === 'reports/'),
    'OVERRIDES world.files.collections hydrates into editable collection controls');
  assert.equal(draft.customCodeEdited, true);

  // Only the non-UI residual is stored on the draft.
  assert.ok(Object.hasOwn(residual, 'task_machine') && Object.hasOwn(residual, 'events'));
  assert.ok(!Object.hasOwn(residual, 'briefing') && !Object.hasOwn(residual, 'agents') && !Object.hasOwn(residual, 'channels'));
  assert.ok(!Object.hasOwn(residual, 'world'), 'world values declared only through UI fields hydrate completely');

  const world = definedInCodeForStep(draft, 2, new Map());
  assert.deepEqual(Object.keys(world), ['handler'], 'hydrated tables never repeat in Defined in Code');
  assert.equal(world.handler.class_name, 'CustomWorld');
  const tasks = definedInCodeForStep(draft, 3, new Map());
  assert.deepEqual(Object.keys(tasks).sort(), ['events', 'task_machine']);
  assert.ok(!JSON.stringify(tasks).includes('code-room'), 'hydrated channels never repeat in the residual');
  const html = renderCodePanel(draft, 2, new Map());
  assert.ok(html.includes('From Code') && html.includes('CustomWorld'));
  assert.ok(!html.includes('View Python source'));
}

// --- H0: buildCurrentCustomCodePy pre-populates the current state --------
{
  const {draft, uploads} = loadBundle('openlibrary_sampled');
  const source = buildCurrentCustomCodePy(draft, uploads);
  assert.equal((source.match(/^OVERRIDES\s*=/gm) || []).length, 1, 'exactly one OVERRIDES assignment');
  assert.ok(source.includes('class OpenLibraryWorldHandler'), 'the existing handler source is preserved');
  assert.ok(source.includes('from __future__ import annotations'), 'handler imports are preserved');
  assert.ok(!source.includes('OVERRIDES = {}\n\nfrom __future__'), 'OVERRIDES is inserted after the future import');
  const parsed = parseCustomCode(source);
  assert.equal(parsed.has_handler, true);
  assert.equal(parsed.handler_class, 'OpenLibraryWorldHandler');
  assert.ok(parsed.overrides.task_machine, 'custom task_machine is pre-filled');
  assert.equal(parsed.overrides.events.length, 4, 'non-UI events are pre-filled');
  assert.equal(parsed.overrides.world.files.collections.incoming_reports.max_files, 50);
  assert.ok(!Object.hasOwn(parsed.overrides, 'briefing'), 'hydrated briefing is not duplicated');
  assert.ok(!JSON.stringify(parsed.overrides).includes('read_by'), 'hydrated permissions are not duplicated');

  // An edited custom scenario emits a clean template with the current non-UI
  // blocks and round-trips through the parser.
  const edited = customDraft();
  edited.database.present = true;
  edited.database.tables = [{
    id: 'tb1', name: 'tickets', read: {all: true, names: []},
    write: {all: false, names: ['Editor']}, concurrency: 'optimistic', versionColumn: 'rev',
  }];
  edited.channels = [{id: 'c1', name: 'review-desk', wakeMode: 'mention_only', access: {all: false, names: ['Reviewer']}}];
  edited.events = [{id: 'e1', seconds: 5, type: 'agent_wake', agentId: 'a1'}];
  const customSource = 'OVERRIDES = {}\n';
  const residual = {
    world: {database: {tables: {tickets: {row_policy: {owner_column: 'created_by'}}}}},
    task_machine: {
      states: {open: {phase: 'unassigned'}, review: {phase: 'active', wake: ['Reviewer']}, done: {phase: 'terminal'}},
      transitions: {submit: {from: ['open'], to: 'review', by: ['*']}, approve: {from: ['review'], to: 'done', by: ['Reviewer']}},
      member_policy: 'release',
    },
    tasks: [{template: 'draft', params: {topic: 'release notes'}, tags: ['writing']}],
    events: [{id: 'seeded', trigger: {type: 'world', op: 'file.exists', params: {file_id: 'reports/final.md'}},
      actions: [{type: 'task_transition', transition: 'approve'}], blocking: true}],
  };
  edited.customCode = {source: customSource, residualOverrides: residual, overrides: residual,
    has_handler: false, handler_class: null, override_keys: [], handler_summary: null};
  const generated = buildCurrentCustomCodePy(edited);
  assert.ok(generated.includes('class CustomWorld(WorldHandler)'), 'the commented WorldHandler example is included');
  const reparsed = parseCustomCode(generated);
  assert.deepEqual(reparsed.overrides, residual, 'residual overrides round-trip exactly');
  assert.equal(reparsed.has_handler, false);
  assert.equal((generated.match(/^OVERRIDES\s*=/gm) || []).length, 1);

  // Clear resets the edited flag.
  clearCustomCode(edited);
  assert.equal(edited.customCode, null);
  assert.equal(edited.customCodeEdited, false);
  assert.deepEqual(edited.eventPayloads, []);
  assert.equal(renderCodePanel(edited, 3, new Map()), '');
  void openLibraryDraft;
}

// --- Custom Code precedence: always wins over the UI ---------------------
{
  const draft = customDraft();
  draft.tasks[0].collectFile = true;
  draft.tasks[0].deliveryName = 'delivery.md';
  draft.defaultChannel = false;
  draft.adhocChannels = 'off';
  draft.briefing = 'UI briefing.';
  const before = serialize(draft).config;
  assert.ok(before.world.files.collections.deliveries);
  const overrides = {
    briefing: 'Custom Code briefing.',
    default_channel: true,
    adhoc_channels: 'shared_peers',
    world: {files: {collections: {deliveries: null}}},
  };
  const merged = applyCustomCodeOverrides(before, overrides);
  assert.equal(merged.briefing, 'Custom Code briefing.');
  assert.equal(merged.default_channel, true);
  assert.equal(merged.adhoc_channels, 'shared_peers');
  assert.ok(!('deliveries' in merged.world.files.collections));
  assert.equal(before.briefing, 'UI briefing.', 'merge must not mutate the UI config');
  draft.customCode = {source: 'OVERRIDES = {}', fileName: 'scenario_custom_code.py', overrides,
    has_handler: false, handler_class: null, override_keys: ['briefing', 'default_channel', 'adhoc_channels', 'world'],
    handler_summary: null};
  const final = buildManifest(draft).config;
  assert.equal(final.briefing, 'Custom Code briefing.');
  assert.equal(final.default_channel, true);
  assert.ok(!('deliveries' in final.world.files.collections));
  // Atomic sections replace the UI value as a whole.
  const atomic = applyCustomCodeOverrides(before, {agents: [{name: 'OnlyCode'}], tasks: []});
  assert.deepEqual(atomic.agents, [{name: 'OnlyCode'}]);
  assert.deepEqual(atomic.tasks, []);
  // Recursive dict merge keeps untouched UI entries and lets the override win.
  const recursive = applyCustomCodeOverrides(before, {
    world: {database: {defaults: {read_by: ['agent:OnlyCode']}}},
  });
  assert.equal(recursive.world.database.defaults.read_by[0], 'agent:OnlyCode');
}

// --- Package bytes: pure L1 never ships an unreferenced handler ----------
{
  const draft = customDraft();
  draft.briefing = 'UI briefing.';
  draft.adhocChannels = 'off';
  const source = 'OVERRIDES = {"briefing": "Pure L1 custom-code briefing.", "adhoc_channels": "shared_peers"}\n';
  draft.customCode = {source, fileName: 'scenario_custom_code.py', ...parseCustomCode(source)};
  assert.equal(draft.customCode.has_handler, false);
  const bytes = await buildPackageBytes(draft);
  const names = zipNames(bytes);
  assert.ok(names.includes('scenario.json'));
  assert.ok(!names.includes('world/handler.py'), 'pure-L1 package must not ship an unreferenced world/handler.py');
  const scenario = JSON.parse(zipRead(bytes, 'scenario.json'));
  assert.equal(scenario.config.briefing, 'Pure L1 custom-code briefing.', 'L1 override lands inside scenario.json');
  assert.equal(scenario.config.adhoc_channels, 'shared_peers', 'the override takes precedence over the UI value');
  assert.ok(!scenario.config.world || !('handler' in scenario.config.world),
    'a pure-L1 package must not declare config.world.handler');
}

// --- Package bytes: L1+L2 ships the handler ------------------------------
{
  const draft = customDraft();
  draft.customCode = {
    source: 'OVERRIDES = {"briefing": "Custom Code"}\nfrom trulab.world_sdk import WorldHandler\nclass CustomWorld(WorldHandler):\n    pass\n',
    fileName: 'scenario_custom_code.py',
    ...parseCustomCode('OVERRIDES = {"briefing": "Custom Code"}\nfrom trulab.world_sdk import WorldHandler\nclass CustomWorld(WorldHandler):\n    pass\n'),
  };
  draft.files = [
    {id: 'pub', name: 'guide.md', visibility: 'public', ownerId: 'a1',
      readBy: {all: true, names: []}, accessMode: 'readonly', writeBy: {all: false, names: []},
      autoStampActor: false, concurrency: 'none'},
  ];
  const files = new Map([
    ['database', new MemoryFile('data.sqlite', 'SQLite format 3\0')],
    ['file:pub', new MemoryFile('guide.md', '# Guide')],
  ]);
  const bytes = await buildPackageBytes(draft, files);
  const names = zipNames(bytes);
  for (const name of ['scenario.json', 'world/data.sqlite', 'world/handler.py', 'world/public/guide.md']) {
    assert.ok(names.includes(name), 'package includes ' + name);
  }
  const scenario = JSON.parse(zipRead(bytes, 'scenario.json'));
  assert.equal(scenario.config.briefing, 'Custom Code');
  assert.equal(scenario.config.world.handler, 'world/handler.py');
  const second = zipBytes([['a.txt', new TextEncoder().encode('a')]]);
  assert.deepEqual(zipNames(second), ['a.txt']);
}

// Convention-only managed files pack without an explicit world.files section.
{
  const draft = customDraft();
  draft.files = [
    {id: 'public-one', name: 'guide.md', visibility: 'public', ownerId: 'a1',
      readBy: {all: true, names: []}, accessMode: 'readonly', writeBy: {all: false, names: []},
      autoStampActor: false, concurrency: 'none'},
    {id: 'private-one', name: 'notes.md', visibility: 'private', ownerId: 'a1',
      readBy: {all: false, names: ['Editor']}, accessMode: 'readonly', writeBy: {all: false, names: []},
      autoStampActor: false, concurrency: 'none'},
  ];
  const files = new Map([
    ['file:public-one', new MemoryFile('guide.md', '# Guide')],
    ['file:private-one', new MemoryFile('notes.md', '# Notes')],
  ]);
  const config = serialize(draft, files).config;
  assert.ok(!config.world || !config.world.files, 'convention-only files need no explicit files section');
  const names = zipNames(await buildPackageBytes(draft, files));
  assert.ok(names.includes('world/public/guide.md'));
  assert.ok(names.includes('world/private/Editor/notes.md'));
}

// --- Static preset package keeps its assets ------------------------------
{
  const draft = openLibraryDraft(manifest);
  const assets = new Map(bundled.files.map(path => [path, new Uint8Array(readFileSync(new URL('frontend/builder/presets/openlibrary/' + path, root)))]));
  const bytes = await buildPackageBytes(draft, new Map([['database', new MemoryFile('openlibrary.sqlite', 'SQLite format 3\0')]]), assets);
  const names = zipNames(bytes);
  assert.ok(names.includes('scenario.json'));
  assert.ok(names.includes('world/openlibrary.sqlite'));
  assert.ok(names.includes('world/handler.py'));
  assert.ok(names.includes('events/community_report_conspiracy.md'));
}

// --- Generic Scenario and Case bundle loader -----------------------------
function localBundle(name, {kind = 'scenario', caseName = null} = {}) {
  const directory = new URL('scenarios/' + name + '/', root);
  const files = readdirSync(directory, {recursive: true})
    .map(String)
    .filter(relative => !relative.startsWith('cases/'))
    .filter(relative => !relative.includes('__pycache__') && !relative.endsWith('.pyc') && !relative.endsWith('.DS_Store'))
    .filter(relative => statSync(new URL(relative, directory)).isFile());
  const manifest = JSON.parse(readFileSync(new URL('scenario.json', directory)));
  const assets = new Map(files.map(relative => [relative, new Uint8Array(readFileSync(new URL(relative, directory)))]));
  let handlerSummary = null;
  const handler = assets.get('world/handler.py');
  if (handler) handlerSummary = extractHandlerSummary(new TextDecoder().decode(handler));
  return {
    assets,
    bundle: {
      kind: caseName ? 'case' : kind,
      scenario: name,
      case: caseName,
      ref: caseName ? name + '/' + caseName : name,
      manifest,
      files,
      handler_summary: handlerSummary,
    },
  };
}

{
  // Another local Scenario: CooperBench has two agents, a git workspace and a
  // writable submissions collection, and no handler.
  const {bundle, assets} = localBundle('cooperbench');
  const uploads = new Map();
  const draft = draftFromBundle(bundle, assets, uploads);
  assert.deepEqual(draft.origin, {kind: 'scenario', scenario: 'cooperbench', case: null});
  assert.equal(draft.scenarioRef, 'cooperbench');
  assert.equal(draft.title, bundle.manifest.title);
  assert.equal(draft.briefing, bundle.manifest.config.briefing);
  assert.equal(draft.agents.length, 2);
  assert.equal(draft.agents[0].role, bundle.manifest.config.agents[0].role);
  assert.equal(draft.agents[0].enabled, true);
  assert.equal(draft.agents[0].poolCount, 1);
  assert.equal(draft.defaultChannel, bundle.manifest.config.default_channel ?? true);
  assert.equal(draft.adhocChannels, bundle.manifest.config.adhoc_channels ?? 'off');
  assert.equal(draft.maxClaims, 1);
  assert.equal(draft.tasks.length, bundle.manifest.config.tasks.length);
  assert.equal(draft.tasks[0].title, bundle.manifest.config.tasks[0].title);
  assert.equal(draft.channels.length, bundle.manifest.config.channels.length);
  for (const channel of draft.channels) {
    assert.equal(typeof channel.wake_mode, 'string');
    assert.equal(channel.wake_mode, channel.wakeMode);
    assert.equal(typeof channel.everyone, 'boolean');
    assert.ok(Array.isArray(channel.groups));
    assert.ok(Array.isArray(channel.agentIds));
  }
  assert.equal(draft.preset, null, 'a loaded Scenario does not become the Open Library preset');
  assert.equal(draft.libraryTasks.length, 0, 'custom scenarios carry no gallery tasks');
  assert.equal(showTaskGallery(draft), false, 'custom scenarios show no Task Templates gallery');
  assert.equal(draft.workspaces[0].mode, 'git');
  assert.equal(draft.workspaces[0].branch, 'main');
  assert.equal(draft.fileCollections[0].prefix, 'submissions/');
  assert.equal(draft.presetCode, null, 'a Scenario without a handler carries no preset handler code');
  const coopWorld = definedInCodeForStep(draft, 2, uploads);
  assert.deepEqual(coopWorld, {world: {workspaces: {jinja: {
    description: 'Shared Jinja git workspace: clone, commit locally, then sync and merge changes with the team',
  }}}}, 'only the non-UI workspace description stays in the panel');
  assert.equal(validate(draft, uploads).length, 0, 'a loaded Scenario validates as-is');
}

{
  // The packaged Open Library Scenario keeps the preset flag and the gallery.
  const {bundle, assets} = localBundle('openlibrary_sampled');
  const uploads = new Map();
  const draft = draftFromBundle(bundle, assets, uploads);
  assert.deepEqual(draft.origin, {kind: 'scenario', scenario: 'openlibrary_sampled', case: null});
  assert.equal(draft.scenarioRef, 'openlibrary_sampled');
  assert.ok(draft.preset, 'only openlibrary_sampled is flagged as the preset');
  assert.equal(showTaskGallery(draft), true);
  assert.ok(draft.libraryTasks.length >= draft.tasks.length);
  assert.ok(draft.presetCode && draft.presetCode.summary, 'the installed handler summary is kept');
  assert.equal(draft.presetCode.summary.class_name, bundle.handler_summary.class_name);
  assert.ok(draft.presetCode.source.includes('class'), 'the decoded Python source is kept');
  assert.equal(uploads.has('database'), true, 'the SQLite database is loaded for replacement');
  assert.equal(draft.database.sourcePath, 'world/openlibrary.sqlite');
  assert.equal(validate(draft, uploads).length, 0);
}

{
  // A Case records case provenance, hides the gallery and round-trips the
  // scenario-declared task templates, events, task machine and handler.
  const {bundle, assets} = localBundle('scenario_template', {caseName: 'baseline'});
  const uploads = new Map();
  const draft = draftFromBundle(bundle, assets, uploads);
  assert.deepEqual(draft.origin, {kind: 'case', scenario: 'scenario_template', case: 'baseline'});
  assert.equal(draft.scenarioRef, 'scenario_template/baseline');
  assert.equal(draft.preset, null, 'a Case is never the Open Library preset');
  assert.equal(draft.libraryTasks.length, 0, 'Cases carry no gallery tasks');
  assert.equal(showTaskGallery(draft), false, 'Cases show no Task Templates gallery');
  assert.equal(draft.codeTasks.length, 2, 'template + params tasks stay read-only');
  assert.equal(draft.events.length + draft.codeEvents.length, 5, 'all scenario events are accounted for');
  assert.equal(validate(draft, uploads).length, 0);
  const manifest = buildManifest(draft, uploads);
  assert.equal(manifest.config.world.handler, 'world/handler.py');
  assert.equal(manifest.config.world.database.seed_sql, 'world/seed.sql');
  assert.ok(Object.keys(manifest.config.task_machine.states).length > 0);
  assert.ok(Object.keys(manifest.config.task_templates).length > 0);
  assert.equal(manifest.config.events.length, 5);
  assert.equal(manifest.config.tasks.length, 2);
  // world.files.items keys are referenced by trusted handlers, so they survive.
  assert.ok(manifest.config.world.files.items.guidelines, 'the guidelines item keeps its ID');
  assert.ok(manifest.config.world.files.items.restock_notice, 'the restock_notice item keeps its ID');
  assert.equal(manifest.config.world.files.collections.decisions.prefix, 'decisions/');
  const bytes = await buildPackageBytes(draft, uploads, assets);
  const names = zipNames(bytes);
  assert.ok(names.includes('world/handler.py'), 'the trusted handler asset is preserved');
  assert.ok(names.includes('world/seed.sql'), 'the SQL seed asset is preserved');
  assert.ok(names.some(name => name.startsWith('events/')), 'event payloads are preserved');
  const entries = unzipEntries(bytes);
  assert.equal(entries.size, names.length);
  assert.ok(entries.get('scenario.json').length > 0, 'the saved package can be read back');
}

// --- H1: editable Open Library World + Custom Code detection -----
{
  assert.equal(hasNonDefaultCustomCode(emptyDraft()), false, 'a fresh blank draft has no Custom Code');
  assert.equal(hasNonDefaultCustomCode(customDraft()), false, 'a pure-UI custom draft has no Custom Code');

  const cooper = loadBundle('cooperbench').draft;
  assert.equal(hasNonDefaultCustomCode(cooper), false,
    'descriptive residual metadata alone is not Custom Code');

  const library = loadBundle('openlibrary_sampled').draft;
  assert.equal(hasNonDefaultCustomCode(library), true,
    'the Open Library WorldHandler (plus custom task machine and system events) marks Custom Code active');

  const uploaded = customDraft();
  const parsed = parseCustomCode('OVERRIDES = {"briefing": "Code wins."}\n');
  uploaded.customCode = {
    source: 'OVERRIDES = {"briefing": "Code wins."}\n',
    fileName: 'scenario_custom_code.py',
    overrides: residualOverrides(parsed.overrides),
    residualOverrides: residualOverrides(parsed.overrides),
    has_handler: false,
    handler_class: null,
    override_keys: parsed.override_keys,
    handler_summary: null,
  };
  uploaded.customCodeEdited = true;
  assert.equal(hasNonDefaultCustomCode(uploaded), true, 'an uploaded Custom Code .py counts as Custom Code');
  clearCustomCode(uploaded);
  assert.equal(hasNonDefaultCustomCode(uploaded), false, 'Clear removes the attached code');

  const payloadOnly = customDraft();
  payloadOnly.eventPayloads = [{name: 'seed.jsonl', file: new MemoryFile('seed.jsonl', '{}\n')}];
  assert.equal(hasNonDefaultCustomCode(payloadOnly), true, 'event payload files count as Custom Code');

  const rulesOnly = customDraft();
  rulesOnly.baseManifest = {config: {world: {settings: {locale: 'en'}}}};
  assert.equal(hasNonDefaultCustomCode(rulesOnly), true, 'non-UI Defined in Code rules count as Custom Code');

  const descriptionOnly = customDraft();
  descriptionOnly.baseManifest = {config: {world: {workspaces: {notes: {description: 'Reference tree'}}}}};
  assert.equal(hasNonDefaultCustomCode(descriptionOnly), false, 'a workspace description alone is not Custom Code');
}

// --- H1: Open Library World edits are editable and pack cleanly ------------
{
  const {draft, uploads, assets} = loadBundle('openlibrary_sampled');
  assert.equal(presetManifestEligible(draft), true, 'an untouched Open Library draft keeps the preset runtime path');
  assert.equal(draft.database.present, true);
  assert.equal(draft.database.sourcePath, 'world/openlibrary.sqlite');

  const guideline = draft.files.find(file => file.sourcePath === 'world/public/cataloging-guidelines.md');
  const checklist = draft.files.find(file => file.sourcePath === 'world/private/LIT/lit_checklist.md');
  assert.ok(guideline && checklist, 'hydrated public and private files are editable');
  uploads.set('file:' + guideline.id, new MemoryFile('cataloging-guidelines.md', '# Edited cataloging guidelines\n'));
  draft.files = draft.files.filter(file => file !== checklist);
  uploads.delete('file:' + checklist.id);
  const authors = draft.database.tables.find(table => table.name === 'authors');
  assert.ok(authors, 'the preset table rules hydrate into the editable controls');
  authors.concurrency = 'none';
  draft.worldCustomized = true;

  assert.equal(presetManifestEligible(draft), false, 'a World edit switches the run to a package');
  const manifest = buildManifest(draft, uploads);
  assert.deepEqual(manifest.config.world.database.tables.authors.concurrency, {mode: 'none'},
    'an edited table rule is reflected in buildManifest');

  const bytes = await buildPackageBytes(draft, uploads, assets);
  const names = zipNames(bytes);
  assert.ok(!names.includes('world/private/LIT/lit_checklist.md'), 'a removed managed file is not repacked from the bundle');
  assert.ok(names.includes('world/public/cataloging-guidelines.md'), 'an edited managed file is repacked');
  assert.ok(names.includes('world/openlibrary.sqlite'), 'the bundled database is preserved');
  assert.ok(names.includes('world/handler.py'), 'the bundled handler is preserved unless Custom Code replaces it');
  assert.ok(names.includes('events/community_report_conspiracy.md'), 'event payloads are preserved');
  const entries = unzipEntries(bytes);
  assert.equal(new TextDecoder().decode(entries.get('world/public/cataloging-guidelines.md')),
    '# Edited cataloging guidelines\n', 'the edited upload replaces the packaged bytes');
  assert.ok(new TextDecoder().decode(entries.get('scenario.json')).includes('"authors"'));
}

// --- H2: stripOverridesFromPython keeps the pure L2 source ------------------
{
  const handler = `from trulab.world_sdk import WorldHandler

class StripWorld(WorldHandler):
    """Kept."""

    def helper(self) -> dict:
        return {}
`;
  const combined = `"""Strip the packaged OVERRIDES.

Docstring keeps "quotes" and a # hash.
"""
from __future__ import annotations

# A comment that must survive.
OVERRIDES: dict[str, object] = {
    # a nested comment
    "briefing": """A multiline
# not a comment
briefing.""",
    "world": {
        "database": {
            "tables": {
                "tickets": {
                    "concurrency": {"mode": "optimistic", "version_column": "rev",},
                },
            },
        },
    },
}
${handler}`;
  const original = parseCustomCode(combined);
  const stripped = stripOverridesFromPython(combined);
  assert.ok(!/^OVERRIDES\s*[:=]/m.test(stripped), 'the assignment is removed');
  assert.ok(stripped.includes('"""Strip the packaged OVERRIDES.'), 'module docstring preserved');
  assert.ok(stripped.includes('from __future__ import annotations'), 'future import preserved');
  assert.ok(stripped.includes('# A comment that must survive.'), 'leading comment preserved');
  assert.ok(stripped.includes('class StripWorld(WorldHandler)'), 'handler class preserved');
  assert.ok(!stripped.includes('briefing'), 'the OVERRIDES body is gone');
  assert.ok(!/\n\n\n/.test(stripped), 'no triple blank line is left at the seam');
  const after = parseCustomCode(stripped);
  assert.deepEqual(after.overrides, {}, 'the clean source parses with empty overrides');
  assert.equal(after.has_handler, original.has_handler);
  assert.equal(after.handler_class, original.handler_class);
  assert.deepEqual(after.handler_summary, original.handler_summary, 'handler summary is identical');

  assert.equal(stripOverridesFromPython('OVERRIDES = {"briefing": "One"}\nprint("kept")\n'), 'print("kept")\n');
  assert.equal(stripOverridesFromPython('x = 1; OVERRIDES = {"briefing": "One"}\ny = 2\n'), 'x = 1;\ny = 2\n');
  const noOverrides = '"""Only code."""\nimport os\n\nclass CustomWorld(WorldHandler):\n    pass\n';
  assert.equal(stripOverridesFromPython(noOverrides), noOverrides, 'a source without OVERRIDES is unchanged');
  assert.equal(stripOverridesFromPython(''), '');
  assert.equal(parseCustomCode(noOverrides).handler_class, 'CustomWorld');
}

// --- H2: buildCurrentCustomCodePy never duplicates OVERRIDES ---------------
{
  const draft = customDraft();
  const handler = `from trulab.world_sdk import WorldHandler

class CycleWorld(WorldHandler):
    pass
`;
  const residual = {world: {database: {tables: {tickets: {row_policy: {owner_column: 'created_by'}}}}}};
  draft.customCode = {
    source: `OVERRIDES = {"briefing": "stale"}\n${handler}`,
    residualOverrides: residual,
    overrides: residual,
    has_handler: true,
    handler_class: 'CycleWorld',
    override_keys: ['briefing'],
    handler_summary: extractHandlerSummary(handler),
  };
  let source = buildCurrentCustomCodePy(draft);
  for (let cycle = 0; cycle < 3; cycle += 1) {
    assert.equal((source.match(/^OVERRIDES\s*=/gm) || []).length, 1, 'exactly one OVERRIDES assignment per cycle ' + cycle);
    assert.equal((source.match(/class CycleWorld/g) || []).length, 1, 'the handler is never duplicated');
    const parsed = parseCustomCode(source);
    assert.equal(parsed.has_handler, true);
    assert.deepEqual(parsed.overrides, residual, 'the live residual round-trips');
    draft.customCode = {
      source: stripOverridesFromPython(source),
      residualOverrides: parsed.overrides,
      overrides: parsed.overrides,
      has_handler: parsed.has_handler,
      handler_class: parsed.handler_class,
      override_keys: parsed.override_keys,
      handler_summary: parsed.handler_summary,
    };
    source = buildCurrentCustomCodePy(draft);
  }
  assert.equal((source.match(/^OVERRIDES\s*=/gm) || []).length, 1, 'download -> upload cycles never stack OVERRIDES');
}

// --- H2: field-level conflict detection ------------------------------------
{
  const draft = customDraft();
  draft.briefing = 'UI briefing.';
  draft.database.present = true;
  draft.database.tables = [{
    id: 'tb1', name: 'tickets', read: allAgents(), write: {all: false, names: ['Editor']},
    concurrency: 'optimistic', versionColumn: 'rev',
  }];
  draft.fileCollections = [{
    id: 'deliveries', prefix: 'deliveries/', read: allAgents(), create: allAgents(),
    write: noAgents(), extensions: '', concurrency: 'none', autoStampActor: false,
  }];
  const uploads = new Map([['database', new MemoryFile('data.sqlite', 'SQLite format 3\0')]]);
  const config = serialize(draft, uploads).config;

  // Pure additions are never conflicts.
  const additionsSource = `OVERRIDES = {
    "task_templates": {"review": {"title": "Review", "instruction": "Do it."}},
    "world": {
        "files": {"collections": {"photos": {"prefix": "photos/", "read_by": ["*"]}}},
        "workspaces": {"lab": {"mode": "readonly"}},
    },
}
from trulab.world_sdk import WorldHandler
class AddedWorld(WorldHandler):
    pass
`;
  const additions = parseCustomCode(additionsSource);
  assert.deepEqual(detectCustomCodeConflicts(draft, uploads, additions, additionsSource), [],
    'new keys/tables/collections/workspaces and a new handler are pure additions');

  // Identical values are never conflicts.
  const identicalSource = `OVERRIDES = {
    "briefing": ${JSON.stringify(config.briefing)},
    "default_channel": ${config.default_channel ? 'True' : 'False'},
    "adhoc_channels": ${JSON.stringify(config.adhoc_channels)},
}
`;
  assert.deepEqual(detectCustomCodeConflicts(draft, uploads, parseCustomCode(identicalSource), identicalSource), [],
    'identical values are not conflicts');

  // A changed briefing is a replace conflict with both previews.
  const briefingSource = 'OVERRIDES = {"briefing": "Code briefing."}\n';
  assert.deepEqual(detectCustomCodeConflicts(draft, uploads, parseCustomCode(briefingSource), briefingSource), [{
    path: 'briefing', label: 'Briefing', scope: 'ui', kind: 'replace',
    currentPreview: 'UI briefing.', incomingPreview: 'Code briefing.',
  }]);

  // A changed nested table property is a replace conflict.
  const tableSource = `OVERRIDES = {
    "world": {"database": {"tables": {"tickets": {"concurrency": {"mode": "none"}}}}},
}
`;
  assert.deepEqual(detectCustomCodeConflicts(draft, uploads, parseCustomCode(tableSource), tableSource), [{
    path: 'world.database.tables.tickets.concurrency', label: 'Table "tickets" · Concurrency', scope: 'ui', kind: 'replace',
    currentPreview: JSON.stringify({mode: 'optimistic', version_column: 'rev'}),
    incomingPreview: JSON.stringify({mode: 'none'}),
  }]);

  // A nested null removes an existing entry.
  const deleteSource = `OVERRIDES = {
    "world": {
        "files": {
            "collections": {"deliveries": None},
        },
    },
}
`;
  const collectionPreview = JSON.stringify(config.world.files.collections.deliveries);
  assert.deepEqual(detectCustomCodeConflicts(draft, uploads, parseCustomCode(deleteSource), deleteSource), [{
    path: 'world.files.collections.deliveries', label: 'Collection "deliveries"', scope: 'ui', kind: 'delete',
    currentPreview: collectionPreview, incomingPreview: 'None (remove this entry)',
  }]);

  // L2 WorldHandler replacement and removal.
  const oldHandler = 'from trulab.world_sdk import WorldHandler\nclass OldWorld(WorldHandler):\n    pass\n';
  const handled = structuredClone(draft);
  handled.briefing = 'UI briefing.';
  handled.presetCode = {source: oldHandler, summary: {class_name: 'OldWorld'}};
  const replaceSource = `OVERRIDES = {"briefing": "UI briefing."}
from trulab.world_sdk import WorldHandler
class NewWorld(WorldHandler):
    pass
`;
  assert.deepEqual(detectCustomCodeConflicts(handled, uploads, parseCustomCode(replaceSource), replaceSource), [{
    path: 'world.handler', label: 'WorldHandler (L2)', scope: 'code', kind: 'replace',
    currentPreview: 'OldWorld', incomingPreview: 'NewWorld',
  }]);
  const removeSource = 'OVERRIDES = {"briefing": "UI briefing."}\n';
  assert.deepEqual(detectCustomCodeConflicts(handled, uploads, parseCustomCode(removeSource), removeSource), [{
    path: 'world.handler', label: 'WorldHandler (L2)', scope: 'code', kind: 'delete',
    currentPreview: 'OldWorld', incomingPreview: 'Removed (pure L1)',
  }]);
  const sameHandlerSource = `OVERRIDES = {"briefing": "UI briefing."}\n${oldHandler}`;
  assert.deepEqual(detectCustomCodeConflicts(handled, uploads, parseCustomCode(sameHandlerSource), sameHandlerSource), [],
    'the identical handler source is not a conflict');
}

// --- H2: atomic merge, rollback and post-upload UI edits -------------------
{
  const draft = customDraft();
  draft.briefing = 'UI Briefing';
  draft.database.present = true;
  draft.database.tables = [{
    id: 'tb1', name: 'tickets', read: allAgents(), write: {all: false, names: ['Editor']},
    concurrency: 'optimistic', versionColumn: 'rev',
  }];
  draft.fileCollections = [{
    id: 'deliveries', prefix: 'deliveries/', read: allAgents(), create: allAgents(),
    write: noAgents(), extensions: '', concurrency: 'none', autoStampActor: false,
  }];
  const uploads = new Map([['database', new MemoryFile('data.sqlite', 'SQLite format 3\0')]]);
  const source = `OVERRIDES = {
    "briefing": "Code Briefing",
    "world": {
        "database": {"tables": {"tickets": {"concurrency": {"mode": "none"}}}},
        "files": {"collections": {"deliveries": None}},
    },
}

from trulab.world_sdk import WorldHandler

class MergeWorld(WorldHandler):
    pass
`;
  const parsed = parseCustomCode(source);
  const conflicts = detectCustomCodeConflicts(draft, uploads, parsed, source);
  assert.ok(conflicts.length >= 3, 'briefing, table lock and collection deletion are detected');
  const beforeCancel = structuredClone(draft);
  assert.deepEqual(draft, beforeCancel, 'conflict detection never mutates the draft');
  const pending = {reqId: 1, draftRev: 0, fileName: 'scenario_custom_code.py', source, parsed, conflicts};
  const committed = commitCustomCodeMerge(draft, pending, {assets: new Map(), uploads});
  assert.equal(committed, draft, 'commit returns the same draft object');
  assert.equal(draft.briefing, 'Code Briefing', 'the confirmed override hydrates into the UI control');
  assert.equal(draft.database.tables.find(table => table.name === 'tickets').concurrency, 'none');
  assert.ok(!draft.fileCollections.some(collection => collection.id === 'deliveries'),
    'an explicit null deletes the UI collection');
  assert.equal(draft.customCode.has_handler, true);
  assert.equal(draft.customCode.handler_class, 'MergeWorld');
  assert.ok(!draft.customCode.source.includes('OVERRIDES'), 'the stored handler source is clean');
  assert.ok(!Object.hasOwn(draft.customCode.residualOverrides, 'briefing'), 'hydrated UI values stay out of the residual');
  assert.equal(draft.customCodeEdited, true);
  assert.equal(draft.worldCustomized, true);
  assert.equal(buildManifest(draft, uploads).config.briefing, 'Code Briefing');

  // A subsequent UI edit wins in the manifest and in the packaged files.
  draft.briefing = 'Post-Upload UI Briefing';
  assert.equal(buildManifest(draft, uploads).config.briefing, 'Post-Upload UI Briefing');
  const bytes = await buildPackageBytes(draft, uploads);
  const packed = JSON.parse(zipRead(bytes, 'scenario.json'));
  assert.equal(packed.config.briefing, 'Post-Upload UI Briefing', 'scenario.json keeps the post-upload UI edit');
  assert.equal(packed.config.world.handler, 'world/handler.py');
  const entries = unzipEntries(bytes);
  const handler = new TextDecoder().decode(entries.get('world/handler.py'));
  assert.ok(handler.includes('class MergeWorld'), 'the L2 handler ships');
  assert.ok(!handler.includes('OVERRIDES'), 'the packaged world/handler.py has no stale OVERRIDES');
  assert.deepEqual(parseCustomCode(handler).overrides, {}, 'the packaged handler parses with empty overrides');

  // Re-loading the exported package restores the exact merged + edited values.
  const assets = new Map([...entries].filter(([path]) => path !== 'scenario.json'));
  const reloaded = draftFromBundle({
    kind: 'scenario', scenario: 'release_lab', case: null, ref: 'release_lab',
    manifest: packed,
    files: [...assets.keys()],
    handler_summary: extractHandlerSummary(handler),
  }, assets, new Map());
  assert.equal(reloaded.briefing, 'Post-Upload UI Briefing', 're-open shows the post-upload UI edit');
  assert.equal(reloaded.database.tables.find(table => table.name === 'tickets').concurrency, 'none');
  assert.ok(!reloaded.fileCollections.some(collection => collection.id === 'deliveries'));

  // Deleting a UI entity also prunes its residual non-UI rule (no zombies).
  draft.customCode.residualOverrides = {
    world: {
      database: {tables: {tickets: {row_policy: {owner_column: 'created_by'}}}},
      files: {collections: {reports: {max_files: 5}}},
    },
  };
  draft.customCode.overrides = draft.customCode.residualOverrides;
  pruneCustomCodeResidual(draft, 'tables', 'tickets');
  pruneCustomCodeResidual(draft, 'fileCollections', 'reports');
  assert.deepEqual(draft.customCode.residualOverrides, {}, 'deleted table and collection residuals are pruned');
  draft.database.tables = draft.database.tables.filter(table => table.name !== 'tickets');
  const prunedManifest = buildManifest(draft, uploads).config;
  assert.ok(!(prunedManifest.world?.database?.tables || {}).tickets, 'a deleted table never resurrects from the residual');

  // The same prune also cleans the residual of a loaded Scenario/Case base.
  const loaded = customDraft();
  loaded.baseManifest = {
    config: {world: {database: {tables: {orders: {row_policy: {owner_column: 'created_by'}, write_by: ['*']}}}}},
  };
  pruneCustomCodeResidual(loaded, 'tables', 'orders');
  assert.ok(!loaded.baseManifest.config.world.database?.tables?.orders,
    'deleting a loaded UI table removes its base residual entry');
  assert.deepEqual(loaded.baseManifest.config.world, {},
    'emptied residual containers are pruned instead of left as empty objects');
}

// --- H2: explicit null deletions prune previous residual and base copies ----
{
  const draft = customDraft();
  draft.fileCollections = [{
    id: 'deliveries', prefix: 'deliveries/', read: allAgents(), create: allAgents(),
    write: noAgents(), extensions: '', concurrency: 'none', autoStampActor: false,
  }];
  draft.baseManifest = {
    config: {
      briefing: 'Base',
      world: {files: {collections: {deliveries: {prefix: 'deliveries/', max_files: 5}}}},
    },
  };
  draft.customCode = {
    source: '', has_handler: false, handler_class: null, override_keys: [], handler_summary: null,
    residualOverrides: {world: {files: {collections: {deliveries: {max_files: 5}}}}},
  };
  draft.customCode.overrides = draft.customCode.residualOverrides;
  const source = `OVERRIDES = {
    "world": {"files": {"collections": {"deliveries": None}}},
}
`;
  const parsed = parseCustomCode(source);
  commitCustomCodeMerge(draft, {fileName: 'delete.py', source, parsed}, {uploads: new Map()});
  assert.ok(!draft.fileCollections.some(collection => collection.id === 'deliveries'));
  assert.deepEqual(draft.customCode.residualOverrides, {},
    'a null deletion prunes the previous residual entry for the deleted collection');
  assert.ok(!draft.baseManifest.config.world?.files?.collections?.deliveries,
    'a null deletion also removes the base config entry');
}

// --- H2: a failed merge restores the draft atomically ----------------------
{
  const draft = customDraft();
  draft.briefing = 'Keep Me';
  const source = `OVERRIDES = {"briefing": "Changed"}
from trulab.world_sdk import WorldHandler
class BoomWorld(WorldHandler):
    pass
`;
  const parsed = parseCustomCode(source);
  Object.defineProperty(parsed, 'handler_summary', {
    enumerable: true,
    get() { throw new Error('forced merge failure'); },
  });
  const snapshot = structuredClone({...draft, customCode: draft.customCode || null});
  assert.throws(
    () => commitCustomCodeMerge(draft, {reqId: 1, draftRev: 0, fileName: 'boom.py', source, parsed, conflicts: []}, {uploads: new Map()}),
    /forced merge failure/,
  );
  assert.equal(draft.briefing, 'Keep Me', 'hydration is rolled back');
  assert.deepEqual({...draft, customCode: draft.customCode || null}, snapshot, 'the draft is restored atomically');
}

// --- UI source contract ---------------------------------------------------
{
  const html = read('frontend/quick-start.html');
  assert.ok(html.includes('<html lang="en">'));
  const styles = read('frontend/builder/styles.css') + read('frontend/builder/refined.css');
  for (const value of ['min(1440px, 96vw)', '36px 32px 72px', 'min(46rem, 94vw)', 'min(48rem, 94vw)', '.advanced-panel',
    '.code-defined-panel', '.code-badge.from-code', '.code-badge.preset', '.code-json',
    '.custom-code-btn', '#code-tip', '.custom-code-btn:is(:hover,:focus-visible) + #code-tip',
    '.merge-conflict-table', '.merge-badge', '.merge-preview', '.merge-change-delete']) {
    assert.ok(styles.includes(value), 'layout keeps ' + value);
  }
  assert.ok(html.includes('<title>Quick Start · TruLab</title>'));
  for (const label of ['Quick Start', 'User Guide', 'Scenarios']) assert.ok(html.includes('>' + label + '<'), 'header label ' + label);
  assert.equal((html.match(/id="custom-code-dialog"/g) || []).length, 1, 'one Custom Code dialog');
  const dialog = html.slice(html.indexOf('<dialog id="custom-code-dialog"'), html.indexOf('</dialog>', html.indexOf('<dialog id="custom-code-dialog"')));
  assert.ok(!dialog.includes('<textarea'), 'the Custom Code dialog has no in-browser code textarea');
  for (const label of ['Download Current .py</button>', 'Upload .py File', 'Event files (optional)',
    'scenario_custom_code.py', 'aria-describedby="custom-code-intro"',
    'Use Python to define rules and behaviors beyond the visual editor.',
    'review the changes before applying them', 'edit those settings in the form afterward',
    'scenario.json', 'world/handler.py', '--allow-custom-handler', 'additional rules as JSON'])
    assert.ok(dialog.includes(label), 'Custom Code UI includes ' + label);
  assert.match(styles, /\.custom-code-btn\s*\{[^}]*background:\s*#fbf1de/);

  // The VS Code-style conflict confirmation dialog is wide, explicit and has
  // exactly the two required actions.
  assert.equal((html.match(/id="merge-confirm-dialog"/g) || []).length, 1, 'one merge confirmation dialog');
  const mergeDialog = html.slice(
    html.indexOf('<dialog id="merge-confirm-dialog"'),
    html.indexOf('</dialog>', html.indexOf('<dialog id="merge-confirm-dialog"')),
  );
  for (const label of ['Apply &amp; Merge', '>Cancel<', 'Incoming from Custom Code', 'id="merge-conflict-list"',
    'Applying this file will merge these changes into your current configuration. Afterwards, any UI edits you make will take effect normally.']) {
    assert.ok(mergeDialog.includes(label), 'merge dialog includes ' + label);
  }
  assert.ok(html.includes('id="page-help"'));
  assert.ok(html.includes('id="editor"'));
  assert.ok(html.includes('aria-label="Scenario configuration steps"'));

  const sources = readdirSync(new URL('frontend/builder/', root)).filter(name => name.endsWith('.mjs'));
  const builderDir = new URL('frontend/builder/', root);
  for (const legacy of ['activity.mjs', 'openlibrary.mjs']) {
    assert.equal(existsSync(new URL(legacy, builderDir)), false, legacy + ' must not exist');
  }
  const cjk = /[\u4e00-\u9fff]/;
  for (const name of [...sources.map(file => 'frontend/builder/' + file), 'frontend/quick-start.html']) {
    const text = read(name);
    assert.ok(!cjk.test(text), name + ' contains Chinese UI text');
    const legacyNames = ['Code ' + 'Escape ' + 'Hatch', '/api/' + 'escape' + '-hatch',
      'custom' + 'CodeHatch', 'escape' + '-hatch.mjs', 'escape' + 'Hatch'];
    for (const legacyName of legacyNames) {
      assert.ok(!text.includes(legacyName), name + ' still references ' + legacyName);
    }
    for (const legacy of ['isolated_copy', 'world.documents', 'ws.submit', 'ch_', 'Back to Task Templates',
      'schema_version: "2.0"', "schema_version: '2.0'"]) {
      assert.ok(!text.includes(legacy), name + ' still references ' + legacy);
    }
  }
  const app = read('frontend/builder/app.mjs');
  assert.ok(app.includes("const labels = ['Scenario', 'Agents', 'World', 'Tasks', 'Run'];"));
  for (const label of ['Scenario', 'Agents', 'World', 'Tasks', 'Run', 'Open Library', 'Create Custom Scenario',
    'Custom Code', 'Example Tasks', 'renderCodePanel(draft, step, uploads)',
    'aria-controls="custom-code-dialog"', 'aria-describedby="code-tip"', 'role="tooltip"',
    'Customize your scenario with Python.', 'draft.customCodeEdited = true', 'clearCustomCode(draft)', 'clearCustomCode',
    'buildCurrentCustomCodePy(draft, uploads)', "scenario_custom_code.py",
    'let draftRevision = 0;', 'let uploadRequestId = 0;', 'let customCodeBusy = false;', 'let pendingCustomCodeMerge = null;',
    'detectCustomCodeConflicts(draft, uploads, parsed, source)',
    'commitCustomCodeMerge(draft, pending, {assets: presetAssets, uploads})',
    'guardCustomCodeSync()', 'Finish or cancel the pending Custom Code update first.',
    'merge-apply', 'merge-cancel', 'applyPendingCustomCodeMerge()', 'closeMergeConfirmDialog()',
    'pruneCustomCodeResidual(draft, \'files\', removed.itemId || removed.name)',
    'pruneCustomCodeResidual(draft, kind, identifier)',
    'UI Setting', 'Defined in Code', 'Replace', 'Remove']) {
    assert.ok(app.includes(label), 'app uses ' + label);
  }
  assert.ok((app.match(/guardCustomCodeSync\(\)/g) || []).length >= 5,
    'Save, Start Run, Preview JSON and Download Package are all guarded while Custom Code is pending');
  assert.ok(app.includes("mergeConfirmDialog.addEventListener('close'")
    && app.includes("mergeConfirmDialog.addEventListener('cancel'"),
  'native close and ESC clear the pending merge');

  // Open Library uses the exact same editable World sections as every other
  // scenario; the read-only "Packaged World Topology" summary is gone.
  assert.ok(!app.includes('presetWorldPage'), 'the World step has no preset-only renderer');
  assert.ok(!app.includes('Packaged World Topology'), 'the read-only packaged topology box is removed');
  const worldStart = app.indexOf('function worldPage()');
  const worldEnd = app.indexOf('function databaseSection()');
  assert.ok(worldStart >= 0 && worldEnd > worldStart, 'worldPage and databaseSection exist');
  const worldPageSource = app.slice(worldStart, worldEnd);
  for (const section of ['databaseSection()', 'filesSection()', 'workspacesSection()', 'mountsSection()']) {
    assert.ok(worldPageSource.includes(section), 'the World step always renders ' + section);
  }
  assert.ok(worldPageSource.includes('function worldPage()') && !worldPageSource.includes('draft.preset'),
    'worldPage renders the same editable sections for the Open Library preset and custom scenarios');
  assert.ok(app.includes('draft.preset && draft.databaseReplaced'), 'the preset Database offers Use Bundled Database');
  assert.ok(app.includes('data-action="reset-database">Use Bundled Database'), 'the reset action is rendered');
  for (const marker of ["markWorldCustomized('files')", "markWorldCustomized('workspaces')", "markWorldCustomized('database')",
    'markWorldCustomized(fieldset.dataset.selKind)', 'if (WORLD_KINDS.has(editing.kind)) candidate.worldCustomized = true']) {
    assert.ok(app.includes(marker), 'a hydrated World edit sets worldCustomized: ' + marker);
  }

  assert.ok(!app.includes('View Python source'), 'the app never renders a Python source viewer');
  const codeView = read('frontend/builder/code-view.mjs');
  assert.ok(codeView.includes('export function definedInCodeForStep(draft, step, uploads'));
  assert.ok(codeView.includes('code-json'));
  assert.ok(!codeView.includes('View Python source'));
  assert.ok(!codeView.includes('JSON.stringify(source'), 'no raw source is rendered');
  const residualModule = read('frontend/builder/residual.mjs');
  assert.ok(residualModule.includes('export function nonUiWorld'));
  assert.ok(residualModule.includes('export function nonUiTaskConfig'));
  assert.ok(residualModule.includes('export function hasNonDefaultCustomCode'));
  const pageHelp = read('frontend/builder/page-help.mjs');
  assert.match(pageHelp, /Select Code to customize your scenario with Python/);
  assert.match(pageHelp, /review conflicts before applying changes/);
  assert.match(pageHelp, /keep editing the merged settings in the form/);
  assert.match(pageHelp, /saves them in scenario\.json/);
  const customCodeModule = read('frontend/builder/custom-code.mjs');
  assert.ok(customCodeModule.includes('export function buildCurrentCustomCodePy(draft, uploads'));
  assert.ok(customCodeModule.includes('export function applyResidualOverrides'));
  assert.ok(customCodeModule.includes('export function clearCustomCode'));
  assert.ok(customCodeModule.includes('export function stripOverridesFromPython(source)'),
    'the packaged source stripper is exported');
  assert.ok(customCodeModule.includes('export function detectCustomCodeConflicts(draft, uploads = new Map(), parsed = null, source = \'\')'),
    'the pure conflict detector is exported');
  assert.ok(app.includes("/api/custom-code/parse"), 'app parses through the Custom Code endpoint');
  assert.ok(app.includes("/api/custom-code/template"), 'app downloads the Custom Code template');
  assert.ok(app.includes("scenario_custom_code.py"), 'the download is scenario_custom_code.py');
  assert.ok(app.includes("data.capabilities.custom_code"), 'app checks the custom_code capability');
  assert.match(app, /class="custom-code-btn"[^>]*>[\s\S]*?<\/svg>\s*Code\s*<\/button>/);
  assert.match(app, /<svg class="wrench-icon"/);
  assert.doesNotMatch(app, /custom-code-btn is-edited|Custom Code \(modified\)/);
  for (const name of [...sources]) {
    const text = read('frontend/builder/' + name);
    assert.ok(!/Retail(?! Operations)|Warehouse|Administration/.test(text), name + ' keeps placeholder scenarios');
  }
  assert.ok(!/Retail|Warehouse|Administration/.test(app), 'no placeholder scenario cards remain');
  assert.ok(app.includes('showTaskGallery(draft)'), 'the task gallery is preset-only');
  const model = read('frontend/builder/model.mjs');
  assert.ok(model.includes("schema_version: '3.0'"));
  assert.ok(model.includes('export function pruneCustomCodeResidual(draft, kind, identifier)'),
    'the residual pruning helper is exported for UI deletes');
  assert.ok(model.includes('stripOverridesFromPython(draft.customCode.source)'),
    'buildPackageBytes strips OVERRIDES from the packaged world/handler.py');
  assert.ok(!model.includes('world.documents'));
  assert.ok(!model.includes('isolated_copy'));
  assert.ok(!model.includes('escapeHatch'));
}

// --- C2 catalog, Save dialog and Run Artifact Manager contracts ----------
{
  const html = read('frontend/quick-start.html');
  const app = read('frontend/builder/app.mjs');
  const run = read('frontend/builder/run.mjs');
  const openlibrary = read('frontend/builder/bundle.mjs');

  // Save dialog markup, in English, with every field the Run step drives.
  assert.equal((html.match(/id="save-dialog"/g) || []).length, 1, 'one save dialog');
  const start = html.indexOf('<dialog id="save-dialog"');
  const dialog = html.slice(start, html.indexOf('</dialog>', start));
  assert.ok(dialog.includes('Save Scenario or Case'), 'save dialog title');
  assert.ok(dialog.includes('Save as Scenario') && dialog.includes('Save as Case'), 'both save modes');
  assert.ok(dialog.includes('name="save-mode"'), 'save mode radio group');
  assert.ok(dialog.includes('id="save-error"'), 'inline save error box');
  assert.ok(dialog.includes('Parent Scenario') && dialog.includes('id="save-parent"'), 'parent scenario select');
  assert.ok(dialog.includes('Case Name') && dialog.includes('id="save-case-name"'), 'case name input');
  assert.ok(dialog.includes('Scenario Name') && dialog.includes('id="save-scenario-name"'), 'scenario name input');

  // Dynamic catalog with expandable nested Cases.
  const saved = {name: 'my_project', cases: [{name: 'baseline'}]};
  const builtins = ['cooperbench', 'openlibrary_sampled', 'scenario_template', 'science_virtual_lab', 'tau_retail_fulfillment'];
  const rows = quickStartCatalog([saved, ...builtins.map(name => ({name}))]);
  const home = Array.from(read('frontend/TruLab.html').matchAll(/<button [^>]*data-example="[^"]+"[^>]*>([^<]+)<\/button>/g), m => m[1]);
  assert.deepEqual(home, ['Open Library', 'Retail Operations', 'Scientific Research']);
  assert.deepEqual(rows.map(item => item.displayName || item.name), [...home, saved.name]);
  assert.deepEqual(rows.at(-1), saved);
  assert.deepEqual(quickStartCatalog([]), []);
  for (const value of ['/api/scenarios', 'catalogScenarios', 'data-catalog-search', 'cases-panel',
    'data-action="toggle-cases"', 'data-action="open-scenario"', 'data-action="open-case"',
    '>Open</span>', 'Choose a scenario', 'Search scenarios and cases',
    'catalog-case-count', 'refreshCatalog']) {
    assert.ok(app.includes(value), 'catalog UI includes ' + value);
  }

  assert.match(app, /class="catalog-main" data-action="open-scenario"/);
  assert.doesNotMatch(app, /toggle-scenario|Open Scenario/);
  assert.match(html, /<nav class="header-label" aria-label="Breadcrumb">[\s\S]*?id="scenario-path" aria-current="page"/);
  assert.doesNotMatch(app, /origin-chip/);
  assert.doesNotMatch(app, /class="(?:page-lede|catalog-description|catalog-slug)"/);
  assert.ok(html.includes('href="TruLab.html#home"') && html.includes('href="user-guide.html"'));

  // Save flow: validate, package, POST, 409 shown inline, warnings shown, and a
  // Case locks the parent Scenario and the save target.
  for (const value of ["saveTargetModes(draft).length === 1", 'setSaveMode', "modeField.hidden = caseOrigin",
    "caseParent(draft)", "'/api/scenarios/save'", "'X-Quickstart-Request': '1'", 'editing_origin: draft.origin',
    'package_zip_base64: bytesToBase64(bytes)', 'response.status === 409', 'showSaveError',
    'applySavedTarget', 'adoptSavedManifest', 'new Map(unzipEntries(bytes))', 'refreshCatalog()', 'saveNotice', 'saveWarnings', 'Warning:']) {
    assert.ok(app.includes(value), 'save flow includes ' + value);
  }
  assert.deepEqual(saveTargetModes({origin: {kind: 'case', scenario: 'demo', case: 'one'}}), ['case'],
    'a Case saves only as a Case');
  assert.equal(caseParent({origin: {kind: 'case', scenario: 'demo', case: 'one'}}), 'demo');
  assert.deepEqual(saveTargetModes({origin: {kind: 'scenario', scenario: 'demo', case: null}}), ['scenario', 'case']);
  assert.deepEqual(saveTargetModes(emptyDraft()), ['scenario', 'case']);

  const directory = app.slice(app.indexOf('function agentsPage('), app.indexOf('function worldPage('));
  assert.match(directory, /class="agent-profile" data-edit="agents"/);
  assert.match(directory, /data-agent-page="groups"/);
  assert.doesNotMatch(directory, /<details/);

  // Per-Scenario Run Artifact Manager replaces the inline activity wall.
  for (const value of ['>Chat</a>', '>Trace</a>', 'Delete Run', 'data-delete-run',
    '/chat.html', '/trace.html', 'class="run-files"', '>Current</button>', 'data-run-details', 'All Runs',
    'scenario_ref:', 'runs-refresh', "method: method || 'POST'", "api('/api/runs/' + encodeURIComponent(runId), null, 'DELETE')",
    'data-run-filter="scenario"', 'data-run-filter="all"', 'Boolean(run.worker_active)', 'formatSize']) {
    assert.ok(run.includes(value), 'Run Artifact Manager includes ' + value);
  }
  assert.ok(!run.includes("from './activity.mjs'"), 'the dead activity import is removed');
  assert.ok(!run.includes('activity-layout'), 'the bulky inline activity wall is gone');
  assert.ok(!run.includes('trace-host'), 'the embedded viewer iframe is gone');
  assert.ok(run.includes('export function mountRun(getPayload, hasCustomHandler = () => false, getScenarioRef = () => null)'),
    'mountRun receives the scenario reference');
  assert.ok(run.includes('scenario_ref: getScenarioRef()'), 'POST /api/runs sends scenario_ref');

  assert.ok(openlibrary.includes('export function openLibraryDraft'));
  assert.ok(openlibrary.includes('export function draftFromBundle'));
  assert.ok(app.includes('draftFromBundle'));
  assert.ok(app.includes('mountRun(runPayload, draftHasHandler, () => draft.scenarioRef)'));
}

{
  const {renderUsage, runPanel, runEntry} = await import('../frontend/builder/run.mjs');
  const panel = runPanel();
  const saved = {run_id:'example', scenario:'openlibrary_sampled', updated_at:'2026-01-01T12:00:00Z',
    status:'completed', files:[{name:'usage.json',url:'/usage.json'}]};
  const compact = runEntry(saved, true);
  const quiet = runEntry({...saved, status: 'incomplete', exit_reason: 'converged'}, false);
  assert.match(quiet, /Incomplete/);
  assert.match(quiet, /Converged/);
  const limited = runEntry({...saved, exit_reason: 'duration_limit'}, false);
  assert.match(limited, /Time limit reached/);
  assert.doesNotMatch(limited, /Converged/);
  assert.match(compact, /aria-expanded="false".*<strong class="run-id">example<\/strong><time/);
  assert.doesNotMatch(compact, /run-card-actions|run-files|run-meter|openlibrary_sampled|Delete Run/);
  for (const card of [runEntry(saved, false), runEntry(saved, true, true)]) {
    assert.match(card, />Chat<\/a>/);
    assert.match(card, />Trace<\/a>/);
    assert.match(card, />1 file<\/strong>/);
    assert.equal(card.match(/class="run-id"/g).length, 1);
    assert.equal(card.match(/class="run-time"/g).length, 1);
  }
  const steps = panel.match(/<li class="run-step">[\s\S]*?<\/li>/g);
  assert.equal(steps.length, 3);
  assert.match(steps[0], /id="configure-state"[^>]*>configure<[\s\S]*id="model-key"[\s\S]*id="run-duration"/);
  assert.match(steps[1], /data-run-action="health"[\s\S]*id="environment-issues"/);
  assert.match(steps[2], /data-run-action="start" disabled/);
  assert.match(steps[2], /Start\s*<\/button>/);
  assert.ok(panel.includes('Run History') && panel.includes('id="environment-issues" role="status" hidden'));
  assert.match(panel, /data-run-action="health".*aria-describedby="environment-issues"/);
  assert.doesNotMatch(panel, /environment-alert|environment-dialog|data-run-action="issues"/);
  assert.match(panel, /<select id="harness"[^>]*>\s*<option value="pi">Pi<\/option>\s*<option value="dsh">dsh<\/option>/);
  assert.ok(panel.includes('id="model-key"'));
  assert.match(panel, /<option value="custom">Custom<\/option>/);
  assert.match(panel, /id="custom-minutes" type="number" min="1" max="60" step="1" required disabled/);
  assert.match(panel, /data-run-action="runs-refresh" aria-label="Refresh run history" aria-controls="run-list"/);
  assert.doesNotMatch(panel, /Saved Runs &amp; Artifacts|review-grid/);
  assert.match(panel, /data-run-action="start" disabled/, 'wait for environment checks before starting');
  assert.match(panel, /href="user-guide.html#troubleshooting"/);
  assert.doesNotMatch(panel, /harness-hint|workspace-note|Start a run above/);
  const usage = {records: 2, metered: 1, total_tokens: 1200, input_tokens: 800, output_tokens: 100,
    cache_read_tokens: 250, cache_write_tokens: 50, partial: true, by_agent: {a: {}}, by_model: {'vendor/<model>': {}}};
  const html = renderUsage({usage, agents: [{id: 'a', name: '<Alice>'}]});
  assert.match(html, /1,200 tokens/);
  assert.match(html, /Partial data/);
  assert.match(html, /&lt;Alice&gt;/);
  assert.ok(html.includes('vendor/&lt;model&gt;'));
  assert.doesNotMatch(html, /<model>|Billed|USD|cost|Priced/i);
  assert.match(renderUsage({usage}, true), /Cache read <b>250/);
  assert.match(renderUsage({usage: {partial: true, total_tokens: null}}), /Token usage unavailable/);
  assert.match(renderUsage({usage: {total_tokens: 0}}), /0 tokens/);
  assert.doesNotMatch(renderUsage({usage: {input_tokens: 5, partial: true}}, true), /—|Cache read/);
}

// Python also consumes this exact frontend payload through the current scenario loader.
if (process.argv.includes('--emit')) {
  const files = new Map([['database', new MemoryFile('openlibrary.sqlite', 'SQLite format 3\0')]]);
  const draft = openLibraryDraft(manifest);
  draft.agents[0].enabled = false;
  draft.events = [
    {id: 'notify', type: 'task_update', seconds: 2, taskId: draft.tasks[0].id, body: 'Updated guidance.'},
    {id: 'activate', seconds: 1, type: 'agent_wake', agentId: draft.agents[0].id},
  ];
  process.stdout.write(JSON.stringify(serialize(draft, files)));
} else {
  console.log('PASS: five-step English builder, 3-primitive world model, unified Custom Code, H2 conflict-gated merge and single-source packaging, Defined in Code panels, package run and Open Library preset contract');
}
