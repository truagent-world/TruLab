// Single unified Python Custom Code file for TruAgent scenarios.
//
// One optional Python file carries both layers:
//   L1: a literal `OVERRIDES = {...}` dict (never executed, parsed only), and
//   L2: at most one top-level `WorldHandler` subclass (executed only when the
//       server is started with --allow-custom-handler).
//
// This module mirrors maslab/scenario/escape_hatch.py deterministically: a
// small Python-literal parser and a zero-eval summary reader that never run
// user source.  The browser uses the backend parser when it is reachable and
// falls back to this module on a static HTTP server.

import {buildManifest} from './model.mjs';
import {canonicalJson, residualForDraft} from './residual.mjs';

export const CUSTOM_CODE_ALLOWED_KEYS = Object.freeze([
  'agents',
  'adhoc_channels',
  'briefing',
  'channels',
  'default_channel',
  'events',
  'task_machine',
  'task_templates',
  'tasks',
  'world',
]);

const MERGE_KEYS = new Set(['task_templates', 'world']);
const HANDLER_SUFFIX = 'WorldHandler';

const TEMPLATE = String.raw`"""Custom Code for __TITLE__.

This is the single optional Python file a scenario package may ship.  Download
it as scenario_custom_code.py and save it as world/handler.py (or point
config.world.handler at it).  It can declare L1 configuration overrides and,
optionally, one L2 WorldHandler subclass.  The server reads OVERRIDES
with ast.literal_eval only, so the L1 section never executes Python code.
The optional handler runs only after validation, and only when the server is
started with --allow-custom-handler.

Precedence: every key written in OVERRIDES wins over the configuration
built in the browser.  world and task_templates are merged
recursively; assigning None to a nested key deletes that UI-generated
entry.  Lists and atomic sections (agents, channels, tasks,
events, ...) are replaced as a whole.
"""

# The only executable-looking statement in an L1-only file is this literal
# dict.  Allowed top-level keys: __ALLOWED_KEYS__.
OVERRIDES = {
    # "briefing": "One shared goal that every agent reads before acting.",
    #
    # # Atomic sections replace the browser value as a whole:
    # "agents": [
    #     {"name": "Editor", "role": "Turns sources into a draft."},
    #     {"name": "Reviewer", "role": "Reviews the draft and files findings."},
    # ],
    #
    # # A nested None removes an item that the browser generated:
    # "world": {"files": {"collections": {"deliveries": None}}},
}

# ---------------------------------------------------------------------------
# 1. L1 world.database: table permissions, row policy, columns, concurrency
# ---------------------------------------------------------------------------
# "world": {
#     "database": {
#         "db": "world/app.sqlite",              # or "seed_sql": "world/seed.sql"
#         "defaults": {"read_by": ["*"]},         # defaults only grant reads
#         "tables": {
#             "tickets": {
#                 "read_by": ["*"],
#                 "write_by": ["group:staff"],
#                 # Optional finer write permissions:
#                 # "insert_by": ["*"], "update_by": ["group:staff"],
#                 # "delete_by": ["agent:Lead"],
#                 "row_policy": {
#                     "owner_column": "created_by",
#                     "read_scope": "all",
#                     "update_scope": "owner_or_roles",
#                     "update_bypass_roles": ["group:staff"],
#                 },
#                 "columns": {
#                     "status": {"enum": ["open", "done"], "not_blank": True},
#                     "title": {"min_length": 1, "max_length": 200},
#                     "created_by": {"auto_fill": "actor_name", "immutable": True},
#                 },
#                 "concurrency": {"mode": "optimistic", "version_column": "rev"},
#             },
#         },
#     },
# }

# ---------------------------------------------------------------------------
# 2. L1 world.files: writable and append-only items, dynamic collections
# ---------------------------------------------------------------------------
# "world": {
#     "files": {
#         "items": {
#             "notes/handbook.md": {
#                 "src": "world/public/handbook.md",
#                 "read_by": ["*"],
#                 "write_by": ["group:staff"],        # omit for a read-only item
#             },
#             "notes/audit.md": {
#                 "initial_content": "# Audit log\n",
#                 "read_by": ["*"],
#                 "append_by": ["*"],                  # append-only writers
#                 "auto_stamp_actor": True,            # prefix each append with the actor
#             },
#         },
#         "collections": {
#             "reports": {
#                 "prefix": "reports/",
#                 "read_by": ["*"],
#                 "create_by": ["*"],
#                 "write_by": ["group:staff"],
#                 "allowed_extensions": [".md", ".csv"],
#                 "auto_stamp_actor": True,
#                 "concurrency": {"mode": "optimistic"},
#             },
#         },
#     },
# }

# ---------------------------------------------------------------------------
# 3. L1 world.workspaces: readonly / shared / isolated / git
# ---------------------------------------------------------------------------
# "world": {
#     "workspaces": {
#         "reference": {"mode": "readonly", "src": "world/workspaces/reference"},
#         "team": {"mode": "shared", "src": "world/workspaces/team", "access_by": ["*"]},
#         "sandbox": {"mode": "isolated", "src": "world/workspaces/sandbox"},
#         # branch is optional for git workspaces and defaults to "main".
#         "repo": {"mode": "git", "src": "world/workspaces/repo", "branch": "release"},
#     },
# }

# ---------------------------------------------------------------------------
# 4. L1 world.mounts: read-only web and MCP resources
# ---------------------------------------------------------------------------
# "world": {
#     "mounts": {
#         "docs": {
#             "preset": "web_readonly",
#             "allowed_by": ["*"],
#             "allowed_domains": ["example.org"],
#             "description": "Read-only public documentation.",
#         },
#         "kb": {
#             "type": "mcp",
#             "transport": "stdio",
#             "command": ["example-mcp", "--stdio"],
#             "allowed_by": ["group:staff"],
#             "allow_tools": ["search", "read"],
#             "description": "Read-only knowledge-base tools.",
#         },
#     },
# }

# ---------------------------------------------------------------------------
# 5. Channels, tasks, task machine, and events
# ---------------------------------------------------------------------------
# "channels": [{"name": "review-desk", "members": ["Reviewer"], "wake_mode": "mention_only"}],
# "default_channel": True,            # add #general for multi-agent scenarios
# "adhoc_channels": "shared_peers",   # off | shared_peers | any
#
# "task_templates": {
#     "draft": {
#         "title": "Draft {topic}",
#         "instruction": "Write {topic} and save it under reports/.",
#         "tags": ["writing"],
#     },
# }
#
# "task_machine": {
#     "states": {
#         "open": {"phase": "unassigned"},
#         "review": {"phase": "active", "wake": ["Reviewer"]},
#         "done": {"phase": "terminal"},
#     },
#     "transitions": {
#         "submit": {"from": ["open"], "to": "review", "by": ["*"]},
#         "approve": {
#             "from": ["review"],
#             "to": "done",
#             "by": ["Reviewer"],
#             # A world guard blocks the transition until the file exists.
#             "guard": {
#                 "type": "world",
#                 "op": "file.exists",
#                 "params": {"file_id": "reports/final.md"},
#             },
#         },
#     },
# }
#
# "tasks": [
#     {"title": "Draft the report", "instruction": "Use the shared files.", "eligible": ["*"]},
#     {"template": "draft", "params": {"topic": "release notes"}, "tags": ["writing"]},
# ]
#
# "events": [
#     {
#         "id": "kickoff",
#         "trigger": {"type": "at", "seconds": 5},
#         "actions": [{"type": "agent_wake", "agent": "Editor"}],
#     },
#     {
#         "id": "delivered",
#         "trigger": {"type": "world", "op": "file.exists", "params": {"file_id": "reports/final.md"}},
#         "actions": [{
#             "type": "task_transition",
#             "transition": "approve",
#             "match": {"tag": "writing"},
#             "note": "Review the delivered report.",
#         }],
#         "blocking": True,
#     },
#     {
#         "id": "seed",
#         "trigger": {"type": "task", "state": "open", "count_gte": 1},
#         "actions": [{
#             "type": "world_call",
#             "op": "ingest",
#             "params": {},
#             "payload_src": "events/seed.jsonl",
#             "payload_param": "rows",
#             "payload_format": "jsonl",
#         }],
#     },
# ]

# ---------------------------------------------------------------------------
# 6. Optional L2 WorldHandler: code runs only with --allow-custom-handler
# ---------------------------------------------------------------------------
# Keep at most one WorldHandler subclass in this file. Remove the leading
# "# " from the block below to enable it.
#
# from maslab.world_sdk import WorldHandler, action, guard, invariant, query
#
#
# class CustomWorld(WorldHandler):
#     @guard(summary="At least one report exists")
#     def has_report(self, file_id: str) -> bool:
#         return self.files.exists(file_id)
#
#     @invariant(id="reports_are_named", message="reports must start with reports/")
#     def reports_are_named(self, conn) -> bool:
#         return not self.exists_in(conn, "SELECT 1 FROM files WHERE 0")
#
#     @query(roles=["*"])
#     def world_status(self, actor: str) -> dict:
#         return {"actor": actor, "branch": self.workspaces.git_head("repo")}
#
#     @action(roles=["*"])
#     def submit_report(self, actor: str, ticket_id: int, body: str) -> dict:
#         # self.tx(...) is a write transaction; self.files and self.workspaces
#         # expose controlled files and read-only git inspection.
#         with self.tx(tables=["tickets"]) as tx:
#             row, _next = tx.guard("tickets", {"id": ticket_id})
#             tx.execute(
#                 "UPDATE tickets SET status = ? WHERE id = ?",
#                 ("done", ticket_id),
#             )
#         self.files.write("reports/result.md", body)
#         return {"ticket": ticket_id, "by": actor, "title": row.get("title")}
# `;

