// Map every local Scenario and Case into the editable draft used by the
// five-step builder.
//
// hydrateDraft() is the single deterministic pipeline behind both entry points:
// opening a bundle (Open Library, science_virtual_lab, cooperbench,
// tau_retail_fulfillment, scenario_template or a user-saved Scenario/Case) and
// uploading a Custom Code `.py` file.  It hydrates every L1 field that an
// editable UI control can express and leaves the residual non-UI rules to
// code-view.mjs / custom-code.mjs.
//
// The same draft vocabulary is used everywhere: world.database (table
// overrides), world.files (managed items + collections), world.workspaces,
// world.mounts, channels, plain tasks and UI-expressible timed events.

import {allAgents, emptyDraft, noAgents} from './model.mjs';
import {stripOverridesFromPython} from './custom-code.mjs';
import {isUiEvent, isUiTask, mergeResidual, nonUiEvents, nonUiTasks, residualOverrides} from './residual.mjs';

const plainSelector = value => String(value || '').replace(/^(agent|group):/, '');
const WORKSPACE_MODES = ['readonly', 'shared', 'isolated', 'git'];
const FORMAT_EXTENSION = {markdown: 'md', text: 'txt', json: 'json', yaml: 'yaml', binary: 'bin'};

const isObject = value => value !== null && typeof value === 'object' && !Array.isArray(value);
const asObject = value => (isObject(value) ? value : {});
const asArray = value => (Array.isArray(value) ? value : []);

function selection(values, fallback = null) {
  const raw = Array.isArray(values) ? values : fallback;
  if (!Array.isArray(raw)) return noAgents();
  const names = [...new Set(raw.map(plainSelector).filter(Boolean))];
  if (names.includes('*')) return allAgents();
  return {all: false, names};
}

function safeFileName(value, fallback = 'file') {
  const name = String(value || '').split('/').pop().replace(/[^A-Za-z0-9_.-]+/g, '_').replace(/^[^A-Za-z0-9]+/, '');
  return name || fallback;
}

function assetFile(bytes, name) {
  const data = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes || []);
  if (typeof File === 'function') return new File([data], name);
  return {
    name,
    size: data.length,
    async arrayBuffer() {
      return data.buffer.slice(data.byteOffset, data.byteOffset + data.byteLength);
    },
    async text() {
      return new TextDecoder().decode(data);
    },
  };
}

function decodeAsset(assets, path) {
  const bytes = assets.get(path);
  if (!bytes) return '';
  try {
    return new TextDecoder().decode(bytes);
  } catch {
    return '';
  }
}

function databaseAssetPath(world, assets) {
  const database = asObject(world.database);
  const declared = database.db || database.seed_sql;
  if (typeof declared === 'string' && assets.has(declared)) return declared;
  const found = [...assets.keys()].find(path => /^world\/.*\.(sqlite|sqlite3|db)$/i.test(path));
  if (found) return found;
  if (assets.has('world/seed.sql')) return 'world/seed.sql';
  return null;
}

function attachDatabase(draft, world, assets, store) {
  const path = databaseAssetPath(world, assets);
  if (!path) return null;
  const file = assetFile(assets.get(path), safeFileName(path.split('/').pop(), 'database.sqlite'));
  draft.database.present = true;
  draft.database.sourcePath = path;
  draft.databaseReplaced = false;
  if (store) store.set('database', file);
  return file;
}

// ---------------------------------------------------------------------------
// Hydration helpers
// ---------------------------------------------------------------------------

function uniqueId(prefix, used) {
  let index = used.size + 1;
  let candidate = prefix + index;
  while (used.has(candidate)) candidate = prefix + (++index);
  used.add(candidate);
  return candidate;
}

function ensureGroup(draft, name) {
  const clean = plainSelector(name);
  if (!clean || clean === '*') return null;
  const existing = draft.groups.find(group => group.name === clean);
  if (existing) return existing.id;
  const used = new Set(draft.groups.map(group => group.id));
  const group = {id: uniqueId('g', used), name: clean};
  draft.groups.push(group);
  return group.id;
}

function agentByName(draft, name) {
  return draft.agents.find(agent => agent.name === name);
}

// Derived groups: selector names used by channels, permissions, tasks and
// events become groups, except names that already belong to an agent.
function ensureGroupsFromSelectors(draft) {
  const agentNames = new Set(draft.agents.map(agent => agent.name));
  const add = value => {
    for (const name of !value || value.all !== false ? [] : (value.names || [])) {
      const clean = plainSelector(name);
      if (!clean || clean === '*' || agentNames.has(clean)) continue;
      ensureGroup(draft, clean);
    }
  };
  for (const channel of draft.channels) add(channel.access);
  add(draft.database.defaultsRead);
  for (const table of draft.database.tables) { add(table.read); add(table.write); }
  for (const file of draft.files) { add(file.readBy); add(file.writeBy); }
  for (const collection of draft.fileCollections) { add(collection.read); add(collection.create); add(collection.write); }
  for (const workspace of draft.workspaces) add(workspace.access);
  for (const mount of draft.mounts) add(mount.access);
}

