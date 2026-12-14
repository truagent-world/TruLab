// JSON-only "Defined in Code" panels for the TruAgent builder.
//
// Hydration writes every UI-expressible L1 setting into the editable controls
// on the five steps.  What remains here is only the configuration the controls
// cannot express: row policies and column rules, extra file keys, workspace
// topology, a custom task machine, template tasks, world/task-triggered events
// and the structured WorldHandler contract.  The panel never shows Python
// source; the downloadable Custom Code file is the editing surface for that.
//
// Every function is pure: given a draft, a step index and the current uploads it
// returns a JSON-serialisable payload or an HTML string, so the contract can be
// asserted directly in Node tests without a DOM.

import {
  cleanHandlerSummary,
  handlerSummaryForDraft,
  hasResidualContent,
  residualForDraft,
} from './residual.mjs';

const esc = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[char]));

const TASK_KEYS = ['task_machine', 'task_templates', 'tasks', 'events'];

// ---------------------------------------------------------------------------
// Public API
// ---------------------------------------------------------------------------

// Pure per-step residual JSON.  Step 01 (Scenario) and Step 02 (Agents) are
// always null because briefing and agents are fully editable in the UI.  Step
// 03 returns non-UI world rules plus the structured handler summary; Step 04
// returns the non-UI workflow/task/event config.  A step with nothing to show
// returns null so the panel is not rendered at all.
export function definedInCodeForStep(draft, step, uploads = new Map()) {
  void uploads;
  if (!draft || typeof draft !== 'object') return null;
  if (step === 2) return worldPayload(draft);
  if (step === 3) return tasksPayload(draft);
  return null;
}

export function renderCodePanel(draft, step, uploads = new Map()) {
  const payload = definedInCodeForStep(draft, step, uploads);
  if (!payload) return '';
  const keys = Object.keys(payload);
  const handler = payload.handler;
  const label = handler && handler.class_name ? handler.class_name : keys.join(', ');
  const edited = Boolean(draft?.customCode);
  const badge = edited
    ? '<span class="code-badge from-code">From Code</span>'
    : '<span class="code-badge preset">Preset</span>';
  if (step === 3) {
    return `<div class="block-head"><h3>Defined in Code · JSON (${esc(label)})</h3>${badge}</div>
      <pre class="code-json">${esc(JSON.stringify(payload, null, 2))}</pre>`;
  }
  return `<details class="code-defined-panel"><summary><span class="code-defined-heading">Defined in Code · JSON (${esc(label)})</span><span class="code-badges">${badge}</span></summary><div class="code-defined-body"><p class="code-defined-help">To edit these rules, select Code and download the Python file.</p><pre class="code-json">${esc(JSON.stringify(payload, null, 2))}</pre></div></details>`;
}

// Kept for callers that only need the structured handler summary.
export function activeHandler(draft) {
  const summary = cleanHandlerSummary(handlerSummaryForDraft(draft));
  if (!summary) return null;
  return {summary, origin: draft?.customCode ? 'code' : 'preset'};
}

export function customOverrides(draft) {
  const residual = draft?.customCode?.residualOverrides
    || draft?.customCode?.overrides
    || {};
  return residual && typeof residual === 'object' && !Array.isArray(residual) ? residual : {};
}

export function hasOverride(draft, key) {
  return Object.hasOwn(customOverrides(draft), key);
}

// ---------------------------------------------------------------------------
// Payload builders
// ---------------------------------------------------------------------------

function worldPayload(draft) {
  const residual = residualForDraft(draft);
  const payload = {};
  if (hasResidualContent(residual.world)) payload.world = residual.world;
  const handler = cleanHandlerSummary(handlerSummaryForDraft(draft));
  if (handler) payload.handler = handler;
  return Object.keys(payload).length ? payload : null;
}

function tasksPayload(draft) {
  const residual = residualForDraft(draft);
  const payload = {};
  for (const key of TASK_KEYS) {
    if (!Object.hasOwn(residual, key)) continue;
    const value = residual[key];
    if (value === null || value === undefined) continue;
    if (typeof value === 'object' && !Array.isArray(value) && Object.keys(value).length === 0) continue;
    if (Array.isArray(value) && value.length === 0) continue;
    payload[key] = value;
  }
  return Object.keys(payload).length ? payload : null;
}