export function renderCustomCodeTemplate(title = '') {
  const label = String(title || 'Scenario').split(/\s+/).filter(Boolean).join(' ').slice(0, 120).replaceAll('\"\"\"', "'''") || 'Scenario';
  return TEMPLATE.replace('__TITLE__', label).replace('__ALLOWED_KEYS__', CUSTOM_CODE_ALLOWED_KEYS.join(', '));
}

export function parseCustomCode(source) {
  if (typeof source !== 'string') throw new Error('Custom Code source must be a string.');
  const scan = scanSource(source);
  let overrides = {};
  if (scan.assigned) overrides = scan.value;
  if (overrides === null || !isPlainObject(overrides)) {
    throw new Error(`OVERRIDES must evaluate to a dict, got ${pythonTypeName(overrides)}.`);
  }
  if (Object.keys(overrides).some(key => typeof key !== 'string')) {
    throw new Error('OVERRIDES keys must be strings.');
  }
  checkJsonValue(overrides, 'OVERRIDES');
  const unknown = Object.keys(overrides).filter(key => !CUSTOM_CODE_ALLOWED_KEYS.includes(key));
  if (unknown.length) throw unknownKeyError(unknown);
  const handlerSummary = extractHandlerSummary(source);
  return {
    overrides,
    has_handler: handlerSummary !== null,
    handler_class: handlerSummary ? handlerSummary.class_name : null,
    override_keys: Object.keys(overrides).sort(),
    handler_summary: handlerSummary,
  };
}

export function applyCustomCodeOverrides(config, overrides) {
  if (!isPlainObject(config)) throw new Error('Scenario config must be a JSON object.');
  if (!isPlainObject(overrides)) throw new Error('OVERRIDES must be a dict.');
  checkJsonValue(overrides, 'OVERRIDES');
  const unknown = Object.keys(overrides).filter(key => !CUSTOM_CODE_ALLOWED_KEYS.includes(key));
  if (unknown.length) throw unknownKeyError(unknown);
  const merged = structuredClone(config);
  for (const key of Object.keys(overrides).sort()) {
    const value = overrides[key];
    if (MERGE_KEYS.has(key)) {
      if (value === null) {
        delete merged[key];
        continue;
      }
      if (!isPlainObject(value)) throw new Error(`OVERRIDES['${key}'] must be a dict or None.`);
      setKey(merged, key, deepMerge(isPlainObject(merged[key]) ? merged[key] : {}, value));
    } else {
      setKey(merged, key, structuredClone(value));
    }
  }
  return merged;
}

// Merge the non-UI residual overrides collected from a loaded Scenario/Case
// and/or an uploaded Custom Code file into the UI-built configuration.
//
// `world`, `task_machine` and `task_templates` merge recursively (a null value
// deletes one nested entry).  Non-UI tasks and events are appended without
// duplicating an entry that the UI/base manifest already contains, so applying
// the same residual twice (serialize() + buildManifest()) is idempotent.
export function applyResidualOverrides(config, residual) {
  if (!isPlainObject(config)) throw new Error('Scenario config must be a JSON object.');
  if (residual === null || residual === undefined) return structuredClone(config);
  if (!isPlainObject(residual)) throw new Error('Residual overrides must be a dict.');
  checkJsonValue(residual, 'OVERRIDES');
  const unknown = Object.keys(residual).filter(key => !CUSTOM_CODE_ALLOWED_KEYS.includes(key));
  if (unknown.length) throw unknownKeyError(unknown);
  const merged = structuredClone(config);
  for (const key of Object.keys(residual).sort()) {
    const value = residual[key];
    if (value === null) {
      delete merged[key];
      continue;
    }
    if (key === 'tasks' || key === 'events') {
      setKey(merged, key, appendUniqueEntries(Array.isArray(merged[key]) ? merged[key] : [], value));
      continue;
    }
    if (key === 'task_machine') {
      // A custom machine replaces the state/transition maps as a whole (the
      // same conflict rule the Python loader applies), while the UI-owned
      // max_claims_per_turn survives because it is not part of the residual.
      if (!isPlainObject(value)) throw new Error(`OVERRIDES['${key}'] must be a dict or None.`);
      const current = isPlainObject(merged[key]) ? merged[key] : {};
      const next = structuredClone(current);
      for (const field of ['states', 'transitions', 'member_policy']) {
        if (Object.hasOwn(value, field)) setKey(next, field, structuredClone(value[field]));
      }
      for (const [field, fieldValue] of Object.entries(value)) {
        if (['states', 'transitions', 'member_policy'].includes(field)) continue;
        if (fieldValue === null) delete next[field];
        else setKey(next, field, structuredClone(fieldValue));
      }
      setKey(merged, key, next);
      continue;
    }
    if (key === 'world' || key === 'task_templates') {
      if (!isPlainObject(value)) throw new Error(`OVERRIDES['${key}'] must be a dict or None.`);
      setKey(merged, key, deepMerge(isPlainObject(merged[key]) ? merged[key] : {}, value));
      continue;
    }
    setKey(merged, key, structuredClone(value));
  }
  return merged;
}

function appendUniqueEntries(base, addition) {
  if (!Array.isArray(addition)) throw new Error('Residual tasks and events must be lists.');
  const result = structuredClone(base);
  const seen = new Set(result.map(canonicalJson));
  for (const item of addition) {
    const key = canonicalJson(item);
    if (seen.has(key)) continue;
    seen.add(key);
    result.push(structuredClone(item));
  }
  return result;
}


// ---------------------------------------------------------------------------
// Zero-eval handler summary.
//
// A deterministic static mirror of maslab.scenario.escape_hatch
// (_handler_summary_from_tree).  It never imports or executes user source: it
// tokenises logical Python lines, walks top-level classes and decorated
// methods, and resolves helper-class string constants such as
// Groups.SUPER_LIBRARIANS so the static preview matches the backend parser.
// ---------------------------------------------------------------------------

const OPERATION_DECORATORS = new Set(['action', 'query', 'guard', 'invariant']);
const INJECTED_PARAM_NAMES = new Set(['self', 'actor', 'dry_run']);

export function extractHandlerSummary(source) {
  if (typeof source !== 'string') throw new Error('Custom Code source must be a string.');
  const nodes = nestedBlocks(logicalLines(source));
  const classes = topLevelClasses(nodes);
  const known = new Set();
  const handlers = [];
  for (const node of classes) {
    if (node.bases.some(base => isHandlerBase(base, known))) {
      known.add(node.name);
      handlers.push(node);
    }
  }
  if (handlers.length > 1) {
    throw new Error('Define at most one WorldHandler subclass in the custom-code file.');
  }
  if (!handlers.length) return null;
  const constants = collectStringConstants(nodes);
  const handler = handlers[0];
  const summary = {class_name: handler.name, actions: [], queries: [], guards: [], invariants: []};
  let decorators = [];
  for (const child of handler.children) {
    if (child.kind === 'decorator') { decorators.push(child.text); continue; }
    if (child.kind !== 'def') { decorators = []; continue; }
    const parsed = decorators.map(parseDecorator).find(item => item && OPERATION_DECORATORS.has(item.kind));
    decorators = [];
    if (!parsed) continue;
    const definition = parseFunctionDefinition(child.text);
    if (!definition) continue;
    const {kwargs} = parsed;
    if (parsed.kind === 'invariant') {
      summary.invariants.push({
        id: decoratorString(kwargs.id, constants) ?? definition.name,
        name: definition.name,
        message: decoratorString(kwargs.message, constants) ?? '',
      });
      continue;
    }
    const declared = decoratorString(kwargs.summary, constants);
    const entry = {
      name: decoratorString(kwargs.name, constants) ?? definition.name,
      params: visibleParameterSignatures(definition.params),
      roles: resolveRoles(kwargs.roles, constants),
      summary: declared !== null ? declared : docstringFirstLine(child),
    };
    if (parsed.kind === 'action') {
      entry.dry_run = kwargs.dry_run !== 'False';
      summary.actions.push(entry);
    } else if (parsed.kind === 'query') {
      summary.queries.push(entry);
    } else {
      summary.guards.push(entry);
    }
  }
  return summary;
}