function hydrateAgents(draft, rawAgents) {
  const existingByName = new Map(draft.agents.map(agent => [agent.name, agent]));
  const used = new Set(draft.agents.map(agent => agent.id));
  const agents = asArray(rawAgents)
    .map(asObject)
    .filter(agent => typeof agent.name === 'string' && agent.name)
    .map(agent => {
      const previous = existingByName.get(agent.name);
      const groupNames = asArray(agent.groups).map(plainSelector).filter(Boolean);
      for (const name of groupNames) ensureGroup(draft, name);
      return {
        id: previous?.id || uniqueId('a', used),
        name: agent.name,
        role: typeof agent.role === 'string' ? agent.role : (previous?.role || ''),
        groups: groupNames.map(name => draft.groups.find(group => group.name === name)?.id).filter(Boolean),
        enabled: agent.enabled !== false,
        poolCount: Number(agent.count) || 1,
      };
    });
  draft.agents = agents;
}

function hydrateChannels(draft, rawChannels) {
  const used = new Set(draft.channels.map(channel => channel.id));
  draft.channels = asArray(rawChannels).map(asObject).map(channel => {
    const members = asArray(channel.members);
    const access = selection(members.length ? members : ['*']);
    const names = access.all ? [] : access.names;
    const groups = names.filter(name => draft.groups.some(group => group.name === name));
    const agentIds = names.map(name => agentByName(draft, name)?.id).filter(Boolean);
    const agents = names.filter(name => draft.agents.some(agent => agent.name === name));
    return {
      id: uniqueId('c', used),
      name: String(channel.name || 'channel'),
      wakeMode: channel.wake_mode === 'mention_only' || channel.wake_mode === 'none' ? channel.wake_mode : 'all',
      wake_mode: channel.wake_mode === 'mention_only' || channel.wake_mode === 'none' ? channel.wake_mode : 'all',
      access,
      everyone: access.all === true,
      agents,
      groups,
      agentIds,
    };
  });
}

function hydrateDatabase(draft, database, merge) {
  if (database === null) {
    // OVERRIDES["world"]["database"] = None removes the UI database.
    if (merge) {
      draft.database.present = false;
      draft.database.sourcePath = null;
      draft.database.tables = [];
    }
    return;
  }
  if (!isObject(database)) {
    if (!merge) {
      draft.database.present = false;
      draft.database.sourcePath = null;
    }
    return;
  }
  draft.database.present = true;
  if (typeof database.db === 'string' && database.db) draft.database.sourcePath = database.db;
  else if (typeof database.seed_sql === 'string' && database.seed_sql) draft.database.sourcePath = database.seed_sql;

  const defaults = asObject(database.defaults);
  if (Array.isArray(defaults.read_by)) draft.database.defaultsRead = selection(defaults.read_by);
  const concurrency = asObject(defaults.concurrency);
  if (defaults.concurrency !== undefined) {
    draft.database.concurrency = concurrency.mode === 'optimistic' ? 'optimistic' : 'none';
    draft.database.versionColumn = concurrency.version_column || 'version';
  }

  const tables = asObject(database.tables);
  if (!Object.keys(tables).length && merge) return;
  const existing = new Map(draft.database.tables.map(table => [table.name, table]));
  const used = new Set(draft.database.tables.map(table => table.id));
  const hydrated = [];
  const removed = new Set();
  for (const [name, raw] of Object.entries(tables)) {
    if (raw === null) {
      // Explicit deletion: applyCustomCodeOverrides uses the same null rule.
      if (merge) removed.add(name);
      continue;
    }
    const spec = asObject(raw);
    const previous = existing.get(name);
    const tableConcurrency = asObject(spec.concurrency);
    const readValues = Array.isArray(spec.read_by) ? spec.read_by : null;
    const writeValues = Array.isArray(spec.write_by) ? spec.write_by : null;
    hydrated.push({
      id: previous?.id || uniqueId('t', used),
      name,
      read: readValues ? selection(readValues) : (previous?.read || {...draft.database.defaultsRead, names: [...draft.database.defaultsRead.names]}),
      write: writeValues ? selection(writeValues) : (previous?.write || noAgents()),
      concurrency: spec.concurrency !== undefined
        ? (tableConcurrency.mode === 'optimistic' ? 'optimistic' : 'none')
        : (previous?.concurrency || 'none'),
      versionColumn: tableConcurrency.version_column || previous?.versionColumn || 'version',
    });
  }
  if (!merge) {
    draft.database.tables = hydrated;
    return;
  }
  const merged = new Map(existing);
  for (const name of removed) merged.delete(name);
  for (const table of hydrated) merged.set(table.name, table);
  draft.database.tables = [...merged.values()];
}

