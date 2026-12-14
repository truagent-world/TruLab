// Pure scenario model for the TruAgent Quick Start builder.
//
// The builder follows one path: a single scenario package with
// schema_version "3.0".  Open Library also works offline.
// World resources use the current v3
// vocabulary only: world.database, world.files (file.* tools),
// world.workspaces (readonly | shared | isolated | git), world.mounts.

import {applyResidualOverrides, stripOverridesFromPython} from './custom-code.mjs';
import {residualForDraft} from './residual.mjs';

export const uid = () => 'x' + globalThis.crypto.randomUUID().replaceAll('-', '').slice(0, 12);
export const NAME_PATTERN = /^[A-Za-z][A-Za-z0-9_-]{0,31}$/;
export const WORKSPACE_PATTERN = /^[A-Za-z][A-Za-z0-9_-]{0,63}$/;
export const COLLECTION_PATTERN = /^[A-Za-z][A-Za-z0-9_-]{0,31}$/;
export const MOUNT_PATTERN = /^[a-z][a-z0-9_-]{0,31}$/;
export const DELIVERY_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$/;
export const ADHOC_MODES = ['off', 'shared_peers', 'any'];
export const WORKSPACE_MODES = ['readonly', 'shared', 'isolated', 'git'];
export const WAKE_MODES = ['all', 'mention_only', 'none'];
export const EVENT_TYPES = ['task_create', 'task_update', 'agent_wake', 'agent_suspend'];

// Match the homepage examples, then keep locally saved scenarios accessible.
const examples = new Map([
  ['openlibrary_sampled', 'Open Library'],
  ['tau_retail_fulfillment', 'Retail Operations'],
  ['science_virtual_lab', 'Scientific Research'],
]);
const otherBuiltins = new Set(['cooperbench', 'scenario_template']);

export function quickStartCatalog(scenarios) {
  const byName = new Map(scenarios.map(item => [item.name, item]));
  const rows = [];
  for (const [name, displayName] of examples) {
    if (byName.has(name)) rows.push({...byName.get(name), displayName});
  }
  return rows.concat(scenarios.filter(item => !examples.has(item.name) && !otherBuiltins.has(item.name)));
}

export const allAgents = () => ({all: true, names: []});
export const noAgents = () => ({all: false, names: []});

export function emptyDraft() {
  return {
    title: '',
    briefing: '',
    worldDescription: '',
    schemaNotes: '',
    // Provenance of a Scenario or Case loaded from the local catalog.  A blank
    // custom draft keeps origin null and scenarioRef null.
    origin: null,
    scenarioRef: null,
    // Base manifest for a loaded Scenario or Case that is not the Open Library
    // preset: serializeBundle() overlays the UI state on top of it so
    // scenario-declared rules survive a save.
    baseManifest: null,
    codeEvents: [],
    // Scenario-declared tasks (for example template + params entries) that the
    // five-step task editor cannot represent.  They stay read-only and are
    // written back unchanged by serializeBundle().
    codeTasks: [],
    preset: null,
    // libraryTasks powers the Open Library gallery.  sourceTasks keeps the
    // original selector spelling for a loaded Scenario or Case without
    // creating a gallery.
    libraryTasks: [],
    sourceTasks: [],
    groups: [],
    agents: [],
    channels: [],
    tasks: [],
    events: [],
    database: {
      present: false,
      defaultsRead: allAgents(),
      concurrency: 'none',
      versionColumn: 'version',
      tables: [],
      // Absolute package-relative path of the loaded bundle database, kept so a
      // replacement is packed at the same location the manifest declares.
      sourcePath: null,
    },
    files: [],
    fileCollections: [],
    workspaces: [],
    mounts: [],
    defaultChannel: true,
    adhocChannels: 'off',
    maxClaims: 1,
    customCode: null,
    // True as soon as the user uploads Custom Code or adds event payload files.
    customCodeEdited: false,
    presetCode: null,
    eventPayloads: [],
    databaseReplaced: false,
    worldCustomized: false,
  };
}

export const isAgentEvent = type => type === 'agent_wake' || type === 'agent_suspend';

export function eventTasks(draft) {
  return [...draft.tasks, ...(draft.codeTasks || []), ...draft.events.filter(event => event.type === 'task_create')];
}

export function agentName(draft, id) {
  return draft.agents.find(agent => agent.id === id)?.name || '';
}

export function groupName(draft, id) {
  return draft.groups.find(group => group.id === id)?.name || '';
}

export function agentGroupNames(draft, agent) {
  return (agent.groups || []).map(id => groupName(draft, id)).filter(Boolean);
}

export function selectors(selection) {
  if (!selection || selection.all !== false) return ['*'];
  return [...new Set((selection.names || []).filter(Boolean))];
}

export function selectionLabel(selection, allLabel = 'All agents') {
  const values = selectors(selection);
  return values.includes('*') ? allLabel : values.join(', ');
}

export function taskAssignmentLabel(draft, task, label = name => name) {
  if (draft.agents.length === 1) return label(draft.agents[0].name);
  if (task.assignment === 'direct') return label(agentName(draft, task.assigneeId)) || 'Choose an assignee';
  if (task.allAgents !== false) return 'All agents';
  return (task.agentIds || []).map(id => agentName(draft, id)).filter(Boolean).map(label).join(', ') || 'All agents';
}

export function showTaskGallery(draft) {
  return Boolean(draft.preset);
}

// Keep unchecked cards and their edits in the editor only. The run, preview
// and package serializers all use draft.tasks as the active list.
export function taskCards(draft) {
  const cards = new Map();
  for (const task of [...draft.libraryTasks, ...(draft.galleryTasks || []), ...draft.tasks]) {
    cards.set(task.id, task);
  }
  return [...cards.values()];
}

export function selectTask(draft, id, selected) {
  const active = new Set(draft.tasks.map(task => task.id));
  if (selected) active.add(id);
  else active.delete(id);
  draft.galleryTasks = taskCards(draft);
  draft.tasks = draft.galleryTasks.filter(task => active.has(task.id));
}

// The preset runtime path accepts only role/task/channel membership changes.
// Anything that replaces the installed trusted handler or its world files must
// travel as a complete scenario package instead.
export function presetManifestEligible(draft) {
  return Boolean(draft.preset) && !draft.customCode && !draft.worldCustomized;
}

// Save targets offered by the Run step.  A draft opened from a Case is locked
// to that Case's parent Scenario; every other draft may save as either.
export function saveTargetModes(draft) {
  return draft?.origin?.kind === 'case' ? ['case'] : ['scenario', 'case'];
}

export function caseParent(draft) {
  return draft?.origin?.kind === 'case' ? draft.origin.scenario : null;
}