function classifyLine(text) {
  if (text.startsWith('@')) return 'decorator';
  if (/^class\s+[A-Za-z_][A-Za-z0-9_]*/.test(text)) return 'class';
  if (/^(?:async\s+)?def\s+[A-Za-z_][A-Za-z0-9_]*\s*\(/.test(text)) return 'def';
  return 'other';
}

// Split source into logical lines: a statement may span several physical
// lines inside brackets or a triple-quoted string, and comments are dropped.
function logicalLines(source) {
  const lines = [];
  let index = 0;
  let indent = 0;
  let text = '';
  let depth = 0;
  let atLineStart = true;
  const flush = () => {
    const trimmed = text.trim();
    if (trimmed) lines.push({indent, text: trimmed});
    text = '';
    indent = 0;
  };
  while (index < source.length) {
    if (atLineStart) {
      let cursor = index;
      let spaces = 0;
      while (cursor < source.length && (source[cursor] === ' ' || source[cursor] === '\t')) {
        spaces += source[cursor] === '\t' ? 4 : 1;
        cursor += 1;
      }
      if (cursor >= source.length) break;
      if (source[cursor] === '\n') { index = cursor + 1; continue; }
      if (source[cursor] === '\r' && source[cursor + 1] === '\n') { index = cursor + 2; continue; }
      if (source[cursor] === '#') {
        while (cursor < source.length && source[cursor] !== '\n') cursor += 1;
        index = cursor;
        continue;
      }
      indent = spaces;
      index = cursor;
      atLineStart = false;
      continue;
    }
    const char = source[index];
    if (char === '#') {
      while (index < source.length && source[index] !== '\n') index += 1;
      continue;
    }
    if (stringStart(source, index)) {
      const end = skipStringRaw(source, index);
      text += source.slice(index, end);
      index = end;
      continue;
    }
    if (char === '\r') { index += 1; continue; }
    if (char === '\\' && source[index + 1] === '\n') { text += ' '; index += 2; continue; }
    if (char === '\n') {
      if (depth > 0) { text += ' '; index += 1; continue; }
      flush();
      index += 1;
      atLineStart = true;
      continue;
    }
    if (char === '(' || char === '[' || char === '{') depth += 1;
    else if (char === ')' || char === ']' || char === '}') depth -= 1;
    text += char;
    index += 1;
  }
  if (!atLineStart) flush();
  return lines;
}

function nestedBlocks(lines, minIndent = 0) {
  const nodes = [];
  let index = 0;
  while (index < lines.length) {
    const line = lines[index];
    if (line.indent < minIndent) break;
    index += 1;
    const node = {indent: line.indent, text: line.text, kind: classifyLine(line.text), children: []};
    if (index < lines.length && lines[index].indent > line.indent) {
      node.children = nestedBlocks(lines.slice(index), lines[index].indent);
      while (index < lines.length && lines[index].indent > line.indent) index += 1;
    }
    nodes.push(node);
  }
  return nodes;
}

function topLevelClasses(nodes) {
  return nodes
    .map(node => {
      if (node.kind !== 'class') return null;
      const header = parseClassHeader(node.text);
      if (!header) return null;
      return {...node, name: header.name, bases: header.bases};
    })
    .filter(Boolean);
}

function parseClassHeader(text) {
  const match = /^class\s+([A-Za-z_][A-Za-z0-9_]*)/.exec(text);
  if (!match) return null;
  const rest = text.slice(match[0].length).trimStart();
  let bases = [];
  if (rest.startsWith('(')) {
    const close = matchingBracket(text, text.length - rest.length, '(', ')');
    if (close >= 0) {
      const open = text.length - rest.length;
      bases = splitTopLevel(text.slice(open + 1, close), ',').map(base => base.trim()).filter(Boolean);
    }
  }
  return {name: match[1], bases};
}

function isHandlerBase(text, known) {
  let value = String(text || '').trim();
  while (value.endsWith(']')) {
    let depth = 0;
    let open = -1;
    for (let index = value.length - 1; index >= 0; index -= 1) {
      if (value[index] === ']') depth += 1;
      else if (value[index] === '[') {
        depth -= 1;
        if (depth === 0) { open = index; break; }
      }
    }
    if (open < 0) break;
    value = value.slice(0, open).trim();
  }
  const parts = value.split('.').map(part => part.trim()).filter(Boolean);
  if (!parts.length) return false;
  const last = parts[parts.length - 1];
  if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(last)) return false;
  if (parts.length > 1) return last === HANDLER_SUFFIX;
  return last === HANDLER_SUFFIX || last.endsWith(HANDLER_SUFFIX) || known.has(last);
}

function collectStringConstants(classes) {
  const table = {};
  const collect = (node, prefix) => {
    if (node.kind === 'class') {
      const header = parseClassHeader(node.text);
      if (!header) return;
      for (const child of node.children) collect(child, prefix + header.name + '.');
      return;
    }
    const assignment = parseStringAssignment(node.text);
    if (!assignment) return;
    for (const target of assignment.targets) setKey(table, prefix + target, assignment.value);
  };
  for (const node of classes) collect(node, '');
  return table;
}

function parseStringAssignment(text) {
  const equals = topLevelEquals(text);
  if (equals < 0) return null;
  const value = literalString(text.slice(equals + 1));
  if (value === null) return null;
  const targets = [];
  for (const segment of splitTopLevel(text.slice(0, equals), '=')) {
    let left = segment.trim();
    const colon = topLevelColon(left);
    if (colon >= 0) left = left.slice(0, colon).trim();
    for (const part of left.split(',')) {
      const name = part.trim();
      if (/^[A-Za-z_][A-Za-z0-9_]*$/.test(name)) targets.push(name);
    }
  }
  return targets.length ? {targets, value} : null;
}

function parseFunctionDefinition(text) {
  const match = /^(?:async\s+)?def\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(/.exec(text);
  if (!match) return null;
  const open = match[0].length - 1;
  const close = matchingBracket(text, open, '(', ')');
  if (close < 0) return null;
  return {
    name: match[1],
    params: splitTopLevel(text.slice(open + 1, close), ',').map(part => part.trim()).filter(Boolean),
  };
}

function visibleParameterSignatures(params) {
  const signatures = [];
  for (const part of params) {
    if (!part || part === '/' || part === '*') continue;
    const prefix = part.startsWith('**') ? '**' : part.startsWith('*') ? '*' : '';
    const body = prefix ? part.slice(prefix.length).trim() : part;
    const equals = topLevelEquals(body);
    const declaration = equals >= 0 ? body.slice(0, equals).trim() : body;
    const fallback = equals >= 0 ? body.slice(equals + 1) : undefined;
    const colon = topLevelColon(declaration);
    const name = (colon >= 0 ? declaration.slice(0, colon) : declaration).trim();
    const annotation = colon >= 0 ? declaration.slice(colon + 1) : '';
    if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(name)) continue;
    if (!prefix && (INJECTED_PARAM_NAMES.has(name) || mentionsActor(annotation))) continue;
    if (prefix && mentionsActor(annotation)) continue;
    let signature = prefix + name;
    if (annotation.trim()) signature += ': ' + normalizeAnnotation(annotation);
    if (fallback !== undefined && fallback.trim()) signature += ' = ' + normalizeDefault(fallback);
    signatures.push(signature);
  }
  return signatures;
}

function mentionsActor(annotation) {
  return /\bActor\b/.test(String(annotation || ''));
}

function normalizeAnnotation(raw) {
  let text = String(raw).trim().replace(/\s+/g, ' ');
  text = text.replace(/\s*\[\s*/g, '[').replace(/\s*\]\s*/g, ']');
  text = text.replace(/\s*,\s*/g, ', ');
  text = text.replace(/\s*\.\s*/g, '.');
  text = text.replace(/\s*\|\s*/g, ' | ');
  return text.trim();
}

function normalizeDefault(raw) {
  const text = String(raw).trim();
  const info = stringStart(text, 0);
  if (info && !info.prefix.toLowerCase().includes('f')) {
    const value = literalString(text);
    if (value !== null) return pythonStringRepr(value);
  }
  if (text === 'True' || text === 'False' || text === 'None') return text;
  if (/^[+-]?\d[\d_]*$/.test(text)) return text.replaceAll('_', '');
  return text.replace(/\s+/g, ' ');
}

function pythonStringRepr(value) {
  const quote = value.includes("'") && !value.includes('"') ? '"' : "'";
  const escaped = value
    .replaceAll('\\', '\\\\')
    .replaceAll('\n', '\\n')
    .replaceAll('\r', '\\r')
    .replaceAll('\t', '\\t')
    .replaceAll(quote, '\\' + quote);
  return quote + escaped + quote;
}

function parseDecorator(text) {
  let body = String(text || '').trim();
  if (!body.startsWith('@')) return null;
  body = body.slice(1).trim();
  let expression = body;
  let args = null;
  const open = topLevelIndex(body, '(');
  if (open >= 0) {
    const close = matchingBracket(body, open, '(', ')');
    if (close < 0) return null;
    expression = body.slice(0, open).trim();
    args = body.slice(open + 1, close);
  }
  const parts = expression.split('.').map(part => part.trim()).filter(Boolean);
  if (!parts.length) return null;
  const kind = parts[parts.length - 1];
  if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(kind)) return null;
  const kwargs = {};
  if (args !== null) {
    for (const part of splitTopLevel(args, ',')) {
      const item = part.trim();
      if (!item) continue;
      const equals = topLevelEquals(item);
      if (equals < 0) continue;
      const key = item.slice(0, equals).trim();
      if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(key)) continue;
      kwargs[key] = item.slice(equals + 1).trim();
    }
  }
  return {kind, kwargs};
}

function decoratorString(expression, constants) {
  if (expression === undefined || expression === null) return null;
  const text = String(expression).trim();
  if (!text) return null;
  const direct = literalString(text);
  if (direct !== null) return direct;
  if (!/^[A-Za-z_][A-Za-z0-9_]*(?:\s*\.\s*[A-Za-z_][A-Za-z0-9_]*)*$/.test(text)) return null;
  const dotted = text.replace(/\s+/g, '');
  if (Object.hasOwn(constants, dotted)) return constants[dotted];
  const parts = dotted.split('.');
  for (let index = 1; index < parts.length; index += 1) {
    const suffix = parts.slice(index).join('.');
    if (Object.hasOwn(constants, suffix)) return constants[suffix];
  }
  return null;
}