function hydrateFiles(draft, files, assets, store, merge) {
  if (!isObject(files)) {
    if (!merge) {
      draft.files = [];
      draft.fileCollections = [];
    }
    return;
  }
  const assetsMap = assets instanceof Map ? assets : new Map();
  const existingByItem = new Map(draft.files.filter(file => file.itemId).map(file => [file.itemId, file]));
  const usedIds = new Set(draft.files.map(file => file.id));
  if (!merge) draft.files = [];
  const usedSources = new Set(draft.files.map(file => file.sourcePath).filter(Boolean));
  const removedItems = new Set();
  const removedSources = new Set();

  const pushFile = (entry, bytes, name) => {
    const file = assetFile(bytes, safeFileName(name, entry.name || 'file'));
    if (store) store.set('file:' + entry.id, file);
    draft.files.push(entry);
  };

  for (const [itemId, raw] of Object.entries(asObject(files.items))) {
    if (raw === null) {
      // Explicit deletion: remove the hydrated file instead of resurrecting it.
      if (merge) {
        const previous = existingByItem.get(itemId);
        if (previous) {
          removedItems.add(itemId);
          if (previous.sourcePath) removedSources.add(previous.sourcePath);
        }
      }
      continue;
    }
    const spec = asObject(raw);
    const src = typeof spec.src === 'string' ? spec.src : '';
    let bytes = src ? assetsMap.get(src) : null;
    let contentName = src ? safeFileName(src, itemId) : '';
    if (!bytes && typeof spec.initial_content === 'string') {
      bytes = new TextEncoder().encode(spec.initial_content);
      contentName = `${safeFileName(itemId, 'file').replace(/\.[A-Za-z0-9]+$/, '')}.${FORMAT_EXTENSION[spec.format] || 'md'}`;
    }
    const previous = existingByItem.get(itemId);
    if (!bytes && !previous) continue;
    const readBy = Array.isArray(spec.read_by)
      ? selection(spec.read_by)
      : (previous?.readBy || draft.database.defaultsRead || noAgents());
    const appendBy = Array.isArray(spec.append_by) ? selection(spec.append_by) : (previous?.appendBy || noAgents());
    const writeBy = Array.isArray(spec.write_by) ? selection(spec.write_by) : (previous?.writeBy || noAgents());
    const accessMode = Array.isArray(spec.append_by) && spec.append_by.length
      ? 'append'
      : Array.isArray(spec.write_by) && spec.write_by.length
        ? 'writable'
        : (spec.append_by !== undefined || spec.write_by !== undefined ? 'readonly' : (previous?.accessMode || 'readonly'));
    const ownerName = readBy.all ? '' : readBy.names.find(candidate => agentByName(draft, candidate)) || '';
    const id = previous?.id || uniqueId('f', usedIds);
    const entry = {
      id,
      itemId,
      explicitItem: true,
      name: String(spec.title || previous?.name || contentName || itemId),
      format: typeof spec.format === 'string' ? spec.format : (previous?.format || ''),
      visibility: readBy.all ? 'public' : 'private',
      ownerId: agentByName(draft, ownerName)?.id || previous?.ownerId || '',
      readBy,
      writeBy: accessMode === 'append' ? appendBy : writeBy,
      appendBy,
      writableBy: writeBy,
      accessMode,
      autoStampActor: spec.auto_stamp_actor === true ? true : (spec.auto_stamp_actor === false ? false : Boolean(previous?.autoStampActor)),
      concurrency: spec.concurrency !== undefined
        ? (asObject(spec.concurrency).mode === 'optimistic' ? 'optimistic' : 'none')
        : (previous?.concurrency || 'none'),
      sourcePath: src || previous?.sourcePath || null,
      initialContent: typeof spec.initial_content === 'string' ? spec.initial_content : previous?.initialContent,
    };
    if (src) usedSources.add(src);
    if (previous) Object.assign(previous, entry);
    else pushFile(entry, bytes, contentName);
  }
  if (removedItems.size) draft.files = draft.files.filter(file => !removedItems.has(file.itemId));

  // Auto-discovered world/public/* and world/private/<Owner>/* assets.  They
  // are ordinary editable files; explicit world.files.items entries win.
  if (assetsMap.size) {
    for (const [path, bytes] of assetsMap) {
      if (path.startsWith('world/public/')) {
        if (usedSources.has(path)) continue;
        const relative = path.slice('world/public/'.length);
        if (!isSafeAsset(relative)) continue;
        if (merge && (removedSources.has(path) || draft.files.some(file => file.sourcePath === path))) continue;
        const name = safeFileName(relative, 'file');
        const entry = {
          id: uniqueId('f', usedIds),
          itemId: null,
          explicitItem: false,
          name,
          format: formatForName(name),
          visibility: 'public',
          ownerId: '',
          readBy: allAgents(),
          writeBy: noAgents(),
          accessMode: 'readonly',
          autoStampActor: false,
          concurrency: 'none',
          sourcePath: path,
        };
        pushFile(entry, bytes, name);
        usedSources.add(path);
      }
      if (path.startsWith('world/private/')) {
        if (usedSources.has(path)) continue;
        const relative = path.slice('world/private/'.length);
        if (!isSafeAsset(relative)) continue;
        const slash = relative.indexOf('/');
        if (slash <= 0) continue;
        const owner = relative.slice(0, slash);
        const inner = relative.slice(slash + 1);
        if (!isSafeAsset(inner)) continue;
        if (merge && (removedSources.has(path) || draft.files.some(file => file.sourcePath === path))) continue;
        const ownerAgent = agentByName(draft, owner);
        const name = `${owner}/${inner}`;
        const entry = {
          id: uniqueId('f', usedIds),
          itemId: null,
          explicitItem: false,
          name,
          format: formatForName(inner),
          visibility: 'private',
          ownerId: ownerAgent?.id || '',
          readBy: ownerAgent ? {all: false, names: [ownerAgent.name]} : noAgents(),
          writeBy: noAgents(),
          accessMode: 'readonly',
          autoStampActor: false,
          concurrency: 'none',
          sourcePath: path,
        };
        pushFile(entry, bytes, name);
        usedSources.add(path);
      }
    }
  }

  const collections = asObject(files.collections);
  const existingCollections = new Map(draft.fileCollections.map(collection => [collection.id, collection]));
  if (!merge) draft.fileCollections = [];
  const mergedCollections = new Map(merge ? existingCollections : []);
  for (const [collectionId, raw] of Object.entries(collections)) {
    if (raw === null) {
      // Explicit deletion: world.files.collections.deliveries = None removes
      // the editable collection instead of creating an empty ghost entry.
      if (merge) mergedCollections.delete(collectionId);
      continue;
    }
    const spec = asObject(raw);
    const previous = existingCollections.get(collectionId);
    mergedCollections.set(collectionId, {
      id: collectionId,
      prefix: String(spec.prefix ?? previous?.prefix ?? ''),
      read: Array.isArray(spec.read_by) ? selection(spec.read_by) : (previous?.read || noAgents()),
      create: Array.isArray(spec.create_by) ? selection(spec.create_by) : (previous?.create || noAgents()),
      write: Array.isArray(spec.write_by) ? selection(spec.write_by) : (previous?.write || noAgents()),
      extensions: Array.isArray(spec.allowed_extensions)
        ? spec.allowed_extensions.join(', ')
        : (previous?.extensions || ''),
      concurrency: asObject(spec.concurrency).mode === 'optimistic' ? 'optimistic' : (previous?.concurrency || 'none'),
      autoStampActor: spec.auto_stamp_actor !== undefined ? spec.auto_stamp_actor === true : Boolean(previous?.autoStampActor),
    });
  }
  draft.fileCollections = [...mergedCollections.values()];
}