function isObject(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

const asObject = value => (isObject(value) ? value : {});

function previous(draft) {
  return draft.preset?.config || {};
}

function taskByRef(draft) {
  return eventTasks(draft).map(task => [task.id, task.ref ?? task.id]);
}

// ---------------------------------------------------------------------------
// Validation
// ---------------------------------------------------------------------------

export function validate(draft, uploads = new Map()) {
  const errors = [];
  const add = (step, message, target) => errors.push({step, message, target});
  const required = (value, step, label, target) => {
    if (!String(value ?? '').trim()) add(step, `${label} is required.`, target);
  };
  required(draft.title, 0, 'Scenario title', 'title');
  required(draft.briefing, 0, 'Shared briefing', 'briefing');
  if (new TextEncoder().encode(draft.briefing).length > 65536) {
    add(0, 'Shared briefing must be 64 KiB or less.', 'briefing');
  }

  const agentNames = new Set();
  const groupNames = new Set(draft.groups.map(group => group.name));
  const seenGroups = new Set();
  if (draft.groups.length > 32) add(1, 'Use at most 32 groups.', 'groups');
  for (const group of draft.groups) {
    if (!NAME_PATTERN.test(group.name)) {
      add(1, `Group "${group.name || 'Untitled'}" must start with a letter and use 1-32 letters, digits, underscore or hyphen.`, group.id);
    }
    if (seenGroups.has(group.name)) add(1, `Group name "${group.name}" is duplicated.`, group.id);
    seenGroups.add(group.name);
  }
  for (const agent of draft.agents) {
    if (!NAME_PATTERN.test(agent.name)) {
      add(1, `Agent "${agent.name || 'Untitled'}" must start with a letter and use 1-32 letters, digits, underscore or hyphen.`, agent.id);
    }
    if (agentNames.has(agent.name)) add(1, `Agent name "${agent.name}" is duplicated.`, agent.id);
    agentNames.add(agent.name);
    if (new TextEncoder().encode(agent.role || '').length > 4096) {
      add(1, `Agent "${agent.name}" role must be 4 KiB or less.`, agent.id);
    }
    const pool = Number(agent.poolCount ?? 1);
    if (!Number.isInteger(pool) || pool < 1 || pool > 50) {
      add(1, `Agent "${agent.name}" pool count must be an integer from 1 to 50.`, agent.id);
    }
    for (const id of agent.groups || []) {
      if (!draft.groups.some(group => group.id === id)) {
        add(1, `Agent "${agent.name}" references a missing group.`, agent.id);
      }
    }
  }
  for (const name of groupNames) {
    if (agentNames.has(name)) add(1, `Group name "${name}" must differ from every agent name.`, 'groups');
  }
  const expanded = draft.agents.reduce((count, agent) => count + Number(agent.poolCount ?? 1), 0);
  if (draft.agents.length && expanded > 50) add(1, 'The expanded agent count cannot exceed 50.', 'agents');
  if (!draft.agents.length) add(1, 'Add at least one agent.', 'agents');

  // Scenario identifiers.
  const channelNames = new Set();
  if (draft.channels.length > 64) add(3, 'Use at most 64 custom channels.', 'channels');
  for (const channel of draft.channels) {
    if (!NAME_PATTERN.test(channel.name)) {
      add(3, `Channel "${channel.name || 'Untitled'}" must start with a letter and use 1-32 letters, digits, underscore or hyphen.`, channel.id);
    }
    if (channelNames.has(channel.name)) add(3, `Channel name "${channel.name}" is duplicated.`, channel.id);
    channelNames.add(channel.name);
    if (!WAKE_MODES.includes(channel.wakeMode)) add(3, `Channel "${channel.name}" has an invalid wake mode.`, channel.id);
    if (!selectorListValid(draft, channel.access)) {
      add(3, `Channel "${channel.name}" needs at least one valid member.`, channel.id);
    }
  }
  if (!ADHOC_MODES.includes(draft.adhocChannels)) add(3, 'Ad-hoc channels must be off, shared_peers or any.', 'adhocChannels');
  if (!Number.isInteger(Number(draft.maxClaims)) || Number(draft.maxClaims) < 1) {
    add(3, 'Max claims per turn must be a positive integer.', 'maxClaims');
  }

  // World: database rules.
  const tableNames = new Set();
  for (const table of draft.database.tables) {
    if (!String(table.name || '').trim()) add(2, 'Every table override needs a table name.', table.id);
    if (tableNames.has(table.name)) add(2, `Table override "${table.name}" is duplicated.`, table.id);
    tableNames.add(table.name);
    if (!selectorListValid(draft, table.read) && !selectorListValid(draft, table.write)) {
      add(2, `Table "${table.name}" needs a read or write selection.`, table.id);
    }
    if (table.concurrency === 'optimistic' && !String(table.versionColumn || '').trim()) {
      add(2, `Table "${table.name}" needs a version column for optimistic locking.`, table.id);
    }
  }
  if (draft.database.concurrency === 'optimistic' && !String(draft.database.versionColumn || '').trim()) {
    add(2, 'Default optimistic locking needs a version column.', 'databaseConcurrency');
  }
  if (!selectorListValid(draft, draft.database.defaultsRead)) {
    add(2, 'Database default read access needs at least one valid selection.', 'databaseDefaults');
  }

  // World: managed files.
  const fileNames = new Set();
  for (const file of draft.files) {
    const upload = uploads.get('file:' + file.id);
    if (!upload) add(2, `File "${file.name}" has no uploaded content.`, file.id);
    if (fileNames.has(file.name)) add(2, `File "${file.name}" is added twice; rename one copy.`, file.id);
    fileNames.add(file.name);
    if (file.visibility === 'private' && !file.ownerId) {
      add(2, `Private file "${file.name}" needs an owner.`, file.id);
    }
    if (!selectorListValid(draft, file.readBy)) {
      add(2, `File "${file.name}" needs at least one reader.`, file.id);
    }
    if (file.accessMode !== 'readonly' && !selectorListValid(draft, file.writeBy)) {
      add(2, `File "${file.name}" needs at least one writer.`, file.id);
    }
  }
  const collectionIds = new Set();
  for (const collection of draft.fileCollections) {
    if (!COLLECTION_PATTERN.test(collection.id)) {
      add(2, `Collection ID "${collection.id || 'Untitled'}" must start with a letter and use 1-32 letters, digits, underscore or hyphen.`, collection.id);
    }
    if (collectionIds.has(collection.id)) add(2, `Collection ID "${collection.id}" is duplicated.`, collection.id);
    collectionIds.add(collection.id);
    if (!/^([A-Za-z0-9_.-]+\/)+$/.test(collection.prefix || '') || collection.prefix.startsWith('/') || collection.prefix.includes('..')) {
      add(2, `Collection "${collection.id}" prefix must be a relative directory ending with "/".`, collection.id);
    }
    if (!selectorListValid(draft, collection.read)) {
      add(2, `Collection "${collection.id}" needs at least one reader.`, collection.id);
    }
    const extensions = String(collection.extensions || '').split(',').map(item => item.trim()).filter(Boolean);
    if (extensions.some(item => !/^\.[a-z0-9][a-z0-9._-]{0,31}$/.test(item))) {
      add(2, `Collection "${collection.id}" extensions must be lowercase suffixes such as .md, .csv.`, collection.id);
    }
  }

  // World: workspaces.
  const workspaceIds = new Set();
  for (const workspace of draft.workspaces) {
    if (!WORKSPACE_PATTERN.test(workspace.id)) {
      add(2, `Workspace "${workspace.id || 'Untitled'}" must start with a letter and use 1-63 letters, digits, underscore or hyphen.`, workspace.id);
    }
    if (workspaceIds.has(workspace.id)) add(2, `Workspace "${workspace.id}" is duplicated.`, workspace.id);
    workspaceIds.add(workspace.id);
    if (!WORKSPACE_MODES.includes(workspace.mode)) add(2, `Workspace "${workspace.id}" has an invalid mode.`, workspace.id);
    if (!selectorListValid(draft, workspace.access)) add(2, `Workspace "${workspace.id}" needs at least one allowed agent.`, workspace.id);
    if (workspace.mode === 'git' && !/^[A-Za-z0-9][A-Za-z0-9._/-]{0,63}$/.test(workspace.branch || 'main')) {
      add(2, `Workspace "${workspace.id}" needs a valid git branch name.`, workspace.id);
    }
    for (const seed of workspace.seeds || []) {
      if (!safeRelativePath(seed.path)) add(2, `Workspace "${workspace.id}" seed path is unsafe: ${seed.path}`, workspace.id);
    }
  }

  // World: mounts.
  const mountNames = new Set();
  for (const mount of draft.mounts) {
    if (!MOUNT_PATTERN.test(mount.name) || mount.name === 'help') {
      add(2, `Mount "${mount.name || 'Untitled'}" must start with a lowercase letter and use 1-32 lowercase letters, digits, underscore or hyphen.`, mount.id);
    }
    if (mountNames.has(mount.name)) add(2, `Mount name "${mount.name}" is duplicated.`, mount.id);
    mountNames.add(mount.name);
    if (!selectorListValid(draft, mount.access)) add(2, `Mount "${mount.name}" needs at least one allowed agent.`, mount.id);
    if (mount.type === 'mcp') {
      if (!['stdio', 'http'].includes(mount.transport)) add(2, `Mount "${mount.name}" has an invalid transport.`, mount.id);
      if (mount.transport === 'stdio' && !String(mount.command || '').trim()) {
        add(2, `Mount "${mount.name}" needs a command for stdio transport.`, mount.id);
      }
      if (mount.transport === 'http' && !/^https?:\/\//.test(String(mount.url || '').trim())) {
        add(2, `Mount "${mount.name}" needs an http(s) URL.`, mount.id);
      }
    }
  }

  // Tasks and timed events.
  if (draft.tasks.length + (draft.codeTasks || []).length > 256) add(3, 'Use at most 256 initial tasks.', 'tasks');
  const checkTask = (task, label, target) => {
    required(task.title, 3, `${label} title`, target);
    required(task.instruction, 3, `${label} instruction`, target);
    if (new TextEncoder().encode(task.title || '').length > 256) add(3, `${label} title must be 256 bytes or less.`, target);
    if (new TextEncoder().encode(task.instruction || '').length > 65536) add(3, `${label} instruction must be 64 KiB or less.`, target);
    if (draft.agents.length > 1) {
      if (task.assignment === 'direct' && !draft.agents.some(agent => agent.id === task.assigneeId)) {
        add(3, `${label} needs a direct assignee.`, target);
      }
      if (task.assignment !== 'direct' && task.allAgents === false && !(task.agentIds || []).length) {
        add(3, `${label} needs at least one eligible agent or All agents.`, target);
      }
      if ((task.agentIds || []).some(id => !draft.agents.some(agent => agent.id === id))) {
        add(3, `${label} contains a missing eligible agent.`, target);
      }
    }
    if (task.collectFile && !DELIVERY_PATTERN.test(task.deliveryName || '')) {
      add(3, `${label} delivery filename must start with a letter or digit and use letters, digits, dot, underscore or hyphen.`, target);
    }
  };
  draft.tasks.forEach((task, index) => checkTask(task, `Task ${index + 1}:`, task.id));
  for (const [index, event] of draft.events.entries()) {
    const label = `Event ${index + 1}:`;
    const seconds = Number(event.seconds);
    if (!Number.isFinite(seconds) || seconds < 0) add(3, `${label} trigger time must be a non-negative number of seconds.`, event.id);
    if (!EVENT_TYPES.includes(event.type)) add(3, `${label} action is invalid.`, event.id);
    if (isAgentEvent(event.type) && !draft.agents.some(agent => agent.id === event.agentId)) {
      add(3, `${label} choose a target agent.`, event.id);
    }
    if (event.type === 'task_create') checkTask(event, label, event.id);
    if (event.type === 'task_update') {
      if (!eventTasks(draft).some(task => task.id === event.taskId)) add(3, `${label} choose a task to update.`, event.id);
      required(event.body, 3, `${label} update body`, event.id);
      if (new TextEncoder().encode(event.body || '').length > 32000) add(3, `${label} update body must be 32,000 bytes or less.`, event.id);
    }
  }
  if (!draft.tasks.length && !(draft.codeTasks || []).length && !draft.events.some(event => event.type === 'task_create')) {
    add(3, draft.preset ? 'Select at least one task.' : 'Add at least one task or a Create Task event.', 'tasks');
  }
  return errors;
}

function selectorListValid(draft, selection) {
  const values = selectors(selection);
  if (!values.length) return false;
  return values.every(value => value === '*' || draft.agents.some(agent => agent.name === value) || draft.groups.some(group => group.name === value));
}

function safeRelativePath(path) {
  if (typeof path !== 'string' || !path || path.startsWith('/') || path.includes('\\') || path.includes('\0')) return false;
  return path.split('/').every(part => part && part !== '.' && part !== '..' && !part.startsWith('.'));
}

// ---------------------------------------------------------------------------
// Serialization
// ---------------------------------------------------------------------------

export function serialize(draft, uploads = new Map()) {
  const manifest = draft.preset
    ? serializePreset(draft, uploads)
    : draft.baseManifest ? serializeBundle(draft, uploads) : serializeCustom(draft, uploads);
  if (!draft.customCode) return manifest;
  // Custom Code residual overrides carry only non-UI rules now: hydration moved
  // every UI-expressible field into the draft, so this merge never duplicates
  // an editable value.
  manifest.config = applyResidualOverrides(manifest.config, residualForCustomCode(draft));
  return manifest;
}

function residualForCustomCode(draft) {
  return draft.customCode?.residualOverrides
    || draft.customCode?.overrides
    || {};
}

// Agent and channel blocks are shared by every serializer.  Keeping them in
// one place means a loaded Scenario or Case round-trips exactly like a draft
// typed in the browser.
function agentConfig(draft) {
  return draft.agents.map(agent => ({
    name: agent.name,
    role: agent.role || '',
    groups: agentGroupNames(draft, agent),
    ...(Number(agent.poolCount ?? 1) > 1 ? {count: Number(agent.poolCount)} : {}),
    ...(agent.enabled === false ? {enabled: false} : {}),
  }));
}

function channelConfig(draft) {
  return draft.channels.map(channel => ({
    name: channel.name,
    wake_mode: channel.wakeMode || 'all',
    members: selectors(channel.access),
  }));
}

// A loaded Scenario or Case is serialized by overlaying the editable UI state
// on the manifest that came from the catalog.  This keeps scenario-declared
// keys the five-step UI does not expose (a trusted world handler, task machine
// states and transitions, task templates, per-table row policy and column
// rules, collection formats, workspace descriptions) intact while still
// honouring every edit made in the browser.
function serializeBundle(draft, uploads) {
  const manifest = structuredClone(draft.baseManifest);
  manifest.title = draft.title.trim() || manifest.title;
  manifest.description = draft.briefing.trim() || manifest.description;
  const config = isObject(manifest.config) ? manifest.config : (manifest.config = {});
  const base = isObject(draft.baseManifest.config) ? draft.baseManifest.config : {};

  config.briefing = draft.briefing;
  config.agents = agentConfig(draft);
  config.channels = channelConfig(draft);
  if (Boolean(draft.defaultChannel) !== (base.default_channel ?? true)) {
    config.default_channel = Boolean(draft.defaultChannel);
  }
  if (draft.adhocChannels !== (base.adhoc_channels ?? 'off')) {
    config.adhoc_channels = draft.adhocChannels;
  }
  const machine = isObject(config.task_machine) ? config.task_machine : {};
  machine.max_claims_per_turn = Number(draft.maxClaims) || 1;
  config.task_machine = machine;

  config.tasks = [
    ...(draft.codeTasks || []).map(entry => structuredClone(entry.raw ?? entry)),
    ...draft.tasks.map(task => serializeTask(draft, task)),
  ];
  const events = [
    ...(draft.codeEvents || []).map(event => structuredClone(event)),
    ...draft.events.map(event => serializeEvent(draft, event)),
  ];
  if (events.length) config.events = events;
  else delete config.events;

  const world = overlayWorldConfig(config, draft, uploads);
  if (Object.keys(world).length) config.world = world;
  else delete config.world;
  return manifest;
}

// Overlay the editable world controls (database, files, workspaces, mounts and
// description) on whatever base world the loaded Scenario/Case declares.  Non-UI
// keys from the base spec are preserved, and UI values that did not change are
// emitted exactly as they were, so an untouched hydrated Scenario round-trips.
function overlayWorldConfig(config, draft, uploads) {
  const baseWorld = isObject(config.world) ? structuredClone(config.world) : {};
  const world = structuredClone(baseWorld);
  const description = [draft.worldDescription, draft.schemaNotes].filter(value => String(value || '').trim()).join('\n\n');
  if (description) world.description = description;

  if (draft.database.present) {
    const spec = isObject(world.database) ? structuredClone(world.database) : {};
    const path = uploadedDatabasePath(draft);
    if (path) {
      delete spec.db;
      delete spec.seed_sql;
      if (/\.sql$/i.test(path)) spec.seed_sql = path;
      else spec.db = path;
    }
    const baseDefaults = isObject(spec.defaults) ? spec.defaults : {};
    const defaultsRead = selectors(draft.database.defaultsRead);
    spec.defaults = {...baseDefaults, read_by: defaultsRead};
    if (draft.database.concurrency === 'optimistic') {
      spec.defaults.concurrency = {mode: 'optimistic', version_column: draft.database.versionColumn || 'version'};
    } else {
      delete spec.defaults.concurrency;
    }
    const baseTables = isObject(spec.tables) ? spec.tables : {};
    const tables = {};
    for (const table of draft.database.tables) {
      if (!table.name) continue;
      const original = isObject(baseTables[table.name]) ? baseTables[table.name] : {};
      const next = structuredClone(original);
      const read = selectors(table.read);
      const write = selectors(table.write);
      const inheritedRead = !Object.hasOwn(original, 'read_by') && sameStrings(read, defaultsRead);
      if (inheritedRead) delete next.read_by;
      else next.read_by = read;
      if (!Object.hasOwn(original, 'write_by') && !write.length) delete next.write_by;
      else next.write_by = write;
      if (table.concurrency === 'optimistic') {
        next.concurrency = {mode: 'optimistic', version_column: table.versionColumn || 'version'};
      } else if (Object.hasOwn(original, 'concurrency')) {
        next.concurrency = {mode: 'none'};
      } else {
        delete next.concurrency;
      }
      tables[table.name] = next;
    }
    if (Object.keys(tables).length) spec.tables = tables;
    else delete spec.tables;
    world.database = spec;
  } else {
    delete world.database;
  }

  if (isObject(world.files) || draft.files.length || draft.fileCollections.length) {
    const plan = filePlan(draft, uploads);
    const baseFiles = isObject(world.files) ? world.files : {};
    const baseItems = isObject(baseFiles.items) ? baseFiles.items : {};
    const baseCollections = isObject(baseFiles.collections) ? baseFiles.collections : {};
    const collections = {};
    for (const collection of draft.fileCollections) {
      if (!collection.id) continue;
      const original = isObject(baseCollections[collection.id]) ? baseCollections[collection.id] : {};
      const spec = structuredClone(original);
      spec.prefix = collection.prefix;
      spec.read_by = selectors(collection.read);
      spec.create_by = selectors(collection.create);
      const write = selectors(collection.write);
      if (write.length || Object.hasOwn(original, 'write_by')) spec.write_by = write;
      else delete spec.write_by;
      if (collection.concurrency === 'optimistic') spec.concurrency = {mode: 'optimistic'};
      else if (Object.hasOwn(original, 'concurrency')) spec.concurrency = {mode: 'none'};
      else delete spec.concurrency;
      const extensions = String(collection.extensions || '').split(',').map(item => item.trim()).filter(Boolean);
      if (extensions.length) spec.allowed_extensions = extensions;
      else delete spec.allowed_extensions;
      if (collection.autoStampActor) spec.auto_stamp_actor = true;
      else if (Object.hasOwn(original, 'auto_stamp_actor')) spec.auto_stamp_actor = false;
      else delete spec.auto_stamp_actor;
      collections[collection.id] = spec;
    }
    const items = {};
    for (const [itemId, plannedSpec] of Object.entries(asObject(asObject(asObject(plan.world).files).items))) {
      const source = plan.itemSources instanceof Map ? plan.itemSources.get(itemId) : null;
      const original = source && source.itemId && isObject(baseItems[source.itemId]) ? baseItems[source.itemId] : {};
      const next = nonUiFileKeys(original);
      Object.assign(next, structuredClone(plannedSpec));
      if (Object.hasOwn(next, 'concurrency') && next.concurrency.mode === 'none' && !Object.hasOwn(original, 'concurrency')) {
        delete next.concurrency;
      }
      items[itemId] = next;
    }
    const mergedFiles = {...baseFiles};
    if (Object.keys(collections).length) mergedFiles.collections = collections;
    else if (Object.keys(baseCollections).length) delete mergedFiles.collections;
    if (Object.keys(items).length) mergedFiles.items = items;
    else if (Object.keys(baseItems).length) delete mergedFiles.items;
    if (Object.keys(mergedFiles).length) world.files = mergedFiles;
    else delete world.files;
  } else {
    delete world.files;
  }

  const plannedWorkspaces = workspacePlan(draft, uploads);
  if (plannedWorkspaces.world.workspaces) {
    const baseWorkspaces = isObject(world.workspaces) ? world.workspaces : {};
    const workspaces = {};
    for (const [id, spec] of Object.entries(plannedWorkspaces.world.workspaces)) {
      workspaces[id] = {...structuredClone(isObject(baseWorkspaces[id]) ? baseWorkspaces[id] : {}), ...structuredClone(spec)};
    }
    world.workspaces = workspaces;
  } else {
    delete world.workspaces;
  }

  const mounts = mountConfig(draft);
  if (mounts) {
    const baseMounts = isObject(world.mounts) ? world.mounts : {};
    for (const [name, spec] of Object.entries(mounts)) {
      mounts[name] = {...structuredClone(isObject(baseMounts[name]) ? baseMounts[name] : {}), ...structuredClone(spec)};
    }
    world.mounts = mounts;
  } else {
    delete world.mounts;
  }
  return world;
}

const FILE_ITEM_UI_KEYS = new Set([
  'src', 'title', 'format', 'initial_content', 'read_by', 'write_by', 'append_by',
  'create_by', 'auto_stamp_actor', 'concurrency',
]);

function nonUiFileKeys(spec) {
  const result = {};
  for (const [key, value] of Object.entries(asObject(spec))) {
    if (!FILE_ITEM_UI_KEYS.has(key)) result[key] = structuredClone(value);
  }
  return result;
}

function sameStrings(left, right) {
  if (!Array.isArray(left) || !Array.isArray(right)) return false;
  if (left.length !== right.length) return false;
  const sortedLeft = [...left].sort();
  const sortedRight = [...right].sort();
  return sortedLeft.every((value, index) => value === sortedRight[index]);
}

// Package-relative path of the database that the loaded bundle or preset
// declares.  A replacement is packed back to the same location.
function uploadedDatabasePath(draft) {
  if (draft.database.sourcePath) return draft.database.sourcePath;
  const database = draft.preset?.config?.world?.database || draft.baseManifest?.config?.world?.database;
  return (database && (database.db || database.seed_sql)) || null;
}

function serializeCustom(draft, uploads) {
  const manifest = {
    schema_version: '3.0',
    id: scenarioId(draft.title),
    version: '1.0.0',
    title: draft.title.trim() || 'Custom Scenario',
    description: draft.briefing.trim() || 'Custom scenario.',
    license: 'LicenseRef-User-Provided',
    config: {},
  };
  const config = manifest.config;
  config.briefing = draft.briefing;
  config.agents = draft.agents.map(agent => ({
    name: agent.name,
    role: agent.role || '',
    groups: agentGroupNames(draft, agent),
    ...(Number(agent.poolCount ?? 1) > 1 ? {count: Number(agent.poolCount)} : {}),
    ...(agent.enabled === false ? {enabled: false} : {}),
  }));
  config.channels = draft.channels.map(channel => ({
    name: channel.name,
    wake_mode: channel.wakeMode || 'all',
    members: selectors(channel.access),
  }));
  config.default_channel = Boolean(draft.defaultChannel);
  config.adhoc_channels = draft.adhocChannels;
  config.task_machine = {max_claims_per_turn: Number(draft.maxClaims) || 1};
  config.tasks = draft.tasks.map(task => serializeTask(draft, task));
  config.events = serializeEvents(draft);
  const world = worldPlan(draft, uploads).world;
  if (world) config.world = world;
  applyDeliveries(draft, config);
  return manifest;
}

function serializePreset(draft, uploads) {
  const result = structuredClone(draft.preset);
  result.title = draft.title;
  result.description = draft.briefing;
  const config = result.config;
  const installed = draft.preset.config;
  config.briefing = draft.briefing;
  config.agents = draft.agents.map(agent => ({
    name: agent.name,
    role: agent.role || '',
    groups: agentGroupNames(draft, agent),
    ...(Number(agent.poolCount ?? 1) > 1 ? {count: Number(agent.poolCount)} : {}),
    ...(agent.enabled === false ? {enabled: false} : {}),
  }));
  config.channels = draft.channels.map(channel => ({
    name: channel.name,
    wake_mode: channel.wakeMode || 'all',
    members: selectors(channel.access),
  }));
  if (Boolean(draft.defaultChannel) !== (installed.default_channel ?? true)) {
    config.default_channel = Boolean(draft.defaultChannel);
  }
  if (draft.adhocChannels !== (installed.adhoc_channels ?? 'off')) {
    config.adhoc_channels = draft.adhocChannels;
  }
  config.task_machine = {...(config.task_machine || {}), max_claims_per_turn: Number(draft.maxClaims) || 1};

  const scheduled = new Set();
  config.events = (installed.events || []).flatMap(event => {
    const actions = (event.actions || []).flatMap((action, index) => {
      if (action.type !== 'task_create') return [structuredClone(action)];
      const id = `${event.id}-${index}`;
      scheduled.add(id);
      const selected = draft.tasks.find(task => task.id === id);
      return selected ? [{type: 'task_create', ...serializeTask(draft, selected)}] : [];
    });
    // Each Open Library task arrives with its own report or data import.
    // Skip that delivery too when none of the event's tasks are selected.
    if (event.actions?.some(a => a.type === 'task_create')) {
      if (!actions.some(a => a.type === 'task_create')) return [];
      // The controller otherwise exits after 30 idle seconds, before a
      // selection containing only timed tasks can even start.
      return [{...structuredClone(event), actions, blocking: true}];
    }
    return actions.length ? [{...structuredClone(event), actions}] : [];
  });
  config.tasks = draft.tasks.filter(task => !scheduled.has(task.id)).map(task => serializeTask(draft, task));
  for (const event of draft.events) {
    config.events.push(serializeEvent(draft, event));
  }
  const world = overlayWorldConfig(config, draft, uploads);
  if (Object.keys(world).length) config.world = world;
  else delete config.world;
  applyDeliveries(draft, config);
  return result;
}

function serializeTask(draft, task) {
  const direct = draft.agents.length === 1
    ? draft.agents[0].name
    : task.assignment === 'direct' ? agentName(draft, task.assigneeId) : '';
  let eligible = ['*'];
  if (!direct) {
    const original = (draft.libraryTasks || []).find(candidate => candidate.id === task.id)
      || (draft.sourceTasks || []).find(candidate => candidate.id === task.id);
    if (task.allAgents !== false) {
      eligible = ['*'];
    } else if (original && JSON.stringify(original.agents) === JSON.stringify(task.agentIds || [])) {
      eligible = original.eligible || ['*'];
    } else {
      eligible = (task.agentIds || []).map(id => agentName(draft, id)).filter(Boolean);
    }
    if (!eligible.length) eligible = ['*'];
  }
  const parts = [task.instruction];
  if (task.acceptance?.trim()) parts.push(`Acceptance criteria: ${task.acceptance.trim()}`);
  if (task.collectFile) {
    parts.push(`Delivery file: use world file.upload to upload ${task.deliveryName} to deliveries/${task.deliveryName}.`);
  }
  return {
    ref: String(task.ref ?? task.id),
    title: task.title,
    instruction: parts.join('\n\n'),
    ...(direct ? {assignee: direct} : {eligible}),
  };
}

function serializeEvents(draft) {
  return draft.events.map(event => serializeEvent(draft, event));
}

function serializeEvent(draft, event) {
  let action;
  if (event.type === 'task_update') {
    const target = eventTasks(draft).find(task => task.id === event.taskId);
    if (!target) throw new Error('Choose a task to update.');
    action = {type: 'task_update', task: String(target.ref ?? target.id), body: event.body.trim()};
  } else if (isAgentEvent(event.type)) {
    const name = agentName(draft, event.agentId);
    if (!name) throw new Error('Choose a target agent.');
    action = {type: event.type, agent: name};
  } else {
    action = {type: 'task_create', ...serializeTask(draft, event)};
  }
  return {id: event.id, trigger: {type: 'at', seconds: Number(event.seconds)}, actions: [action]};
}

function applyDeliveries(draft, config) {
  if (![...draft.tasks, ...draft.events.filter(event => event.type === 'task_create')].some(task => task.collectFile)) return;
  config.world ??= {};
  config.world.files ??= {};
  config.world.files.collections ??= {};
  config.world.files.collections.deliveries = {
    prefix: 'deliveries/',
    read_by: ['*'],
    create_by: ['*'],
    write_by: ['*'],
    concurrency: {mode: 'none'},
  };
}

function scenarioId(title) {
  const slug = String(title || '')
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, '_')
    .replace(/^[^a-z]+/, '')
    .slice(0, 40);
  return slug || 'custom_scenario';
}