function resolveRoles(expression, constants) {
  if (expression === undefined) return ['*'];
  const text = String(expression).trim();
  if (!text || text === 'None') return ['*'];
  const open = text[0];
  const close = open === '[' ? ']' : open === '(' ? ')' : open === '{' ? '}' : '';
  if (close && text.endsWith(close) && matchingBracket(text, 0, open, close) === text.length - 1) {
    return splitTopLevel(text.slice(1, -1), ',')
      .map(part => part.trim())
      .filter(Boolean)
      .map(part => decoratorString(part, constants) ?? part.replace(/\s+/g, ' '));
  }
  return [decoratorString(text, constants) ?? text.replace(/\s+/g, ' ')];
}

function docstringFirstLine(node) {
  const first = node.children[0];
  if (!first || first.kind === 'decorator' || first.kind === 'def' || first.kind === 'class') return '';
  const value = literalString(first.text);
  if (value === null) return '';
  const lines = value.trim().split(/\r?\n/);
  return lines.length ? lines[0].trim() : '';
}

function literalString(text) {
  const source = String(text ?? '').trim();
  if (!source) return null;
  const info = stringStart(source, 0);
  if (!info || info.prefix.toLowerCase().includes('f')) return null;
  const parser = new LiteralParser(source, 0, () => 1);
  let parsed;
  try {
    parsed = parser.parseValue();
  } catch {
    return null;
  }
  if (typeof parsed.value !== 'string') return null;
  if (source.slice(parsed.end).trim()) return null;
  return parsed.value;
}

function matchingBracket(text, index, open, close) {
  let depth = 0;
  let cursor = index;
  while (cursor < text.length) {
    const char = text[cursor];
    if (stringStart(text, cursor)) {
      cursor = skipStringRaw(text, cursor);
      continue;
    }
    if (char === open) depth += 1;
    else if (char === close) {
      depth -= 1;
      if (depth === 0) return cursor;
    }
    cursor += 1;
  }
  return -1;
}

function topLevelIndex(text, needle) {
  let depth = 0;
  let index = 0;
  while (index < text.length) {
    const char = text[index];
    if (stringStart(text, index)) {
      index = skipStringRaw(text, index);
      continue;
    }
    if (char === '(' || char === '[' || char === '{') {
      if (char === needle && depth === 0) return index;
      depth += 1;
    } else if (char === ')' || char === ']' || char === '}') {
      depth -= 1;
    } else if (char === needle && depth === 0) {
      return index;
    }
    index += 1;
  }
  return -1;
}

function topLevelEquals(text) {
  let depth = 0;
  let index = 0;
  while (index < text.length) {
    const char = text[index];
    if (stringStart(text, index)) {
      index = skipStringRaw(text, index);
      continue;
    }
    if (char === '(' || char === '[' || char === '{') depth += 1;
    else if (char === ')' || char === ']' || char === '}') depth -= 1;
    else if (char === '=' && depth === 0) {
      const before = text[index - 1];
      const after = text[index + 1];
      if (after !== '=' && before !== '=' && before !== '!' && before !== '<' && before !== '>' && before !== ':') {
        return index;
      }
    }
    index += 1;
  }
  return -1;
}

function topLevelColon(text) {
  let depth = 0;
  let index = 0;
  while (index < text.length) {
    const char = text[index];
    if (stringStart(text, index)) {
      index = skipStringRaw(text, index);
      continue;
    }
    if (char === '(' || char === '[' || char === '{') depth += 1;
    else if (char === ')' || char === ']' || char === '}') depth -= 1;
    else if (char === ':' && depth === 0) return index;
    index += 1;
  }
  return -1;
}

function setKey(target, key, value) {
  Object.defineProperty(target, key, {value, enumerable: true, writable: true, configurable: true});
}

function deepMerge(base, override) {
  const result = structuredClone(base);
  for (const [key, value] of Object.entries(override)) {
    if (value === null) {
      delete result[key];
    } else if (isPlainObject(value)) {
      setKey(result, key, deepMerge(isPlainObject(result[key]) ? result[key] : {}, value));
    } else {
      setKey(result, key, structuredClone(value));
    }
  }
  return result;
}

function unknownKeyError(keys) {
  return new Error(
    `Unknown OVERRIDES key(s): ${[...keys].sort().join(', ')}. ` +
    `Allowed keys: ${CUSTOM_CODE_ALLOWED_KEYS.join(', ')}.`,
  );
}

function isPlainObject(value) {
  return value !== null && typeof value === 'object' &&
    !Array.isArray(value) && !(value instanceof PyTuple) && !(value instanceof PySet) &&
    !(value instanceof PyBytes) && !(value instanceof PyComplex);
}

function pythonTypeName(value) {
  if (value === null) return 'NoneType';
  if (value instanceof PyTuple) return 'tuple';
  if (value instanceof PySet) return 'set';
  if (value instanceof PyBytes) return 'bytes';
  if (value instanceof PyComplex) return 'complex';
  if (Array.isArray(value)) return 'list';
  switch (typeof value) {
    case 'boolean': return 'bool';
    case 'string': return 'str';
    case 'number': return Number.isInteger(value) ? 'int' : 'float';
    case 'object': return 'dict';
    default: return typeof value;
  }
}

class PyTuple extends Array {}
class PySet {
  constructor(values) { this.values = values; }
}
class PyBytes {
  constructor(value) { this.value = value; }
}
class PyComplex {
  constructor(value) { this.value = value; }
}

function checkJsonValue(value, path) {
  if (value === null || typeof value === 'boolean' || typeof value === 'string') return;
  if (typeof value === 'number') return;
  if (value instanceof PyTuple) throw jsonValueError('tuple', path);
  if (value instanceof PySet) throw jsonValueError('set', path);
  if (value instanceof PyBytes) throw jsonValueError('bytes', path);
  if (value instanceof PyComplex) throw jsonValueError('complex', path);
  if (Array.isArray(value)) {
    value.forEach((item, index) => checkJsonValue(item, `${path}[${index}]`));
    return;
  }
  if (isPlainObject(value)) {
    for (const [key, item] of Object.entries(value)) {
      if (typeof key !== 'string') throw new Error('OVERRIDES keys must be strings.');
      checkJsonValue(item, `${path}.${key}`);
    }
    return;
  }
  throw jsonValueError(pythonTypeName(value), path);
}

function jsonValueError(kind, path) {
  return new Error(
    'OVERRIDES values must be JSON-compatible (dict, list, string, number, boolean, or None); ' +
    `found ${kind} at ${path}.`,
  );
}

// ---------------------------------------------------------------------------
// Top-level scanner: finds OVERRIDES and WorldHandler classes without eval.
// ---------------------------------------------------------------------------

function scanSource(source) {
  const lineOf = makeLineIndex(source);
  let index = 0;
  let depth = 0;
  let statementStart = true;
  let indentOnly = true;
  let lineStart = 0;
  let assigned = false;
  let value;
  let valueLine = 0;
  let overrideStart = 0;
  let overrideEnd = 0;
  let overrideIndex = 0;
  const handlers = [];
  const knownHandlers = new Set();
  const length = source.length;
  while (index < length) {
    const char = source[index];
    if (char === '\n') {
      index += 1;
      lineStart = index;
      statementStart = true;
      indentOnly = true;
      continue;
    }
    if (char === ' ' || char === '\t' || char === '\r' || char === '\f') {
      index += 1;
      continue;
    }
    if (char === '#') {
      while (index < length && source[index] !== '\n') index += 1;
      continue;
    }
    const topLevel = depth === 0 && statementStart && (!indentOnly || index === lineStart);
    if (topLevel && startsWord(source, index, 'OVERRIDES')) {
      const statementBegin = source.lastIndexOf('\n', index - 1) + 1;
      const result = readOverrides(source, index, lineOf);
      if (result.assigned) {
        if (assigned) throw new Error('OVERRIDES may be assigned only once in the custom-code file.');
        assigned = true;
        value = result.value;
        valueLine = result.valueLine;
        overrideStart = statementBegin;
        overrideEnd = statementEnd(source, result.end);
        overrideIndex = index;
      }
      index = result.end;
      statementStart = false;
      indentOnly = false;
      continue;
    }
    if (topLevel && startsWord(source, index, 'class')) {
      const result = readClass(source, index, lineOf, knownHandlers);
      if (result.handler) handlers.push(result.name);
      index = result.end;
      statementStart = false;
      indentOnly = false;
      continue;
    }
    if (char === '"' || char === "'") {
      index = skipString(source, index, lineOf);
      statementStart = false;
      indentOnly = false;
      continue;
    }
    if (char === '(' || char === '[' || char === '{') {
      depth += 1;
      index += 1;
      statementStart = false;
      indentOnly = false;
      continue;
    }
    if (char === ')' || char === ']' || char === '}') {
      depth -= 1;
      if (depth < 0) syntaxError(lineOf(index), 'unmatched closing bracket');
      index += 1;
      statementStart = false;
      indentOnly = false;
      continue;
    }
    if (char === ';' && depth === 0) {
      index += 1;
      statementStart = true;
      indentOnly = false;
      continue;
    }
    statementStart = false;
    indentOnly = false;
    index += 1;
  }
  if (depth !== 0) syntaxError(lineOf(length), 'unexpected EOF while parsing');
  if (assigned && valueLine === 0) valueLine = lineOf(length);
  return {assigned, value, handlers, valueLine, overrideStart, overrideEnd, overrideIndex};

function statementEnd(source, index) {
  let cursor = index;
  while (cursor < source.length && ' \t\r'.includes(source[cursor])) cursor += 1;
  if (source[cursor] === '#') {
    while (cursor < source.length && source[cursor] !== '\n') cursor += 1;
  }
  if (source[cursor] === '\n') cursor += 1;
  return cursor;
}
}