function isSafeAsset(relative) {
  return Boolean(relative) && !relative.split('/').some(part => !part || part === '.' || part === '..' || part.startsWith('.'));
}

function formatForName(name) {
  if (/\.json$/i.test(name)) return 'json';
  if (/\.ya?ml$/i.test(name)) return 'yaml';
  if (/\.md$/i.test(name)) return 'markdown';
  if (/\.(txt|csv|tsv|log)$/i.test(name)) return 'text';
  return 'binary';
}

function hydrateWorkspaces(draft, world, assets, uploads, merge) {
  const workspaces = asObject(world.workspaces);
  const existing = new Map(draft.workspaces.map(workspace => [workspace.id, workspace]));
  if (!Object.keys(workspaces).length && merge) return;
  const merged = new Map(merge ? existing : []);
  for (const [workspaceId, raw] of Object.entries(workspaces)) {
    if (raw === null) {
      if (merge) merged.delete(workspaceId);
      continue;
    }
    const spec = asObject(raw);
    const previous = existing.get(workspaceId);
    const declaredSrc = typeof spec.src === 'string'
      ? spec.src.replace(/^world\/workspaces\//, '').replace(/^world\//, '')
      : workspaceId;
    const prefix = `world/workspaces/${declaredSrc}/`;
    const seeds = merge && previous ? [...(previous.seeds || [])] : [];
    for (const [path, bytes] of assets) {
      if (!path.startsWith(prefix)) continue;
      const relative = path.slice(prefix.length);
      if (!isSafeAsset(relative)) continue;
      if (seeds.some(seed => seed.path === relative)) continue;
      const file = assetFile(bytes, safeFileName(relative.split('/').pop(), relative));
      seeds.push({path: relative, file});
      if (uploads) uploads.set(`workspace:${workspaceId}:${relative}`, file);
    }
    merged.set(workspaceId, {
      id: workspaceId,
      mode: WORKSPACE_MODES.includes(spec.mode) ? spec.mode : (previous?.mode || 'readonly'),
      access: Array.isArray(spec.access_by) ? selection(spec.access_by) : (previous?.access || allAgents()),
      branch: typeof spec.branch === 'string' && spec.branch ? spec.branch : (previous?.branch || 'main'),
      seeds,
      description: typeof spec.description === 'string' ? spec.description : (previous?.description || ''),
    });
  }
  draft.workspaces = [...merged.values()];
}

function hydrateMounts(draft, world, merge) {
  const mounts = asObject(world.mounts);
  if (!Object.keys(mounts).length && merge) return;
  const existing = new Map(draft.mounts.map(mount => [mount.name, mount]));
  const used = new Set(draft.mounts.map(mount => mount.id));
  const merged = new Map(merge ? existing : []);
  for (const [name, raw] of Object.entries(mounts)) {
    if (raw === null) {
      if (merge) merged.delete(name);
      continue;
    }
    const spec = asObject(raw);
    const previous = existing.get(name);
    const mcp = spec.type === 'mcp' || spec.transport !== undefined || spec.allow_tools !== undefined;
    merged.set(name, {
      id: previous?.id || uniqueId('m', used),
      name,
      type: mcp ? 'mcp' : 'web',
      access: Array.isArray(spec.allowed_by) ? selection(spec.allowed_by) : (previous?.access || allAgents()),
      allowedDomains: Array.isArray(spec.allowed_domains) ? spec.allowed_domains.join(', ') : (previous?.allowedDomains || ''),
      blockedDomains: Array.isArray(spec.blocked_domains) ? spec.blocked_domains.join(', ') : (previous?.blockedDomains || ''),
      transport: spec.transport === 'http' ? 'http' : (previous?.transport || 'stdio'),
      command: Array.isArray(spec.command) ? spec.command.join(' ') : (previous?.command || ''),
      url: typeof spec.url === 'string' ? spec.url : (previous?.url || ''),
      allowTools: Array.isArray(spec.allow_tools) ? spec.allow_tools.join(', ') : (previous?.allowTools || ''),
    });
  }
  draft.mounts = [...merged.values()];
}

function hydrateTaskCard(draft, task, id, label, reference) {
  const eligible = Array.isArray(task.eligible) ? task.eligible : null;
  const assignee = typeof task.assignee === 'string' ? task.assignee : '';
  const selected = eligible
    ? draft.agents.filter(agent => eligible.some(selector => matchesAgent(draft, agent, selector)))
    : assignee ? draft.agents.filter(agent => agent.name === assignee) : draft.agents;
  const single = draft.agents.length === 1;
  return {
    id,
    ref: String(task.ref ?? reference ?? id),
    label,
    title: task.title,
    instruction: task.instruction,
    acceptance: '',
    collectFile: false,
    deliveryName: 'delivery.md',
    assignment: assignee ? 'direct' : single ? 'auto' : 'eligible',
    assigneeId: draft.agents.find(agent => agent.name === assignee)?.id || '',
    allAgents: eligible ? eligible.includes('*') : !assignee,
    agentIds: selected.map(agent => agent.id),
    agents: selected.map(agent => agent.id),
    eligible: eligible || null,
  };
}

function matchesAgent(draft, agent, selector) {
  if (selector === '*' || selector === 'agent:' + agent.name) return true;
  const name = plainSelector(selector);
  return agent.name === name || agentGroupNames(draft, agent).includes(name);
}

function agentGroupNames(draft, agent) {
  return (agent.groups || []).map(id => draft.groups.find(group => group.id === id)?.name).filter(Boolean);
}

function taskReferenceMap(draft) {
  const map = new Map();
  for (const task of draft.tasks) {
    map.set(String(task.ref ?? task.id), task.id);
    map.set(task.id, task.id);
  }
  for (const task of draft.codeTasks || []) {
    map.set(String(task.ref ?? task.id), task.id);
    map.set(task.id, task.id);
  }
  return map;
}

function hydrateTasks(draft, config, merge) {
  if (Array.isArray(config.tasks) || !merge) {
    const rawTasks = asArray(config.tasks);
    const existingByRef = new Map(draft.tasks.map(task => [String(task.ref ?? task.id), task]));
    const uiTasks = rawTasks.map(asObject).filter(isUiTask);
    const codeTasks = nonUiTasks(rawTasks);
    const cards = uiTasks.map((task, index) => {
      const id = merge
        ? (existingByRef.get(String(task.ref ?? ''))?.id || `ui-task-${index}`)
        : 'initial-' + index;
      return hydrateTaskCard(draft, task, id, 'Initial task', 'initial-' + index);
    });
    draft.tasks = cards;
    draft.codeTasks = codeTasks.map((raw, index) => ({
      id: 'code-task-' + index,
      ref: String(raw.ref ?? raw.template ?? ('code-task-' + index)),
      title: String(raw.title || raw.template || raw.ref || 'Scenario-defined task'),
      raw: structuredClone(raw),
    }));
  }

  if (!Array.isArray(config.events) && merge) return;
  const refs = taskReferenceMap(draft);
  const rawEvents = asArray(config.events);
  const uiEvents = rawEvents.map(asObject).filter(event => isUiEvent(event, isUiTask));
  const codeEvents = nonUiEvents(rawEvents, isUiTask);
  const events = [];
  for (const [index, raw] of uiEvents.entries()) {
    const trigger = asObject(raw.trigger);
    const action = asObject(asArray(raw.actions)[0]);
    const id = String(raw.id || `event_${index}`);
    const event = {id, seconds: Number(trigger.seconds) || 0, type: action.type};
    if (action.type === 'task_create') {
      Object.assign(event, hydrateTaskCard(draft, action, id, `T + ${event.seconds}s`, id), {
        id, seconds: event.seconds, type: 'task_create',
      });
    } else if (action.type === 'task_update') {
      event.taskId = refs.get(String(action.task ?? '')) || '';
      event.body = String(action.body || '');
    } else {
      event.agentId = draft.agents.find(agent => agent.name === action.agent)?.id || '';
    }
    events.push(event);
  }
  draft.events = events;
  draft.codeEvents = codeEvents.map(event => structuredClone(event));
}

// ---------------------------------------------------------------------------
// Public hydration pipeline
// ---------------------------------------------------------------------------

// Hydrate every UI-expressible L1 field from a scenario config into `draft`.
// `merge: true` merges dict sections (world database/files/workspaces/mounts)
// and replaces atomic sections (agents, channels, tasks, events), which is the
// behavior an uploaded Custom Code file needs: it wins on upload.
export function hydrateDraft(draft, config, options = {}) {
  if (!draft || typeof draft !== 'object') throw new Error('A draft is required.');
  const source = asObject(config);
  const assets = options.assets instanceof Map ? options.assets : new Map(Object.entries(options.assets || {}));
  const uploads = options.uploads instanceof Map ? options.uploads : null;
  const merge = Boolean(options.merge);
  const world = asObject(source.world);

  if (typeof source.briefing === 'string') draft.briefing = source.briefing;
  else if (source.briefing === null && merge) draft.briefing = '';
  // An explicit null on an atomic section deletes it, matching the
  // applyCustomCodeOverrides rule used when the config is rebuilt.
  if (source.agents === null && merge) draft.agents = [];
  if (source.channels === null && merge) draft.channels = [];
  if (source.tasks === null && merge) {
    draft.tasks = [];
    draft.codeTasks = [];
  }
  if (source.events === null && merge) {
    draft.events = [];
    draft.codeEvents = [];
  }
  if (Array.isArray(source.agents)) hydrateAgents(draft, source.agents);
  if (Array.isArray(source.channels)) hydrateChannels(draft, source.channels);
  if (source.default_channel !== undefined) draft.defaultChannel = source.default_channel !== false;
  if (source.adhoc_channels !== undefined) {
    draft.adhocChannels = ['shared_peers', 'any'].includes(source.adhoc_channels) ? source.adhoc_channels : 'off';
  }
  if (source.task_machine && source.task_machine.max_claims_per_turn !== undefined) {
    draft.maxClaims = Number(source.task_machine.max_claims_per_turn) || 1;
  }

  hydrateDatabase(draft, world.database, merge);
  hydrateFiles(draft, world.files, assets, uploads, merge);
  hydrateWorkspaces(draft, world, assets, uploads, merge);
  hydrateMounts(draft, world, merge);
  if (typeof world.description === 'string') draft.worldDescription = world.description;
  else if (world.description === null && merge) draft.worldDescription = '';

  hydrateTasks(draft, source, merge);
  ensureGroupsFromSelectors(draft);
  return draft;
}

// ---------------------------------------------------------------------------
// Atomic Custom Code merge
// ---------------------------------------------------------------------------

// Apply a confirmed Custom Code upload to the draft in one synchronous step.
//
// The optional merge dialog is only a confirmation surface: nothing mutates the
// draft until the user chooses Apply & Merge.  When that happens this function
// snapshots the draft first, hydrates every UI-expressible L1 field, folds the
// remaining non-UI rules into the residual and stores the pure L2 source with
// no OVERRIDES dict.  Any thrown error restores the snapshot in place, so a
// failed merge can never leave half-updated controls behind.
function restoreDraftFromBackup(draft, backup) {
  for (const key of Object.keys(draft)) delete draft[key];
  Object.assign(draft, backup);
}

function activeHandlerSourceForCommit(draft) {
  if (draft.customCode) {
    return draft.customCode.has_handler && typeof draft.customCode.source === 'string'
      ? draft.customCode.source
      : '';
  }
  return typeof draft.presetCode?.source === 'string' ? draft.presetCode.source : '';
}

// An explicit null in OVERRIDES deletes the value that the previous residual
// still carries.  Mirror every null leaf onto a copy of the previous residual
// before merging so deleted entities never come back as zombies.
function pruneResidualDeletions(residual, overrides) {
  if (!isObject(residual) || !isObject(overrides)) return isObject(residual) ? structuredClone(residual) : {};
  const result = structuredClone(residual);
  for (const [key, value] of Object.entries(overrides)) {
    if (value === null) {
      delete result[key];
    } else if (isObject(value) && isObject(result[key])) {
      result[key] = pruneResidualDeletions(result[key], value);
      // Do not leave empty containers behind after their only entry was
      // deleted; they would show up in Defined in Code and downloads.
      if (Object.keys(result[key]).length === 0) delete result[key];
    }
  }
  return result;
}

// The same explicit null deletions also remove the value from a loaded
// Scenario/Case base config, so a deleted entity in the uploaded file cannot
// be reintroduced by serializeBundle's base overlay.
function pruneConfigDeletions(config, overrides) {
  if (!isObject(config) || !isObject(overrides)) return;
  for (const [key, value] of Object.entries(overrides)) {
    if (value === null) delete config[key];
    else if (isObject(value) && isObject(config[key])) pruneConfigDeletions(config[key], value);
  }
}

function clearHandlerFromBase(draft) {
  if (isObject(draft.baseManifest?.config?.world)) delete draft.baseManifest.config.world.handler;
  if (isObject(draft.preset?.config?.world)) delete draft.preset.config.world.handler;
}

export function commitCustomCodeMerge(draft, pending, options = {}) {
  if (!draft || typeof draft !== 'object') throw new Error('A draft is required.');
  if (!pending || typeof pending !== 'object') throw new Error('A pending Custom Code update is required.');
  const parsed = isObject(pending.parsed) ? pending.parsed : {};
  const overrides = isObject(parsed.overrides) ? parsed.overrides : {};
  const source = typeof pending.source === 'string' ? pending.source : '';
  const assets = options.assets instanceof Map ? options.assets : new Map(Object.entries(options.assets || {}));
  const uploads = options.uploads instanceof Map ? options.uploads : null;
  const backup = structuredClone(draft);
  const previousHandler = activeHandlerSourceForCommit(draft);
  const previousHasHandler = Boolean(previousHandler.trim());
  try {
    hydrateDraft(draft, overrides, {merge: true, assets, uploads});

    const hasHandler = Boolean(parsed.has_handler);
    const cleanHandlerSource = hasHandler ? stripOverridesFromPython(source) : '';
    const incomingResidual = residualOverrides(overrides);
    const previousResidual = isObject(draft.customCode?.residualOverrides)
      ? draft.customCode.residualOverrides
      : isObject(draft.customCode?.overrides) ? draft.customCode.overrides : {};
    const residual = mergeResidual(pruneResidualDeletions(previousResidual, overrides), incomingResidual);
    // A loaded base config must follow explicit null deletions as well.
    if (isObject(draft.baseManifest?.config)) pruneConfigDeletions(draft.baseManifest.config, overrides);
    if (isObject(draft.preset?.config)) pruneConfigDeletions(draft.preset.config, overrides);

    draft.customCode = {
      source: cleanHandlerSource,
      fileName: pending.fileName || 'scenario_custom_code.py',
      overrides: residual,
      residualOverrides: residual,
      has_handler: hasHandler,
      handler_class: hasHandler ? (parsed.handler_class || null) : null,
      override_keys: Array.isArray(parsed.override_keys) ? [...parsed.override_keys] : Object.keys(overrides).sort(),
      handler_summary: hasHandler ? (parsed.handler_summary || null) : null,
    };

    if (!hasHandler) {
      // The user explicitly confirmed replacing a handler with pure L1 code:
      // remove the handler declaration from every packaged copy as well.
      if (draft.presetCode) draft.presetCode = null;
      clearHandlerFromBase(draft);
    }

    const handlerChanged = previousHasHandler !== hasHandler
      || (hasHandler && stripOverridesFromPython(previousHandler).trim() !== cleanHandlerSource.trim());
    if (Object.hasOwn(overrides, 'world') || handlerChanged) draft.worldCustomized = true;
    draft.customCodeEdited = true;
    return draft;
  } catch (error) {
    restoreDraftFromBackup(draft, backup);
    throw error;
  }
}

// ---------------------------------------------------------------------------
// Open Library preset
// ---------------------------------------------------------------------------

export function openLibraryDraft(manifest, presetCode = {}, assets = new Map(), uploads = null) {
  const config = asObject(manifest.config);
  const draft = emptyDraft();
  draft.title = manifest.title;
  draft.preset = structuredClone(manifest);
  const handlerSummary = presetCode && typeof presetCode.handlerSummary === 'object' && presetCode.handlerSummary !== null
    ? presetCode.handlerSummary
    : null;
  const handlerSource = presetCode && typeof presetCode.handlerSource === 'string' ? presetCode.handlerSource : '';
  draft.presetCode = handlerSummary || handlerSource
    ? {source: handlerSource, summary: handlerSummary, path: 'world/handler.py'}
    : null;

  hydrateDraft(draft, config, {assets, uploads, merge: false});
  draft.briefing = String(config.briefing || draft.briefing || '');
  draft.worldDescription = typeof asObject(config.world).description === 'string'
    ? asObject(config.world).description
    : draft.worldDescription;

  // The Open Library gallery also exposes the task_create actions that ship
  // inside the preset's event stream, so authors can add them to a run.
  const libraryTasks = asArray(config.tasks).map(asObject).filter(isUiTask).map((task, index) =>
    hydrateTaskCard(draft, task, 'initial-' + index, 'Initial task', 'initial-' + index));
  for (const event of asArray(config.events)) {
    asArray(asObject(event).actions).forEach((action, index) => {
      const entry = asObject(action);
      if (entry.type !== 'task_create') return;
      if (!isUiTask(entry)) return;
      libraryTasks.push(hydrateTaskCard(draft, entry, `${event.id}-${index}`, `T + ${asObject(event.trigger).seconds ?? 0}s`, `${event.id}-${index}`));
    });
  }
  draft.libraryTasks = libraryTasks;
  draft.tasks = structuredClone(libraryTasks);
  // The preset serializer rebuilds events from the installed manifest.
  draft.codeEvents = [];
  ensureGroupsFromSelectors(draft);
  draft.worldCustomized = false;
  return draft;
}

export {noAgents};

// ---------------------------------------------------------------------------
// Generic Scenario / Case bundle loader
// ---------------------------------------------------------------------------

// Load ANY local Scenario or Case bundle into the editable draft.
//
// bundle: {kind, scenario, case, ref, manifest, files, handler_summary}
// assetMap: Map<package-relative path, Uint8Array> fetched from the file API
// uploads: optional Map that receives File objects for the loaded database,
//          managed file items and workspace seeds (ready for buildPackageBytes)
export function draftFromBundle(bundle, assetMap = new Map(), uploads = null) {
  const manifest = bundle?.manifest;
  if (!isObject(manifest)) throw new Error('The Scenario or Case bundle has no manifest.');
  const assets = assetMap instanceof Map ? assetMap : new Map(Object.entries(assetMap || {}));
  const store = uploads instanceof Map ? uploads : new Map();
  const config = asObject(manifest.config);
  const world = asObject(config.world);
  const scenario = typeof bundle.scenario === 'string' && bundle.scenario ? bundle.scenario : String(manifest.id || 'scenario');
  const caseName = typeof bundle.case === 'string' && bundle.case ? bundle.case : null;
  const kind = bundle.kind === 'case' || caseName ? 'case' : 'scenario';
  const handlerSource = decodeAsset(assets, 'world/handler.py');
  const handlerSummary = isObject(bundle.handler_summary) ? bundle.handler_summary : null;

  if (kind === 'scenario' && scenario === 'openlibrary_sampled') {
    const draft = openLibraryDraft(manifest, {handlerSummary, handlerSource}, assets, store);
    draft.origin = {kind: 'scenario', scenario, case: null};
    draft.scenarioRef = scenario;
    draft.worldCustomized = false;
    attachDatabase(draft, world, assets, store);
    return draft;
  }

  const draft = emptyDraft();
  draft.origin = kind === 'case' ? {kind: 'case', scenario, case: caseName} : {kind: 'scenario', scenario, case: null};
  draft.scenarioRef = kind === 'case' ? `${scenario}/${caseName}` : scenario;
  draft.baseManifest = structuredClone(manifest);
  draft.title = String(manifest.title || manifest.id || 'Untitled Scenario');
  draft.preset = null;
  draft.libraryTasks = [];

  hydrateDraft(draft, config, {assets, uploads: store, merge: false});
  draft.briefing = String(config.briefing || manifest.description || draft.briefing || '');
  draft.sourceTasks = structuredClone(draft.tasks);
  const hasHandler = Boolean(handlerSummary || handlerSource);
  draft.presetCode = hasHandler ? {source: handlerSource, summary: handlerSummary, path: 'world/handler.py'} : null;
  draft.worldCustomized = false;
  attachDatabase(draft, world, assets, store);
  return draft;
}