// ---------------------------------------------------------------------------
// World plan: config plus the exact package assets it references.
// ---------------------------------------------------------------------------

export function worldPlan(draft, uploads = new Map()) {
  const world = {};
  const assets = [];
  const database = uploads.get('database');
  if (database) {
    const sql = /\.sql$/i.test(database.name);
    world.database = {
      [sql ? 'seed_sql' : 'db']: sql ? 'world/seed.sql' : 'world/data.sqlite',
      defaults: {read_by: selectors(draft.database.defaultsRead)},
    };
    if (draft.database.concurrency === 'optimistic') {
      world.database.defaults.concurrency = {
        mode: 'optimistic',
        version_column: draft.database.versionColumn || 'version',
      };
    }
    const tables = {};
    for (const table of draft.database.tables) {
      if (!table.name) continue;
      tables[table.name] = {
        read_by: selectors(table.read),
        write_by: selectors(table.write),
        concurrency: table.concurrency === 'optimistic'
          ? {mode: 'optimistic', version_column: table.versionColumn || 'version'}
          : {mode: 'none'},
      };
    }
    if (Object.keys(tables).length) world.database.tables = tables;
    assets.push([sql ? 'world/seed.sql' : 'world/data.sqlite', database]);
  }

  const files = filePlan(draft, uploads);
  if (files.world) Object.assign(world, files.world);
  assets.push(...files.assets);

  const workspaces = workspacePlan(draft, uploads);
  if (workspaces.world) Object.assign(world, workspaces.world);
  assets.push(...workspaces.assets);

  const mounts = mountConfig(draft);
  if (mounts) world.mounts = mounts;

  const description = [draft.worldDescription, draft.schemaNotes].filter(value => String(value || '').trim()).join('\n\n');
  if (description) world.description = description;
  if (!Object.keys(world).length) return {world: null, assets};
  return {world, assets};
}