function startsWord(source, index, word) {
  if (!source.startsWith(word, index)) return false;
  const before = source[index - 1];
  const after = source[index + word.length];
  return !(before && isIdentifierChar(before)) && !(after && isIdentifierChar(after));
}

function isIdentifierChar(char) {
  return /[A-Za-z0-9_]/.test(char);
}

function readOverrides(source, index, lineOf) {
  let cursor = index + 'OVERRIDES'.length;
  cursor = skipInlineSpace(source, cursor);
  const char = source[cursor];
  if (char === '=' && source[cursor + 1] !== '=') {
    return parseOverridesValue(source, cursor + 1, lineOf);
  }
  if (char === ':' ) {
    const assign = findAnnotationEquals(source, cursor + 1);
    if (assign < 0) throw literalError(lineOf(index));
    return parseOverridesValue(source, assign + 1, lineOf);
  }
  if (char === '+' && source[cursor + 1] === '=') {
    throw new Error('OVERRIDES must be a single literal assignment, not an augmented assignment.');
  }
  return {assigned: false, end: index + 'OVERRIDES'.length};
}

function findAnnotationEquals(source, index) {
  let depth = 0;
  let cursor = index;
  while (cursor < source.length) {
    const char = source[cursor];
    if (char === '\n' && depth === 0) return -1;
    if (char === '#' && depth === 0) {
      while (cursor < source.length && source[cursor] !== '\n') cursor += 1;
      continue;
    }
    if (char === '"' || char === "'") {
      cursor = skipStringRaw(source, cursor);
      continue;
    }
    if (char === '(' || char === '[' || char === '{') depth += 1;
    else if (char === ')' || char === ']' || char === '}') depth -= 1;
    else if (char === '=' && depth === 0 && source[cursor + 1] !== '=') return cursor;
    cursor += 1;
  }
  return -1;
}

function parseOverridesValue(source, start, lineOf) {
  const parser = new LiteralParser(source, start, lineOf);
  const parsed = parser.parseValue();
  let cursor = parsed.end;
  while (cursor < source.length && ' \t\r\f'.includes(source[cursor])) cursor += 1;
  if (source[cursor] === '#') {
    while (cursor < source.length && source[cursor] !== '\n') cursor += 1;
  }
  if (cursor < source.length && source[cursor] !== '\n' && source[cursor] !== ';') {
    throw literalError(lineOf(parsed.start));
  }
  return {assigned: true, value: parsed.value, valueLine: lineOf(parsed.start), end: cursor};
}

function readClass(source, index, lineOf, knownHandlers) {
  let cursor = index + 'class'.length;
  cursor = skipInlineSpace(source, cursor);
  const nameMatch = /^[A-Za-z_][A-Za-z0-9_]*/.exec(source.slice(cursor, cursor + 128));
  if (!nameMatch) return {handler: false, end: index + 'class'.length};
  const name = nameMatch[0];
  cursor += name.length;
  let bases = '';
  const afterName = skipInlineSpace(source, cursor);
  if (source[afterName] === '(') {
    const close = findMatching(source, afterName, '(', ')', lineOf);
    bases = source.slice(afterName + 1, close);
    cursor = close + 1;
  }
  let handler = false;
  for (const base of splitTopLevel(bases, ',')) {
    const identifier = baseIdentifier(base);
    if (!identifier) continue;
    if (identifier === HANDLER_SUFFIX || identifier.endsWith(HANDLER_SUFFIX) || knownHandlers.has(identifier)) {
      handler = true;
      break;
    }
  }
  if (handler) knownHandlers.add(name);
  return {handler, name, end: cursor};
}

function splitTopLevel(text, separator) {
  const parts = [];
  let depth = 0;
  let start = 0;
  let index = 0;
  while (index < text.length) {
    const char = text[index];
    if (char === '"' || char === "'") {
      index = skipStringRaw(text, index);
      continue;
    }
    if (char === '(' || char === '[' || char === '{') depth += 1;
    else if (char === ')' || char === ']' || char === '}') depth -= 1;
    else if (char === separator && depth === 0) {
      parts.push(text.slice(start, index));
      start = index + 1;
    }
    index += 1;
  }
  parts.push(text.slice(start));
  return parts;
}

function baseIdentifier(text) {
  let value = text.trim();
  while (value.endsWith(']')) {
    let depth = 0;
    let open = -1;
    for (let index = value.length - 1; index >= 0; index -= 1) {
      const char = value[index];
      if (char === ']') depth += 1;
      else if (char === '[') {
        depth -= 1;
        if (depth === 0) { open = index; break; }
      }
    }
    if (open < 0) break;
    value = value.slice(0, open).trim();
  }
  const match = /([A-Za-z_][A-Za-z0-9_]*)\s*$/.exec(value);
  return match ? match[1] : null;
}

function findMatching(source, index, open, close, lineOf) {
  let depth = 0;
  let cursor = index;
  while (cursor < source.length) {
    const char = source[cursor];
    if (char === '"' || char === "'") {
      cursor = skipStringRaw(source, cursor);
      continue;
    }
    if (char === '#') {
      while (cursor < source.length && source[cursor] !== '\n') cursor += 1;
      continue;
    }
    if (char === open) depth += 1;
    else if (char === close) {
      depth -= 1;
      if (depth === 0) return cursor;
    }
    cursor += 1;
  }
  syntaxError(lineOf(index), `unclosed '${open}'`);
}

function skipInlineSpace(source, index) {
  while (index < source.length && ' \t\r\f'.includes(source[index])) index += 1;
  return index;
}

function skipStringRaw(source, index) {
  const info = stringStart(source, index);
  if (!info) return index + 1;
  let cursor = info.quoteAt;
  const quote = source[cursor];
  const triple = source.startsWith(quote + quote + quote, cursor);
  cursor += triple ? 3 : 1;
  const raw = info.prefix.toLowerCase().includes('r');
  while (cursor < source.length) {
    if (triple) {
      if (source.startsWith(quote + quote + quote, cursor)) return cursor + 3;
    } else if (source[cursor] === quote) {
      return cursor + 1;
    }
    if (source[cursor] === '\\' && !raw) cursor += 2;
    else if (source[cursor] === '\\' && raw) cursor += 2;
    else cursor += 1;
  }
  return source.length;
}

function skipString(source, index, lineOf) {
  const end = skipStringRaw(source, index);
  if (end >= source.length && !isTerminatedString(source, index, end)) {
    syntaxError(lineOf(index), 'unterminated string literal');
  }
  return end;
}

function isTerminatedString(source, index, end) {
  if (end === source.length) return false;
  const info = stringStart(source, index);
  if (!info) return true;
  const quote = source[info.quoteAt];
  const triple = source.startsWith(quote + quote + quote, info.quoteAt);
  return source.slice(info.quoteAt, end).endsWith(triple ? quote + quote + quote : quote);
}

function stringStart(source, index) {
  const char = source[index];
  if (char === '"' || char === "'") return {prefix: '', quoteAt: index};
  const prefix = /^[rRbBuUfF]{1,3}/.exec(source.slice(index, index + 3));
  if (!prefix) return null;
  const quoteAt = index + prefix[0].length;
  if (source[quoteAt] === '"' || source[quoteAt] === "'") return {prefix: prefix[0], quoteAt};
  return null;
}

function makeLineIndex(source) {
  const starts = [0];
  for (let index = 0; index < source.length; index += 1) {
    if (source[index] === '\n') starts.push(index + 1);
  }
  return position => {
    let low = 0;
    let high = starts.length - 1;
    while (low < high) {
      const middle = Math.ceil((low + high) / 2);
      if (starts[middle] <= position) low = middle;
      else high = middle - 1;
    }
    return low + 1;
  };
}

function syntaxError(line, detail) {
  throw new Error(`Custom Code syntax error at line ${line}: ${detail}.`);
}

function literalError(line) {
  return new Error(
    `OVERRIDES must be a literal dict (line ${line}); variables, function calls, ` +
    'and other expressions are not allowed.',
  );
}

// ---------------------------------------------------------------------------
// Strict Python literal parser (the subset accepted by ast.literal_eval).
// ---------------------------------------------------------------------------

class LiteralParser {
  constructor(source, index, lineOf) {
    this.source = source;
    this.index = index;
    this.lineOf = lineOf;
  }

  parseValue() {
    this.skip();
    const start = this.index;
    const value = this.parseAtom();
    return {value, start, end: this.index};
  }

  fail(detail = 'variables, function calls, and other expressions are not allowed.') {
    throw new Error(`OVERRIDES must be a literal dict (line ${this.lineOf(this.index)}); ${detail}`);
  }

  skip() {
    const source = this.source;
    while (this.index < source.length) {
      const char = source[this.index];
      if (' \t\r\n\f'.includes(char)) { this.index += 1; continue; }
      if (char === '#') {
        while (this.index < source.length && source[this.index] !== '\n') this.index += 1;
        continue;
      }
      if (char === '\\' && source[this.index + 1] === '\n') { this.index += 2; continue; }
      break;
    }
  }

