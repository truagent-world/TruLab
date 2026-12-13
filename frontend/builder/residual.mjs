// Non-UI residual configuration for the TruAgent builder.
//
// Every L1 setting that an editable UI control can express is hydrated into the
// draft (see bundle.mjs).  This module keeps the *other* settings: the
// structured rules that only a scenario package or a Custom Code file can carry
// (row policies, column rules, extra file keys, a custom task machine, template
// tasks, world-triggered events, the WorldHandler summary, ...).
//
// The helpers are pure and import nothing else, so both the JSON-only
// "Defined in Code" panel (code-view.mjs) and the downloadable Custom Code
// generator (custom-code.mjs) can share exactly one definition of "non-UI".

const DEFAULT_TASK_STATES = Object.freeze({
  open: Object.freeze({phase: 'unassigned'}),
  claimed: Object.freeze({phase: 'active'}),
  done: Object.freeze({phase: 'terminal'}),
});

const DEFAULT_TASK_TRANSITIONS = Object.freeze({
  claim: Object.freeze({from: Object.freeze(['open']), to: 'claimed', by: Object.freeze(['eligible'])}),
  release: Object.freeze({from: Object.freeze(['claimed']), to: 'open', by: Object.freeze(['assignee'])}),
  complete: Object.freeze({from: Object.freeze(['claimed']), to: 'done', by: Object.freeze(['assignee'])}),
});

const DATABASE_UI_KEYS = new Set(['db', 'seed_sql', 'defaults', 'tables']);
const DATABASE_DEFAULT_UI_KEYS = new Set(['read_by', 'concurrency']);
const DATABASE_TABLE_UI_KEYS = new Set(['read_by', 'write_by', 'concurrency']);
const FILE_ITEM_UI_KEYS = new Set([
  'src', 'title', 'format', 'initial_content', 'read_by', 'write_by', 'append_by',
  'create_by', 'auto_stamp_actor', 'concurrency',
]);
const FILE_COLLECTION_UI_KEYS = new Set([
  'prefix', 'description', 'allowed_extensions', 'read_by', 'create_by', 'write_by',
  'concurrency', 'auto_stamp_actor',
]);
const WORKSPACE_UI_KEYS = new Set(['mode', 'access_by', 'branch']);
const WEB_MOUNT_UI_KEYS = new Set(['preset', 'allowed_by', 'allowed_domains', 'blocked_domains']);
const MCP_MOUNT_UI_KEYS = new Set(['type', 'transport', 'command', 'url', 'allow_tools', 'allowed_by']);
const UI_EVENT_ACTION_TYPES = new Set(['task_create', 'task_update', 'agent_wake', 'agent_suspend']);

export const ACTIVE_OVERRIDE_KEYS = Object.freeze([
  'world', 'task_machine', 'task_templates', 'tasks', 'events',
]);