function filePlan(draft, uploads) {
  const items = {};
  const collections = {};
  const assets = [];
  const itemSources = new Map();
  const used = new Set();
  for (const file of draft.files) {
    const upload = uploads.get('file:' + file.id);
    if (!upload) continue;
    const name = cleanFileName(upload.name);
    const readBy = selectors(file.readBy);
    // A managed file loaded from a Scenario or Case keeps its original package
    // path, so saving the draft never orphans or renames an untouched asset.
    const sourcePath = /^world\/(?!.*\.\.)[A-Za-z0-9_.\/-]+$/.test(String(file.sourcePath || '')) ? file.sourcePath : null;
    const simpleReadonly = file.accessMode === 'readonly' && !file.autoStampActor && file.concurrency !== 'optimistic';
    // Auto-discovered convention assets keep their world/public/<name> or
    // world/private/<Owner>/<name> path and need no explicit items entry.
    if (!file.explicitItem && simpleReadonly && file.visibility === 'public' && readBy.includes('*')) {
      const path = sourcePath && sourcePath.startsWith('world/public/') ? sourcePath : `world/public/${name}`;
      assets.push([path, upload]);
      continue;
    }
    if (!file.explicitItem && simpleReadonly && file.visibility === 'private' && readBy.length === 1) {
      const owner = readBy[0].replace(/^(agent|group):/, '');
      const path = sourcePath && sourcePath.startsWith(`world/private/${owner}/`) ? sourcePath : `world/private/${owner}/${name}`;
      assets.push([path, upload]);
      continue;
    }
    const explicit = Boolean(sourcePath)
      || file.explicitItem === true
      || file.accessMode !== 'readonly'
      || file.autoStampActor
      || file.concurrency === 'optimistic'
      || (file.visibility === 'private' && (file.readBy.all || readBy.length !== 1));
    if (!explicit && file.visibility === 'public') {
      assets.push([sourcePath || `world/public/${name}`, upload]);
      continue;
    }
    if (!explicit && file.visibility === 'private' && readBy.length === 1) {
      const owner = readBy[0].replace(/^(agent|group):/, '');
      assets.push([sourcePath || `world/private/${owner}/${name}`, upload]);
      continue;
    }
    // A managed file loaded from a Scenario or Case keeps its original
    // world.files.items key, because a trusted handler may reference it.
    const fileId = uniqueId(file.itemId || `files/${name}`, used);
    const spec = {
      title: String(file.name || name),
      format: file.format || formatForName(name),
    };
    if (sourcePath) spec.src = sourcePath;
    else if (file.initialContent !== undefined) spec.initial_content = file.initialContent;
    else spec.src = `world/${fileId}`;
    spec.read_by = readBy;
    if (file.concurrency !== undefined) {
      spec.concurrency = {mode: file.concurrency === 'optimistic' ? 'optimistic' : 'none'};
    }
    if (file.accessMode === 'writable') {
      spec.write_by = selectors(file.writeBy);
    } else if (file.accessMode === 'append') {
      spec.append_by = selectors(file.writeBy);
      // Loaded items may grant both append and write; keep the write grant so
      // an untouched Scenario round-trips exactly.
      if (Object.hasOwn(file, 'writableBy') && selectors(file.writableBy).length) {
        spec.write_by = selectors(file.writableBy);
      }
    }
    if (file.autoStampActor) spec.auto_stamp_actor = true;
    items[fileId] = spec;
    itemSources.set(fileId, file);
    if (file.initialContent === undefined) assets.push([sourcePath || `world/${fileId}`, upload]);
  }
  for (const collection of draft.fileCollections) {
    if (!collection.id) continue;
    const spec = {
      prefix: collection.prefix,
      read_by: selectors(collection.read),
      create_by: selectors(collection.create),
      write_by: selectors(collection.write),
      concurrency: {mode: collection.concurrency === 'optimistic' ? 'optimistic' : 'none'},
    };
    const extensions = String(collection.extensions || '').split(',').map(item => item.trim()).filter(Boolean);
    if (extensions.length) spec.allowed_extensions = extensions;
    if (collection.autoStampActor) spec.auto_stamp_actor = true;
    collections[collection.id] = spec;
  }
  if (!Object.keys(items).length && !Object.keys(collections).length) return {world: {}, assets, itemSources};
  return {
    world: {files: {...(Object.keys(collections).length ? {collections} : {}), ...(Object.keys(items).length ? {items} : {})}},
    assets,
    itemSources,
  };
}