  parseAtom() {
    this.skip();
    const source = this.source;
    const char = source[this.index];
    if (char === undefined) this.fail('unexpected EOF while parsing.');
    if (char === '[') return this.parseList();
    if (char === '(') return this.parseTuple();
    if (char === '{') return this.parseBrace();
    const string = stringStart(source, this.index);
    if (string) return this.parseString(string);
    if (/[0-9]/.test(char) || ((char === '+' || char === '-') && /[0-9.]/.test(source[this.index + 1] || '')) || (char === '.' && /[0-9]/.test(source[this.index + 1] || ''))) {
      return this.parseNumber();
    }
    if (/[A-Za-z_]/.test(char)) {
      const match = /^[A-Za-z_][A-Za-z0-9_]*/.exec(source.slice(this.index, this.index + 64));
      this.index += match[0].length;
      if (match[0] === 'True') return true;
      if (match[0] === 'False') return false;
      if (match[0] === 'None') return null;
      this.fail();
    }
    this.fail();
  }

  parseList() {
    this.index += 1;
    const values = [];
    this.skip();
    if (this.source[this.index] === ']') { this.index += 1; return values; }
    while (true) {
      values.push(this.parseAtom());
      this.skip();
      const char = this.source[this.index];
      if (char === ',') {
        this.index += 1;
        this.skip();
        if (this.source[this.index] === ']') { this.index += 1; break; }
        continue;
      }
      if (char === ']') { this.index += 1; break; }
      this.fail('expected a comma or closing bracket.');
    }
    return values;
  }

  parseTuple() {
    this.index += 1;
    this.skip();
    if (this.source[this.index] === ')') { this.index += 1; return new PyTuple(); }
    const first = this.parseAtom();
    this.skip();
    if (this.source[this.index] !== ',') {
      if (this.source[this.index] !== ')') this.fail('expected a closing parenthesis.');
      this.index += 1;
      return first;
    }
    const values = new PyTuple();
    values.push(first);
    let closed = false;
    while (this.source[this.index] === ',') {
      this.index += 1;
      this.skip();
      if (this.source[this.index] === ')') { this.index += 1; closed = true; break; }
      values.push(this.parseAtom());
      this.skip();
    }
    if (!closed) {
      if (this.source[this.index] !== ')') this.fail('expected a closing parenthesis.');
      this.index += 1;
    }
    return values;
  }

  parseBrace() {
    this.index += 1;
    this.skip();
    if (this.source[this.index] === '}') { this.index += 1; return {}; }
    const first = this.parseAtom();
    this.skip();
    if (this.source[this.index] === ':') {
      const entries = [];
      let key = first;
      while (true) {
        if (this.source[this.index] !== ':') this.fail('expected a colon in a dict literal.');
        this.index += 1;
        const value = this.parseAtom();
        entries.push([key, value]);
        this.skip();
        const char = this.source[this.index];
        if (char === ',') {
          this.index += 1;
          this.skip();
          if (this.source[this.index] === '}') { this.index += 1; break; }
          key = this.parseAtom();
          this.skip();
          continue;
        }
        if (char === '}') { this.index += 1; break; }
        this.fail('expected a comma or closing brace.');
      }
      const result = {};
      for (const [entryKey, entryValue] of entries) {
        if (typeof entryKey !== 'string') throw new Error('OVERRIDES keys must be strings.');
        setKey(result, entryKey, entryValue);
      }
      return result;
    }
    const values = [first];
    while (this.source[this.index] === ',') {
      this.index += 1;
      this.skip();
      if (this.source[this.index] === '}') { this.index += 1; break; }
      values.push(this.parseAtom());
      this.skip();
    }
    if (this.source[this.index] !== '}') this.fail('expected a closing brace.');
    this.index += 1;
    return new PySet(values);
  }

  parseString(info) {
    const source = this.source;
    const prefix = info.prefix.toLowerCase();
    if (prefix.includes('f')) this.fail();
    let cursor = info.quoteAt;
    const quote = source[cursor];
    const triple = source.startsWith(quote + quote + quote, cursor);
    cursor += triple ? 3 : 1;
    const raw = prefix.includes('r');
    let value = '';
    let closed = false;
    while (cursor < source.length) {
      if (triple ? source.startsWith(quote + quote + quote, cursor) : source[cursor] === quote) {
        cursor += triple ? 3 : 1;
        closed = true;
        break;
      }
      const char = source[cursor];
      if (char === '\n' && !triple) this.fail('unterminated string literal.');
      if (char === '\\') {
        if (raw) {
          value += char;
          if (cursor + 1 < source.length) value += source[cursor + 1];
          cursor += 2;
          continue;
        }
        const decoded = decodeEscape(source, cursor);
        value += decoded.text;
        cursor = decoded.next;
        continue;
      }
      value += char;
      cursor += 1;
    }
    if (!closed) this.fail('unterminated string literal.');
    this.index = cursor;
    if (prefix.includes('b')) return new PyBytes(value);
    return value;
  }

  parseNumber() {
    const source = this.source;
    let sign = 1;
    if (source[this.index] === '+' || source[this.index] === '-') {
      if (source[this.index] === '-') sign = -1;
      this.index += 1;
    }
    const rest = source.slice(this.index, this.index + 256);
    const integer = /^(0[xX][0-9a-fA-F](?:_?[0-9a-fA-F])*|0[oO][0-7](?:_?[0-7])*|0[bB][01](?:_?[01])*)/.exec(rest);
    if (integer) {
      const text = integer[0].replaceAll('_', '');
      const base = /^0[xX]/.test(text) ? 16 : /^0[oO]/.test(text) ? 8 : /^0[bB]/.test(text) ? 2 : 10;
      this.index += integer[0].length;
      this.rejectNumberSuffix();
      return sign * Number.parseInt(text.replace(/^0[xXoObB]/, ''), base);
    }
    const floating = /^((?:\d(?:_?\d)*)?\.\d(?:_?\d)*(?:[eE][+-]?\d(?:_?\d)*)?|\d(?:_?\d)*\.(?:[eE][+-]?\d(?:_?\d)*)?|\d(?:_?\d)*(?:[eE][+-]?\d(?:_?\d)*))(j|J)?/.exec(rest);
    if (floating) {
      this.index += floating[0].length;
      const complex = Boolean(floating[2]);
      const text = floating[0].replace(/[jJ]$/, '').replaceAll('_', '');
      const value = Number.parseFloat(text);
      if (!Number.isFinite(value) && !/[eE]/.test(text)) this.fail();
      return complex ? new PyComplex(sign * value) : sign * value;
    }
    const plain = /^\d(?:_?\d)*/.exec(rest);
    if (plain) {
      this.index += plain[0].length;
      this.rejectNumberSuffix();
      return sign * Number.parseInt(plain[0].replaceAll('_', ''), 10);
    }
    this.fail();
  }

  rejectNumberSuffix() {
    if (/[A-Za-z_]/.test(this.source[this.index] || '')) this.fail();
  }
}

function decodeEscape(source, index) {
  const next = source[index + 1];
  if (next === undefined) return {text: '\\', next: index + 1};
  const simple = {'\\': '\\', "'": "'", '"': '"', 'n': '\n', 't': '\t', 'r': '\r', 'b': '\b', 'f': '\f', 'v': '\v', 'a': '\x07', '0': '\0'};
  if (next === '\n') return {text: '', next: index + 2};
  if (Object.hasOwn(simple, next)) {
    if (next === '0' && /[0-7]/.test(source[index + 2] || '')) {
      const octal = /^[0-7]{1,3}/.exec(source.slice(index + 1, index + 4));
      return {text: String.fromCodePoint(Number.parseInt(octal[0], 8)), next: index + 1 + octal[0].length};
    }
    return {text: simple[next], next: index + 2};
  }
  if (/[1-7]/.test(next)) {
    const octal = /^[0-7]{1,3}/.exec(source.slice(index + 1, index + 4));
    return {text: String.fromCodePoint(Number.parseInt(octal[0], 8)), next: index + 1 + octal[0].length};
  }
  if (next === 'x') {
    const hex = /^[0-9a-fA-F]{2}/.exec(source.slice(index + 2, index + 4));
    if (!hex) return {text: '\\x', next: index + 2};
    return {text: String.fromCodePoint(Number.parseInt(hex[0], 16)), next: index + 4};
  }
  if (next === 'u' || next === 'U') {
    const width = next === 'u' ? 4 : 8;
    const hex = new RegExp(`^[0-9a-fA-F]{${width}}`).exec(source.slice(index + 2, index + 2 + width));
    if (!hex) return {text: '\\' + next, next: index + 2};
    const code = Number.parseInt(hex[0], 16);
    return {text: code <= 0x10ffff ? String.fromCodePoint(code) : '\\' + next, next: index + 2 + width};
  }
  if (next === 'N' && source[index + 2] === '{') {
    const close = source.indexOf('}', index + 3);
    if (close > 0) return {text: source.slice(index, close + 1), next: close + 1};
  }
  return {text: '\\' + next, next: index + 2};
}

// Clear the attached Custom Code and its event payloads.  The hydrated UI
// values stay editable; only the edited marker resets so the top-right wrench
// disappears.
export function clearCustomCode(draft) {
  if (!draft || typeof draft !== 'object') throw new Error('A draft is required.');
  draft.customCode = null;
  draft.customCodeEdited = false;
  draft.eventPayloads = [];
  return draft;
}