export function isPlainObject(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function asObject(value) {
  return isPlainObject(value) ? value : {};
}

function asArray(value) {
  return Array.isArray(value) ? value : [];
}

function clone(value) {
  return value === undefined ? undefined : structuredClone(value);
}

function withoutKeys(source, keys) {
  const result = {};
  for (const [key, value] of Object.entries(asObject(source))) {
    if (!keys.has(key)) result[key] = clone(value);
  }
  return result;
}

function isEmptyObject(value) {
  return isPlainObject(value) && Object.keys(value).length === 0;
}

// Stable stringify used to detect duplicate tasks/events while merging.
export function canonicalJson(value) {
  if (Array.isArray(value)) return '[' + value.map(canonicalJson).join(',') + ']';
  if (isPlainObject(value)) {
    return '{' + Object.keys(value).sort().map(key => JSON.stringify(key) + ':' + canonicalJson(value[key])).join(',') + '}';
  }
  return JSON.stringify(value ?? null);
}

// ---------------------------------------------------------------------------
// World
// ---------------------------------------------------------------------------

export function nonUiDatabase(database) {
  if (!isPlainObject(database)) return null;
  const residual = withoutKeys(database, DATABASE_UI_KEYS);
  const defaults = withoutKeys(database.defaults, DATABASE_DEFAULT_UI_KEYS);
  if (Object.keys(defaults).length) residual.defaults = defaults;
  const tables = {};
  for (const [name, spec] of Object.entries(asObject(database.tables))) {
    const table = withoutKeys(spec, DATABASE_TABLE_UI_KEYS);
    if (Object.keys(table).length) tables[name] = table;
  }
  if (Object.keys(tables).length) residual.tables = tables;
  return Object.keys(residual).length ? residual : null;
}

export function nonUiFiles(files) {
  if (!isPlainObject(files)) return null;
  const residual = {};
  const items = {};
  for (const [id, spec] of Object.entries(asObject(files.items))) {
    const item = withoutKeys(spec, FILE_ITEM_UI_KEYS);
    if (Object.keys(item).length) items[id] = item;
  }
  if (Object.keys(items).length) residual.items = items;
  const collections = {};
  for (const [id, spec] of Object.entries(asObject(files.collections))) {
    const collection = withoutKeys(spec, FILE_COLLECTION_UI_KEYS);
    if (Object.keys(collection).length) collections[id] = collection;
  }
  if (Object.keys(collections).length) residual.collections = collections;
  for (const [key, value] of Object.entries(files)) {
    if (key === 'items' || key === 'collections') continue;
    residual[key] = clone(value);
  }
  return Object.keys(residual).length ? residual : null;
}

export function nonUiWorkspaces(workspaces) {
  if (!isPlainObject(workspaces)) return null;
  const residual = {};
  for (const [id, spec] of Object.entries(workspaces)) {
    const workspace = withoutKeys(spec, WORKSPACE_UI_KEYS);
    if (Object.keys(workspace).length) residual[id] = workspace;
  }
  return Object.keys(residual).length ? residual : null;
}

export function nonUiMounts(mounts) {
  if (!isPlainObject(mounts)) return null;
  const residual = {};
  for (const [name, spec] of Object.entries(mounts)) {
    const mount = asObject(spec);
    const uiKeys = mount.type === 'mcp' || mount.transport !== undefined || mount.allow_tools !== undefined
      ? MCP_MOUNT_UI_KEYS
      : WEB_MOUNT_UI_KEYS;
    const rest = withoutKeys(mount, uiKeys);
    if (Object.keys(rest).length) residual[name] = rest;
  }
  return Object.keys(residual).length ? residual : null;
}

// Only non-UI L1 world rules survive here.  Hydrated permissions, locking,
// file access and workspace topology are omitted because the editable controls
// own them now; `handler` and `description` are surfaced separately.
export function nonUiWorld(world) {
  if (!isPlainObject(world)) return null;
  const residual = {};
  const database = nonUiDatabase(world.database);
  if (database) residual.database = database;
  const files = nonUiFiles(world.files);
  if (files) residual.files = files;
  const workspaces = nonUiWorkspaces(world.workspaces);
  if (workspaces) residual.workspaces = workspaces;
  const mounts = nonUiMounts(world.mounts);
  if (mounts) residual.mounts = mounts;
  for (const [key, value] of Object.entries(world)) {
    if (['database', 'files', 'workspaces', 'mounts', 'description', 'handler'].includes(key)) continue;
    residual[key] = clone(value);
  }
  return Object.keys(residual).length ? residual : null;
}

// ---------------------------------------------------------------------------
// Tasks, task machine and events
// ---------------------------------------------------------------------------

function deepEqual(left, right) {
  return canonicalJson(left) === canonicalJson(right);
}

export function nonUiTaskMachine(machine) {
  if (!isPlainObject(machine)) return null;
  const residual = {};
  const states = asObject(machine.states);
  const transitions = asObject(machine.transitions);
  if (Object.keys(states).length && !deepEqual(states, DEFAULT_TASK_STATES)) residual.states = clone(states);
  if (Object.keys(transitions).length && !deepEqual(transitions, DEFAULT_TASK_TRANSITIONS)) residual.transitions = clone(transitions);
  if (typeof machine.member_policy === 'string' && machine.member_policy !== 'retain') {
    residual.member_policy = machine.member_policy;
  }
  for (const [key, value] of Object.entries(machine)) {
    if (['max_claims_per_turn', 'states', 'transitions', 'member_policy'].includes(key)) continue;
    residual[key] = clone(value);
  }
  return Object.keys(residual).length ? residual : null;
}

export function isUiTask(raw) {
  const task = asObject(raw);
  if (typeof task.title !== 'string' || typeof task.instruction !== 'string') return false;
  if (typeof task.template === 'string') return false;
  if (isPlainObject(task.params) && Object.keys(task.params).length) return false;
  if (Array.isArray(task.tags) && task.tags.length) return false;
  return true;
}

export function isUiEvent(raw, taskPredicate = isUiTask) {
  const event = asObject(raw);
  const trigger = asObject(event.trigger);
  if (trigger.type !== 'at') return false;
  if (event.blocking === true) return false;
  if (Number(trigger.seconds) < 0) return false;
  if (Number(event.max_fires) > 1) return false;
  if (Number(event.cooldown_seconds) > 0) return false;
  const actions = asArray(event.actions);
  if (actions.length !== 1) return false;
  const action = asObject(actions[0]);
  if (!UI_EVENT_ACTION_TYPES.has(action.type)) return false;
  if (action.type === 'task_create') return taskPredicate(action);
  if (action.type === 'task_update') return typeof action.body === 'string';
  return typeof action.agent === 'string';
}

export function uiTasks(tasks) {
  return asArray(tasks).map(asObject).filter(isUiTask);
}

export function nonUiTasks(tasks) {
  return asArray(tasks).map(asObject).filter(task => !isUiTask(task));
}

export function uiEvents(events, taskPredicate = isUiTask) {
  return asArray(events).map(asObject).filter(event => isUiEvent(event, taskPredicate));
}

export function nonUiEvents(events, taskPredicate = isUiTask) {
  return asArray(events).map(asObject).filter(event => !isUiEvent(event, taskPredicate));
}

// The four residual task blocks, in canonical order.  Empty blocks are omitted
// so the Defined in Code panel never renders an empty section.
export function nonUiTaskConfig(config) {
  const source = asObject(config);
  const residual = {};
  const machine = nonUiTaskMachine(source.task_machine);
  if (machine) residual.task_machine = machine;
  const templates = asObject(source.task_templates);
  if (Object.keys(templates).length) residual.task_templates = clone(templates);
  const tasks = nonUiTasks(source.tasks);
  if (tasks.length) residual.tasks = tasks;
  const events = nonUiEvents(source.events);
  if (events.length) residual.events = events;
  return Object.keys(residual).length ? residual : null;
}

// ---------------------------------------------------------------------------
// Merge helpers
// ---------------------------------------------------------------------------

export function deepMergeResidual(base, override) {
  if (!isPlainObject(override)) return clone(override);
  const result = isPlainObject(base) ? clone(base) : {};
  for (const [key, value] of Object.entries(override)) {
    if (value === null) {
      // Keep the deletion instruction: applying it to the UI-built config
      // removes a nested entry that the base residual may not carry.
      result[key] = null;
    } else if (isPlainObject(value)) {
      result[key] = deepMergeResidual(result[key], value);
    } else {
      result[key] = clone(value);
    }
  }
  return result;
}

function appendUnique(base, addition) {
  const result = Array.isArray(base) ? clone(base) : [];
  const seen = new Set(result.map(canonicalJson));
  for (const item of asArray(addition)) {
    const key = canonicalJson(item);
    if (seen.has(key)) continue;
    seen.add(key);
    result.push(clone(item));
  }
  return result;
}

// Merge one residual block over another.  `world`, the task machine and the
// task templates merge recursively (like applyCustomCodeOverrides); tasks and
// events append without duplicating entries that are already present.
export function mergeResidual(base, override) {
  const left = asObject(base);
  const right = asObject(override);
  const result = clone(left);
  for (const key of ACTIVE_OVERRIDE_KEYS) {
    if (!Object.hasOwn(right, key)) continue;
    const value = right[key];
    if (key === 'tasks' || key === 'events') {
      result[key] = appendUnique(result[key], value);
    } else if (key === 'world' || key === 'task_machine' || key === 'task_templates') {
      const merged = deepMergeResidual(result[key], value);
      if (merged && Object.keys(asObject(merged)).length) result[key] = merged;
      else delete result[key];
    } else if (value !== null) {
      result[key] = clone(value);
    }
  }
  return result;
}

// ---------------------------------------------------------------------------
// Draft-level helpers
// ---------------------------------------------------------------------------

// Residual overrides for an uploaded Custom Code file: every UI-expressible
// field is dropped because hydration writes it into the editable controls.
export function residualOverrides(overrides) {
  const source = asObject(overrides);
  const residual = {};
  const world = nonUiWorld(source.world);
  if (world) residual.world = world;
  const machine = nonUiTaskMachine(source.task_machine);
  if (machine) residual.task_machine = machine;
  const templates = asObject(source.task_templates);
  if (Object.keys(templates).length) residual.task_templates = clone(templates);
  const tasks = nonUiTasks(source.tasks);
  if (tasks.length) residual.tasks = tasks;
  const events = nonUiEvents(source.events);
  if (events.length) residual.events = events;
  return residual;
}

export function residualFromConfig(config) {
  const source = asObject(config);
  const residual = {};
  const world = nonUiWorld(source.world);
  if (world) residual.world = world;
  const taskConfig = nonUiTaskConfig(source);
  if (taskConfig) Object.assign(residual, taskConfig);
  return residual;
}

// Base scenario/case rules first, uploaded Custom Code residual second so the
// uploaded file wins on conflict.
export function residualForDraft(draft) {
  const source = draft && typeof draft === 'object' ? draft : {};
  const base = source.baseManifest?.config || source.preset?.config || null;
  let residual = base ? residualFromConfig(base) : {};
  const custom = source.customCode?.residualOverrides
    || (source.customCode ? residualOverrides(source.customCode.overrides) : null);
  if (custom) residual = mergeResidual(residual, custom);
  return residual;
}

export function handlerSummaryForDraft(draft) {
  if (!draft || typeof draft !== 'object') return null;
  if (draft.customCode) {
    return draft.customCode.has_handler && isPlainObject(draft.customCode.handler_summary)
      ? clone(draft.customCode.handler_summary)
      : null;
  }
  const summary = draft.presetCode?.summary;
  return isPlainObject(summary) ? clone(summary) : null;
}

// Strip the summary to the clean structured contract rendered in the panel and
// embedded in the downloadable Custom Code file.
export function cleanHandlerSummary(summary) {
  if (!isPlainObject(summary)) return null;
  return {
    class_name: summary.class_name || 'WorldHandler',
    actions: asArray(summary.actions).map(clone),
    queries: asArray(summary.queries).map(clone),
    guards: asArray(summary.guards).map(clone),
    invariants: asArray(summary.invariants).map(clone),
  };
}

export function hasResidualContent(residual) {
  return isPlainObject(residual) && Object.keys(residual).length > 0;
}

// A description is documentation, not an override: a loaded Scenario that only
// carries descriptive residual metadata (for example a workspace description)
// is still a pure-UI draft and must not light up the Custom Code wrench.
function hasNonDescriptiveContent(value) {
  if (!isPlainObject(value)) return false;
  for (const [key, child] of Object.entries(value)) {
    if (key === 'description') continue;
    if (isPlainObject(child)) {
      if (hasNonDescriptiveContent(child)) return true;
    } else if (Array.isArray(child)) {
      if (child.length) return true;
    } else if (child !== null && child !== undefined) {
      return true;
    }
  }
  return false;
}

// The single definition of "this scenario carries Custom Code", shared by the
// top-right wrench indicator and the help copy.  It is true when ANY non-UI
// Custom Code exists: an uploaded .py file, event payloads, a WorldHandler, or
// residual non-UI OVERRIDES / Defined in Code rules.  A fresh blank draft, a
// pure-UI scenario such as cooperbench, and a draft after Clear all return
// false, so the wrench only marks a real deviation from the blank default.
export function hasNonDefaultCustomCode(draft) {
  if (!draft || typeof draft !== 'object') return false;
  if (draft.customCodeEdited === true || Boolean(draft.customCode)) return true;
  if (Array.isArray(draft.eventPayloads) && draft.eventPayloads.length > 0) return true;
  if (Boolean(handlerSummaryForDraft(draft))) return true;
  if (Boolean(draft.presetCode && String(draft.presetCode.source || '').trim())) return true;
  const residual = residualForDraft(draft);
  return hasResidualContent(residual) && hasNonDescriptiveContent(residual);
}

export {isEmptyObject};