function workspacePlan(draft, uploads) {
  if (!draft.workspaces.length) return {world: {}, assets: []};
  const workspaces = {};
  const assets = [];
  for (const workspace of draft.workspaces) {
    const spec = {
      mode: workspace.mode,
      access_by: selectors(workspace.access),
    };
    if (workspace.mode === 'git') spec.branch = workspace.branch || 'main';
    if (String(workspace.description || '').trim()) spec.description = String(workspace.description).trim();
    const seeds = (workspace.seeds || []).filter(seed => uploads.has(`workspace:${workspace.id}:${seed.path}`));
    if (seeds.length) spec.src = `world/workspaces/${workspace.id}`;
    for (const seed of seeds) {
      assets.push([`world/workspaces/${workspace.id}/${seed.path}`, uploads.get(`workspace:${workspace.id}:${seed.path}`)]);
    }
    workspaces[workspace.id] = spec;
  }
  return {world: {workspaces}, assets};
}

function mountConfig(draft) {
  if (!draft.mounts.length) return null;
  const mounts = {};
  for (const mount of draft.mounts) {
    if (mount.type === 'web') {
      mounts[mount.name] = {
        preset: 'web_readonly',
        allowed_by: selectors(mount.access),
        allowed_domains: splitList(mount.allowedDomains),
        blocked_domains: splitList(mount.blockedDomains),
      };
      continue;
    }
    const spec = {
      type: 'mcp',
      transport: mount.transport,
      allowed_by: selectors(mount.access),
      allow_tools: splitList(mount.allowTools),
    };
    if (mount.transport === 'stdio') spec.command = String(mount.command || '').trim().split(/\s+/).filter(Boolean);
    else spec.url = String(mount.url || '').trim();
    mounts[mount.name] = spec;
  }
  return mounts;
}