// ---------------------------------------------------------------------------
// Strip a packaged OVERRIDES dict
//
// scenario.json is the single source of truth for every UI-expressible setting.
// A packaged world/handler.py must therefore carry the pure L2 source only: if
// it kept an old OVERRIDES dict, the backend _prepare_custom_package step would
// re-apply it on top of scenario.json and could revert later UI edits.  This
// removes the top-level assignment (plain or annotated) while preserving the
// module docstring, imports, comments, helper classes and the WorldHandler.
// A source without OVERRIDES is returned byte-for-byte unchanged.
// ---------------------------------------------------------------------------
export function stripOverridesFromPython(source) {
  if (typeof source !== 'string') return '';
  if (!source) return source;
  let scan;
  try {
    scan = scanSource(source);
  } catch {
    // Invalid Python has no deterministic assignment boundary to remove; the
    // parser rejects it before an upload commits, so leave the text untouched.
    return source;
  }
  if (!scan.assigned || scan.overrideEnd <= scan.overrideStart) return source;
  let start = scan.overrideStart;
  // A statement after a top-level semicolon starts on the same line; remove
  // only the OVERRIDES statement there instead of the whole line.
  if (scan.overrideIndex > start && source.slice(start, scan.overrideIndex).trim() !== '') {
    const semicolon = source.lastIndexOf(';', scan.overrideIndex);
    if (semicolon >= start) {
      start = semicolon + 1;
      while (source[start] === ' ' || source[start] === '\t') start += 1;
    }
  }
  const before = source.slice(0, start);
  const after = source.slice(scan.overrideEnd);
  // Keep exactly the blank-line separation the surrounding code had, never a
  // triple newline at the seam where the dict used to be.
  const beforeTrim = before.replace(/[ \t]+$/, '').replace(/\n+$/, '');
  const afterTrim = after.replace(/^\n+/, '');
  const lead = before.length - beforeTrim.length;
  const trail = after.length - afterTrim.length;
  if (!afterTrim) return beforeTrim ? beforeTrim + '\n' : '';
  if (!beforeTrim) return afterTrim;
  const gap = Math.min(2, Math.max(lead, trail ? 2 : 1));
  return beforeTrim + '\n'.repeat(gap) + afterTrim;
}

// ---------------------------------------------------------------------------
// Field-level conflict detection
//
// Pure: it never touches the DOM and never mutates the draft.  The current
// effective config is buildManifest(draft, uploads).config; the incoming config
// is the parsed OVERRIDES dict plus the optional L2 WorldHandler source.
// Additions and identical values are never conflicts: only replacing or
// deleting a value that already exists needs explicit confirmation.
// ---------------------------------------------------------------------------

const TOP_LEVEL_CONFLICT_LABELS = Object.freeze({
  briefing: 'Briefing',
  agents: 'Agents',
  channels: 'Channels',
  default_channel: 'Default Channel',
  adhoc_channels: 'Ad-hoc Channels',
  task_machine: 'Task Machine',
  task_templates: 'Task Templates',
  tasks: 'Tasks',
  events: 'Events',
});

const PROPERTY_LABELS = Object.freeze({
  db: 'Database File',
  seed_sql: 'Seed SQL',
  defaults: 'Database Defaults',
  tables: 'Tables',
  read_by: 'Read Access',
  write_by: 'Write Access',
  insert_by: 'Insert Access',
  update_by: 'Update Access',
  delete_by: 'Delete Access',
  create_by: 'Create Access',
  append_by: 'Append Access',
  allowed_by: 'Allowed Agents',
  allowed_domains: 'Allowed Domains',
  blocked_domains: 'Blocked Domains',
  allowed_extensions: 'Allowed Extensions',
  concurrency: 'Concurrency',
  version_column: 'Version Column',
  auto_stamp_actor: 'Auto-stamp Actor',
  row_policy: 'Row Policy',
  columns: 'Columns',
  initial_content: 'Initial Content',
  src: 'Source',
  title: 'Title',
  format: 'Format',
  prefix: 'Prefix',
  access_by: 'Access',
  mode: 'Mode',
  branch: 'Branch',
  description: 'Description',
  settings: 'Settings',
  handler: 'WorldHandler (L2)',
});

function humanKey(key) {
  if (PROPERTY_LABELS[key]) return PROPERTY_LABELS[key];
  const spaced = String(key).replace(/[_.-]+/g, ' ').trim();
  return spaced ? spaced.charAt(0).toUpperCase() + spaced.slice(1) : String(key);
}

function previewValue(value) {
  if (value === undefined) return 'Not set';
  if (value === null) return 'None';
  let text;
  if (typeof value === 'string') text = value;
  else if (typeof value === 'boolean') text = value ? 'True' : 'False';
  else text = JSON.stringify(value);
  text = String(text ?? '').replace(/\s+/g, ' ').trim();
  if (!text) return '""';
  return text.length > 160 ? text.slice(0, 157) + '…' : text;
}

function currentEffectiveConfig(draft, uploads) {
  try {
    const store = uploads instanceof Map ? uploads : new Map(Object.entries(uploads || {}));
    const manifest = buildManifest(draft, store);
    return isPlainObject(manifest?.config) ? manifest.config : {};
  } catch {
    return {};
  }
}

function sameValue(left, right) {
  return canonicalJson(left) === canonicalJson(right);
}

function pushConflict(conflicts, path, label, scope, incoming, current, exists) {
  if (incoming === null) {
    if (!exists) return;
    conflicts.push({
      path,
      label,
      scope,
      kind: 'delete',
      currentPreview: previewValue(current),
      incomingPreview: 'None (remove this entry)',
    });
    return;
  }
  if (!exists || sameValue(incoming, current)) return;
  conflicts.push({
    path,
    label,
    scope,
    kind: 'replace',
    currentPreview: previewValue(current),
    incomingPreview: previewValue(incoming),
  });
}

// Compare an entity map such as world.database.tables, world.files.items or
// world.workspaces at property granularity.  An entity that is absent from the
// current config is a pure addition; `null` on an existing entity deletes it.
function compareEntityMap(conflicts, basePath, incoming, current, labelFor, mapLabel = null) {
  if (incoming === null) {
    const exists = isPlainObject(current) && Object.keys(current).length > 0;
    pushConflict(conflicts, basePath, mapLabel || labelFor(''), 'ui', null, current, exists);
    return;
  }
  if (!isPlainObject(incoming)) return;
  const existing = isPlainObject(current) ? current : {};
  for (const [name, spec] of Object.entries(incoming)) {
    if (!Object.hasOwn(existing, name)) continue;
    const path = `${basePath}.${name}`;
    const currentSpec = existing[name];
    if (spec === null) {
      pushConflict(conflicts, path, labelFor(name), 'ui', null, currentSpec, true);
      continue;
    }
    if (!isPlainObject(spec)) continue;
    const currentEntity = isPlainObject(currentSpec) ? currentSpec : {};
    for (const [property, value] of Object.entries(spec)) {
      if (!Object.hasOwn(currentEntity, property)) continue;
      pushConflict(
        conflicts,
        `${path}.${property}`,
        `${labelFor(name)} · ${humanKey(property)}`,
        'ui',
        value,
        currentEntity[property],
        true,
      );
    }
  }
}

function compareDatabaseConflicts(conflicts, incoming, current) {
  if (incoming === null) {
    pushConflict(conflicts, 'world.database', 'Database', 'ui', null, current,
      isPlainObject(current) && Object.keys(current).length > 0);
    return;
  }
  if (!isPlainObject(incoming)) return;
  const database = isPlainObject(current) ? current : {};
  for (const [key, value] of Object.entries(incoming)) {
    if (key === 'tables') {
      compareEntityMap(conflicts, 'world.database.tables', value, database.tables, name => `Table "${name}"`, 'Tables');
      continue;
    }
    if (key === 'defaults') {
      compareEntityMap(conflicts, 'world.database.defaults', value, database.defaults, () => 'Database Defaults', 'Database Defaults');
      continue;
    }
    pushConflict(conflicts, `world.database.${key}`, humanKey(key), 'ui', value, database[key],
      Object.hasOwn(database, key));
  }
}

function compareFilesConflicts(conflicts, incoming, current) {
  if (incoming === null) {
    pushConflict(conflicts, 'world.files', 'Files', 'ui', null, current,
      isPlainObject(current) && Object.keys(current).length > 0);
    return;
  }
  if (!isPlainObject(incoming)) return;
  const files = isPlainObject(current) ? current : {};
  for (const [key, value] of Object.entries(incoming)) {
    if (key === 'items') {
      compareEntityMap(conflicts, 'world.files.items', value, files.items, name => `File "${name}"`, 'Files');
      continue;
    }
    if (key === 'collections') {
      compareEntityMap(conflicts, 'world.files.collections', value, files.collections, name => `Collection "${name}"`, 'Collections');
      continue;
    }
    pushConflict(conflicts, `world.files.${key}`, humanKey(key), 'ui', value, files[key], Object.hasOwn(files, key));
  }
}

function compareWorldConflicts(conflicts, overrides, current) {
  if (overrides === null) {
    pushConflict(conflicts, 'world', 'World', 'ui', null, current,
      isPlainObject(current) && Object.keys(current).length > 0);
    return;
  }
  if (!isPlainObject(overrides)) return;
  const world = isPlainObject(current) ? current : {};
  for (const [key, value] of Object.entries(overrides)) {
    // The L2 handler is compared as source text below, not as config JSON.
    if (key === 'handler') continue;
    if (key === 'database') { compareDatabaseConflicts(conflicts, value, world.database); continue; }
    if (key === 'files') { compareFilesConflicts(conflicts, value, world.files); continue; }
    if (key === 'workspaces' || key === 'mounts') {
      const label = key === 'workspaces' ? 'Workspace' : 'Mount';
      const mapLabel = key === 'workspaces' ? 'Workspaces' : 'Mounts';
      compareEntityMap(conflicts, `world.${key}`, value, world[key], name => `${label} "${name}"`, mapLabel);
      continue;
    }
    const label = key === 'description' ? 'World Description' : humanKey(key);
    pushConflict(conflicts, `world.${key}`, label, 'ui', value, world[key], Object.hasOwn(world, key));
  }
}