function splitList(value) {
  return String(value || '').split(',').map(item => item.trim()).filter(Boolean);
}

function cleanFileName(name) {
  return String(name || 'file').replace(/[^A-Za-z0-9_.-]+/g, '_').replace(/^[^A-Za-z0-9]+/, '') || 'file';
}

function uniqueId(base, used) {
  let candidate = base;
  let index = 2;
  while (used.has(candidate)) candidate = `${base}-${index++}`;
  used.add(candidate);
  return candidate;
}

function formatForName(name) {
  if (/\.json$/i.test(name)) return 'json';
  if (/\.ya?ml$/i.test(name)) return 'yaml';
  if (/\.md$/i.test(name)) return 'markdown';
  if (/\.(txt|csv|tsv|log)$/i.test(name)) return 'text';
  return 'binary';
}

// ---------------------------------------------------------------------------
// Residual pruning on UI delete
//
// A residual non-UI rule attached to a table, file, collection, workspace or
// mount would resurrect the entity when applyResidualOverrides() merges the
// residual into the UI-built config.  Deleting the entity in the UI must
// therefore also prune the matching residual key (and the loaded base copy),
// so a deleted UI entity can never come back as a zombie.
// ---------------------------------------------------------------------------

const RESIDUAL_ENTITY_PATHS = Object.freeze({
  tables: name => ['database', 'tables', name],
  files: itemId => ['files', 'items', itemId],
  fileCollections: id => ['files', 'collections', id],
  workspaces: id => ['workspaces', id],
  mounts: name => ['mounts', name],
});

function deleteDeepPath(target, path) {
  if (!isObject(target) || !path.length) return false;
  const [head, ...rest] = path;
  if (!Object.hasOwn(target, head)) return false;
  if (!rest.length) {
    delete target[head];
    return true;
  }
  const removed = deleteDeepPath(target[head], rest);
  if (removed && isObject(target[head]) && Object.keys(target[head]).length === 0) delete target[head];
  return removed;
}

export function pruneCustomCodeResidual(draft, kind, identifier) {
  if (!draft || typeof draft !== 'object' || !identifier) return draft;
  const buildPath = RESIDUAL_ENTITY_PATHS[kind];
  if (!buildPath) return draft;
  const relative = buildPath(String(identifier));
  for (const residual of [draft.customCode?.residualOverrides, draft.customCode?.overrides]) {
    if (isObject(residual?.world)) deleteDeepPath(residual, ['world', ...relative]);
  }
  for (const config of [draft.baseManifest?.config, draft.preset?.config]) {
    const world = isObject(config?.world) ? config.world : null;
    if (world) deleteDeepPath(world, relative);
  }
  return draft;
}

// ---------------------------------------------------------------------------
// Custom Code + final manifest + package
// ---------------------------------------------------------------------------

export function buildManifest(draft, uploads = new Map()) {
  const manifest = structuredClone(serialize(draft, uploads));
  if (!draft.customCode) return manifest;
  // serialize() already merged the residual; applying it again is idempotent
  // because world/task sections deep-merge and tasks/events append uniquely.
  manifest.config = applyResidualOverrides(manifest.config, residualForCustomCode(draft));
  const world = isObject(manifest.config.world) ? manifest.config.world : {};
  if (draft.customCode.has_handler) {
    world.handler = 'world/handler.py';
    manifest.config.world = world;
  } else if (world.handler === 'world/handler.py') {
    // The uploaded single Python file replaces the preset handler; an L1-only
    // file declares no L2 class, so the package must not claim one.
    delete world.handler;
    if (Object.keys(world).length) manifest.config.world = world;
    else delete manifest.config.world;
  }
  return manifest;
}

// Package trees owned by the editable World controls.  As soon as any World
// control changes a loaded Scenario or Case, worldPlan is authoritative for
// these trees: a removed public/private file or workspace seed must not survive
// from the bundled originals.
const MANAGED_WORLD_TREES = ['world/public/', 'world/private/', 'world/workspaces/'];

// Exact package paths of the managed files the loaded Scenario or Case
// declares through world.files.items[].src (for example world/docs/notes.md).
// Those assets follow the same rule: the draft owns them once World is edited.
function packagedManagedFilePaths(draft) {
  const config = draft.preset?.config || draft.baseManifest?.config || {};
  const paths = new Set();
  for (const spec of Object.values(asObject(asObject(asObject(config.world).files).items))) {
    if (isObject(spec) && typeof spec.src === 'string' && spec.src) paths.add(spec.src);
  }
  return paths;
}

function isManagedWorldAsset(path, declaredPaths) {
  return MANAGED_WORLD_TREES.some(prefix => path.startsWith(prefix)) || declaredPaths.has(path);
}