function currentHandlerClass(draft, source) {
  const summary = draft.customCode?.handler_summary || draft.presetCode?.summary;
  if (summary && typeof summary.class_name === 'string' && summary.class_name) return summary.class_name;
  if (draft.customCode?.handler_class) return draft.customCode.handler_class;
  try {
    return parseCustomCode(source).handler_class || 'WorldHandler';
  } catch {
    return 'WorldHandler';
  }
}

function compareHandlerConflict(conflicts, draft, parsed, source) {
  const currentSource = activeHandlerSource(draft);
  if (!currentSource.trim()) return; // A new handler is a pure addition.
  const currentClass = currentHandlerClass(draft, currentSource);
  if (!parsed.has_handler) {
    conflicts.push({
      path: 'world.handler',
      label: 'WorldHandler (L2)',
      scope: 'code',
      kind: 'delete',
      currentPreview: currentClass,
      incomingPreview: 'Removed (pure L1)',
    });
    return;
  }
  const currentClean = stripOverridesFromPython(currentSource).trim();
  const incomingClean = stripOverridesFromPython(String(source || '')).trim();
  if (currentClean === incomingClean) return;
  conflicts.push({
    path: 'world.handler',
    label: 'WorldHandler (L2)',
    scope: 'code',
    kind: 'replace',
    currentPreview: currentClass,
    incomingPreview: parsed.handler_class || 'WorldHandler',
  });
}

export function detectCustomCodeConflicts(draft, uploads = new Map(), parsed = null, source = '') {
  const conflicts = [];
  if (!draft || typeof draft !== 'object' || !isPlainObject(parsed)) return conflicts;
  const overrides = isPlainObject(parsed.overrides) ? parsed.overrides : {};
  const current = currentEffectiveConfig(draft, uploads);
  for (const [key, label] of Object.entries(TOP_LEVEL_CONFLICT_LABELS)) {
    if (!Object.hasOwn(overrides, key)) continue;
    pushConflict(conflicts, key, label, 'ui', overrides[key], current[key], Object.hasOwn(current, key));
  }
  if (Object.hasOwn(overrides, 'world')) {
    compareWorldConflicts(conflicts, overrides.world, current.world);
  }
  compareHandlerConflict(conflicts, draft, parsed, source);
  return conflicts;
}

// ---------------------------------------------------------------------------
// Current-state Custom Code download
//
// The downloaded file always represents the scenario as it is edited right
// now: the complete non-UI OVERRIDES dict across every step, plus the full
// existing WorldHandler source when one is active (loaded Scenario/Case or a
// previously uploaded file).  It round-trips through parseCustomCode() here and
// maslab.scenario.escape_hatch.parse_escape_hatch() in Python.
// ---------------------------------------------------------------------------

const RESIDUAL_KEY_ORDER = ['world', 'task_machine', 'task_templates', 'tasks', 'events'];

const OVERRIDES_HEADER = [
  '# Settings not expressible via the builder UI controls.  The builder hydrates',
  '# every UI-expressible L1 field (briefing, agents, database permissions and',
  '# locking, file access, workspaces, mounts, channels, plain tasks and timed',
  '# events) into the editable controls, so only the rules below travel here.',
  '# Each key written here wins over the UI value on conflict.',
];

function activeHandlerSource(draft) {
  if (!draft || typeof draft !== 'object') return '';
  if (draft.customCode) {
    return draft.customCode.has_handler && typeof draft.customCode.source === 'string'
      ? draft.customCode.source
      : '';
  }
  const source = draft.presetCode?.source;
  return typeof source === 'string' ? source : '';
}

function residualForDownload(draft) {
  const residual = residualForDraft(draft);
  const ordered = {};
  for (const key of RESIDUAL_KEY_ORDER) {
    if (Object.hasOwn(residual, key)) ordered[key] = residual[key];
  }
  return ordered;
}

function pythonString(value) {
  // JSON string escapes are valid Python string escapes (True/False/None are
  // formatted by pythonLiteral before this helper is reached).
  return JSON.stringify(String(value));
}

function pythonLiteral(value, depth = 0) {
  if (value === null || value === undefined) return 'None';
  if (value === true) return 'True';
  if (value === false) return 'False';
  if (typeof value === 'number') {
    if (!Number.isFinite(value)) throw new Error('OVERRIDES cannot contain a non-finite number.');
    return Number.isInteger(value) ? String(value) : String(value);
  }
  if (typeof value === 'string') return pythonString(value);
  if (Array.isArray(value)) {
    if (!value.length) return '[]';
    const pad = '    '.repeat(depth + 1);
    const close = '    '.repeat(depth);
    return '[\n' + value.map(item => pad + pythonLiteral(item, depth + 1) + ',').join('\n') + '\n' + close + ']';
  }
  if (isPlainObject(value)) {
    const entries = Object.entries(value);
    if (!entries.length) return '{}';
    const pad = '    '.repeat(depth + 1);
    const close = '    '.repeat(depth);
    return '{\n' + entries.map(([key, item]) => pad + pythonString(key) + ': ' + pythonLiteral(item, depth + 1) + ',').join('\n') + '\n' + close + '}';
  }
  throw new Error(`OVERRIDES cannot contain a ${typeof value} value.`);
}

function overridesBlock(residual) {
  const body = pythonLiteral(residual, 0);
  const lines = [...OVERRIDES_HEADER, 'OVERRIDES = ' + body.split('\n')[0]];
  if (body.includes('\n')) lines.push(...body.split('\n').slice(1));
  return lines.join('\n') + '\n';
}

// Index right after a leading module docstring and any `from __future__`
// imports, so an inserted OVERRIDES block never splits the header and keeps
// every existing import, helper class and WorldHandler subclass intact.
function moduleInsertionIndex(source) {
  let index = 0;
  const length = source.length;
  // Shebang and encoding declaration.
  if (source.startsWith('#!')) {
    const newline = source.indexOf('\n');
    index = newline < 0 ? length : newline + 1;
  }
  const encoding = /^[ \t\f]*#.*coding[:=][ \t]*[-\w.]+/.exec(source.slice(index));
  if (encoding) {
    const newline = source.indexOf('\n', index);
    index = newline < 0 ? length : newline + 1;
  }
  // Module docstring.
  const doc = /^[ \t\r\n]*([rRuUbB]{0,2})("""|''')/.exec(source.slice(index));
  if (doc) {
    const start = index + doc.index;
    const quote = doc[2];
    const open = start + doc[0].length - doc[2].length;
    const close = source.indexOf(quote, open + 3);
    if (close >= 0) {
      index = close + 3;
      const newline = source.indexOf('\n', index);
      index = newline < 0 ? length : newline + 1;
    }
  }
  // Blank lines, comments and `from __future__` imports.
  while (index < length) {
    const rest = source.slice(index);
    const blank = /^[ \t\f]*(?:\r?\n|$)/.exec(rest);
    if (blank) {
      index += blank[0].length;
      continue;
    }
    const comment = /^[ \t\f]*#.*(?:\r?\n|$)/.exec(rest);
    if (comment) {
      index += comment[0].length;
      continue;
    }
    const future = /^[ \t\f]*from[ \t]+__future__[ \t]+import\b/.exec(rest);
    if (!future) break;
    let cursor = index + future[0].length;
    let depth = 0;
    while (cursor < length) {
      const char = source[cursor];
      if (char === '(') depth += 1;
      else if (char === ')') depth -= 1;
      else if (char === '\n' && depth <= 0) {
        cursor += 1;
        break;
      }
      cursor += 1;
    }
    index = cursor;
  }
  return index;
}

export function buildCurrentCustomCodePy(draft, uploads = new Map()) {
  void uploads;
  const residual = residualForDownload(draft || {});
  const block = overridesBlock(residual);
  const handlerSource = activeHandlerSource(draft);
  // Start from a clean L2 source: an old OVERRIDES dict is stripped first so
  // repeated download -> edit -> upload cycles synthesize exactly one fresh
  // block instead of stacking duplicate assignments.  A L1-only draft starts
  // from the documented template, whose OVERRIDES block is replaced in place.
  const base = handlerSource.trim()
    ? stripOverridesFromPython(handlerSource)
    : renderCustomCodeTemplate(draft?.title || 'Scenario');
  return replaceOverridesBlock(base, block);
}

function replaceOverridesBlock(source, block) {
  const scan = scanSource(source);
  if (scan.assigned && scan.overrideEnd > scan.overrideStart) {
    return source.slice(0, scan.overrideStart) + block + source.slice(scan.overrideEnd);
  }
  const at = moduleInsertionIndex(source);
  const before = source.slice(0, at);
  const after = source.slice(at);
  const head = before.length && !before.endsWith('\n') ? before + '\n' : before;
  const tail = after.replace(/^[ \t\r]*\n/, '').replace(/^\n+/, '');
  const separatorBefore = head && !head.endsWith('\n\n') ? '\n' : '';
  return head + separatorBefore + block + (tail ? '\n' + tail : '');
}