export async function buildPackageBytes(draft, uploads = new Map(), presetAssets = new Map()) {
  const manifest = buildManifest(draft, uploads);
  const encoder = new TextEncoder();
  const entries = [['scenario.json', encoder.encode(JSON.stringify(manifest, null, 2) + '\n')]];
  const written = new Set(entries.map(([path]) => path));
  const push = (path, bytes, replace = false) => {
    if (written.has(path)) {
      if (replace) {
        const existing = entries.find(([name]) => name === path);
        if (existing) existing[1] = bytes;
      }
      return;
    }
    written.add(path);
    entries.push([path, bytes]);
  };

  const plan = worldPlan(draft, uploads);
  const database = uploads.get('database');
  const databasePath = uploadedDatabasePath(draft);
  // Editing any World control (files, collections, workspaces, table rules or
  // the database) makes the editable world plan authoritative for the managed
  // file assets, while untouched package assets stay byte-identical.
  const worldCustomized = draft.worldCustomized === true;
  const declaredManagedPaths = worldCustomized ? packagedManagedFilePaths(draft) : new Set();

  // Every untouched asset from a loaded Scenario or Case bundle (world/ seeds,
  // the SQLite database, events/ payloads, world/handler.py) is preserved when
  // saving or running.  Files deliberately replaced by an upload, by an
  // uploaded Custom Code handler, or by an edited World control are skipped
  // here and written below.
  if (presetAssets) {
    for (const [path, bytes] of presetAssets) {
      if (path === 'scenario.json') continue;
      // Hidden package entries (.git and friends) are rejected by the server.
      if (path.split('/').some(part => part.startsWith('.'))) continue;
      if (draft.customCode && path === 'world/handler.py') continue;
      if (databasePath && database && path === databasePath) continue;
      // Deleted, relocated and re-uploaded managed files come from worldPlan.
      if (worldCustomized && isManagedWorldAsset(path, declaredManagedPaths)) continue;
      push(path, bytes);
    }
  }
  if (database) {
    const path = databasePath || (/\.sql$/i.test(database.name) ? 'world/seed.sql' : 'world/data.sqlite');
    push(path, new Uint8Array(await database.arrayBuffer()));
  }
  // L1-only Custom Code is already merged into scenario.json above.  Only pack
  // the Python file when it declares an L2 handler that scenario.json actually
  // references; otherwise the ZIP would carry an unreferenced file.
  if (draft.customCode?.has_handler === true) {
    // scenario.json is the single source of truth for every UI-expressible
    // field; world/handler.py ships the pure L2 source with no OVERRIDES dict.
    // Otherwise the backend _prepare_custom_package step would re-apply stale
    // overrides and silently revert UI edits made after the upload.
    push('world/handler.py', encoder.encode(stripOverridesFromPython(draft.customCode.source)), true);
  }

  // World plan assets cover files added, re-targeted or re-uploaded from the
  // editable controls.  For an untouched preset the bundled assets already
  // arrived through presetAssets and `push` keeps the first copy; once World is
  // customized the plan wins so an edited upload replaces the packaged bytes.
  for (const [path, file] of plan.assets) {
    // The database was already written at its declared path above.
    if (database && file === database) continue;
    const bytes = file instanceof Uint8Array ? file : new Uint8Array(await file.arrayBuffer());
    push(path, bytes, worldCustomized);
  }
  for (const payload of draft.eventPayloads) {
    const name = String(payload.name || 'payload').replace(/[\\/]/g, '_').replace(/^\.+/, '') || 'payload';
    const bytes = payload.file instanceof Uint8Array ? payload.file : new Uint8Array(await payload.file.arrayBuffer());
    push(`events/${name}`, bytes, true);
  }
  if (draft.schemaNotes?.trim()) push('world/schema-notes.txt', encoder.encode(draft.schemaNotes.trim()), true);
  return zipBytes(entries);
}

// Read back a STORE ZIP written by zipBytes().  The builder uses it after a
// save so a Case (or a user-saved copy of the Open Library Scenario) can be
// re-loaded from its effective package without losing newly added uploads.
export function unzipEntries(bytes) {
  const data = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  const view = new DataView(data.buffer, data.byteOffset, data.byteLength);
  let eocd = -1;
  for (let index = data.length - 22; index >= 0; index -= 1) {
    if (view.getUint32(index, true) === 0x06054b50) { eocd = index; break; }
  }
  if (eocd < 0) throw new Error('The package is not a valid ZIP archive.');
  const count = view.getUint16(eocd + 10, true);
  let offset = view.getUint32(eocd + 16, true);
  const entries = new Map();
  for (let index = 0; index < count; index += 1) {
    if (view.getUint32(offset, true) !== 0x02014b50) throw new Error('The package central directory is invalid.');
    const nameLength = view.getUint16(offset + 28, true);
    const extra = view.getUint16(offset + 30, true);
    const comment = view.getUint16(offset + 32, true);
    const size = view.getUint32(offset + 20, true);
    const localOffset = view.getUint32(offset + 42, true);
    if (view.getUint32(localOffset, true) !== 0x04034b50) throw new Error('The package local header is invalid.');
    const name = new TextDecoder().decode(data.subarray(offset + 46, offset + 46 + nameLength));
    const localName = view.getUint16(localOffset + 26, true);
    const localExtra = view.getUint16(localOffset + 28, true);
    const start = localOffset + 30 + localName + localExtra;
    entries.set(name, data.slice(start, start + size));
    offset += 46 + nameLength + extra + comment;
  }
  return entries;
}

export function bytesToBase64(bytes) {
  let binary = '';
  const chunk = 0x8000;
  for (let index = 0; index < bytes.length; index += chunk) {
    binary += String.fromCharCode(...bytes.subarray(index, index + chunk));
  }
  return btoa(binary);
}

// ZIP STORE with UTF-8 names and CRC-32.  No dependency and no network.
export function zipBytes(entries) {
  const encoder = new TextEncoder();
  const chunks = [];
  const central = [];
  let offset = 0;
  const crc32 = bytes => {
    let value = 0xffffffff;
    for (const byte of bytes) {
      value ^= byte;
      for (let index = 0; index < 8; index += 1) {
        value = (value >>> 1) ^ ((value & 1) ? 0xedb88320 : 0);
      }
    }
    return (value ^ 0xffffffff) >>> 0;
  };
  for (const [path, raw] of entries) {
    const data = raw instanceof Uint8Array ? raw : new Uint8Array(raw);
    const name = encoder.encode(path);
    const checksum = crc32(data);
    const header = new Uint8Array(30 + name.length);
    const local = new DataView(header.buffer);
    local.setUint32(0, 0x04034b50, true);
    local.setUint16(4, 20, true);
    local.setUint16(6, 0x800, true);
    local.setUint32(14, checksum, true);
    local.setUint32(18, data.length, true);
    local.setUint32(22, data.length, true);
    local.setUint16(26, name.length, true);
    header.set(name, 30);
    chunks.push(header, data);
    const record = new Uint8Array(46 + name.length);
    const view = new DataView(record.buffer);
    view.setUint32(0, 0x02014b50, true);
    view.setUint16(4, 20, true);
    view.setUint16(6, 20, true);
    view.setUint16(8, 0x800, true);
    view.setUint32(16, checksum, true);
    view.setUint32(20, data.length, true);
    view.setUint32(24, data.length, true);
    view.setUint16(28, name.length, true);
    view.setUint32(42, offset, true);
    record.set(name, 46);
    central.push(record);
    offset += header.length + data.length;
  }
  const centralSize = central.reduce((total, record) => total + record.length, 0);
  const end = new Uint8Array(22);
  const endView = new DataView(end.buffer);
  endView.setUint32(0, 0x06054b50, true);
  endView.setUint16(8, entries.length, true);
  endView.setUint16(10, entries.length, true);
  endView.setUint32(12, centralSize, true);
  endView.setUint32(16, offset, true);
  const total = chunks.reduce((size, chunk) => size + chunk.length, 0) + centralSize + end.length;
  const output = new Uint8Array(total);
  let cursor = 0;
  for (const chunk of [...chunks, ...central, end]) {
    output.set(chunk, cursor);
    cursor += chunk.length;
  }
  return output;
}
