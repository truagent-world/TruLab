import {displayAgentName} from './agent-labels.mjs';
import {pageHelp} from './page-help.mjs';
import {runPanel, mountRun} from './run.mjs';
import {draftFromBundle, commitCustomCodeMerge} from './bundle.mjs';
import {buildCurrentCustomCodePy, clearCustomCode, renderCustomCodeTemplate, parseCustomCode, detectCustomCodeConflicts} from './custom-code.mjs';
import {renderCodePanel} from './code-view.mjs';
import {
  uid, emptyDraft, validate, buildManifest, buildPackageBytes, bytesToBase64, unzipEntries,
  allAgents, noAgents, selectors, eventTasks, isAgentEvent, agentName, taskAssignmentLabel,
  showTaskGallery, taskCards, selectTask, presetManifestEligible, saveTargetModes, caseParent, pruneCustomCodeResidual, quickStartCatalog,
} from './model.mjs';

const $ = selector => document.querySelector(selector);
const esc = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[char]));
const labels = ['Scenario', 'Agents', 'World', 'Tasks', 'Run'];
const stepActions = [
  ['Configure Agents', 'Configure World', 'Configure Tasks', 'Review and Run'],
  ['Configure World', 'Configure Tasks', 'Review and Run'],
  ['Configure Tasks', 'Review and Run'],
  ['Review and Run'],
];
const wakeLabels = {all: 'All messages', mention_only: 'Mentions only', none: 'Never wake'};
const modeLabels = {readonly: 'Read-only', shared: 'Shared Writable', isolated: 'Isolated Copy', git: 'Git Branch & Merge'};
const adhocLabels = {off: 'Disabled', shared_peers: 'Shared Peers Only', any: 'Any Agent'};

let draft = emptyDraft();
let uploads = new Map();
let presetAssets = new Map();
let catalog = true;
let step = 0;
let editing = null;
let toastTimer;
let backendLive = null;
// Dynamic catalog: null means the /api/scenarios service is unavailable and
// the packaged Open Library card is shown so a static preview still works.
let catalogScenarios = null;
let catalogQuery = '';
let expandedScenario = null;
const collapsedMatches = new Set();
let saveNotice = '';
let saveWarnings = [];
let saving = false;
let runApi = null;

// ---------------------------------------------------------------------------
// Custom Code state synchronization
//
// Uploading a .py file is async (file.text + /api/custom-code/parse), so a
// stale response must never overwrite a draft the user changed meanwhile.
// draftRevision increments on every draft mutation; uploadRequestId
// invalidates every in-flight upload on a new upload, clear, load or reset.
// customCodeBusy and pendingCustomCodeMerge block Save/Run/Export until the
// parse finishes or the conflict confirmation is resolved.
// ---------------------------------------------------------------------------
const CUSTOM_CODE_BUSY_MESSAGE = 'Finish or cancel the pending Custom Code update first.';
let draftRevision = 0;
let uploadRequestId = 0;
let customCodeBusy = false;
let pendingCustomCodeMerge = null;

function bumpDraftRevision() {
  draftRevision += 1;
}

function customCodeUpdatePending() {
  return customCodeBusy || pendingCustomCodeMerge !== null;
}

function guardCustomCodeSync() {
  if (!customCodeUpdatePending()) return true;
  toast(CUSTOM_CODE_BUSY_MESSAGE);
  return false;
}

function resetCustomCodeState() {
  uploadRequestId += 1;
  customCodeBusy = false;
  pendingCustomCodeMerge = null;
  const dialog = $('#merge-confirm-dialog');
  if (dialog && dialog.open) dialog.close();
}

const SLUG_PATTERN = /^[a-z][a-z0-9_-]{0,39}$/;
const slugFromTitle = value => {
  const slug = String(value || '').toLowerCase().replace(/[^a-z0-9_-]+/g, '_').replace(/^[^a-z]+/, '').slice(0, 40);
  return slug || 'scenario';
};
function renderScenarioPath() {
  const path = $('#scenario-path');
  const origin = draft.origin;
  const parent = origin && catalogScenarios?.find(item => item.name === origin.scenario);
  const name = parent ? catalogName(parent) : draft.preset ? 'Open Library' : origin?.scenario || draft.title.trim() || 'Custom scenario';
  const label = origin?.kind === 'case' ? `${name} / ${origin.case}` : name;
  path.hidden = catalog;
  path.textContent = path.title = catalog ? '' : label;
  $('.header-label button').disabled = catalog;
  $('header > [data-action="catalog"]').hidden = catalog;
}
const draftHasHandler = () => !presetManifestEligible(draft) && Boolean(draft.customCode?.has_handler
  || (!draft.customCode && draft.baseManifest?.config?.world?.handler));

// Editing any world control on a loaded Scenario/Case means the run can no
// longer submit the installed manifest verbatim; it must ship a package.
const WORLD_KINDS = new Set(['tables', 'fileCollections', 'workspaces', 'mounts', 'files', 'database']);
function markWorldCustomized(kind) {
  if (kind === undefined || WORLD_KINDS.has(kind)) draft.worldCustomized = true;
}

const action = (name, label, cls = '') => `<button type="button" data-action="${name}" class="${cls}">${label}</button>`;
const editButtons = (kind, id, extra = '') => `<div class="card-actions"><button type="button" data-edit="${kind}" data-id="${esc(id)}">Edit</button>${extra}<button type="button" class="danger" data-delete="${kind}" data-id="${esc(id)}">Remove</button></div>`;

function toast(text) {
  if ($('#editor')?.open) {
    $('#editor-error').textContent = text;
    $('#editor-error').hidden = false;
    return;
  }
  $('#toast').textContent = text;
  $('#toast').hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $('#toast').hidden = true; }, 5000);
}

function download(blob, name) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

const footer = `<div class="footer"><div id="navigation"></div></div>`;

// ---------------------------------------------------------------------------
// Render
// ---------------------------------------------------------------------------

function render() {
  $('#steps').hidden = catalog;
  renderScenarioPath();
  $('#panel').classList.toggle('catalog-view', catalog);
  const oldFooter = $('.footer');
  if (!oldFooter) $('.layout > div').insertAdjacentHTML('beforeend', footer);
  const footerNode = $('.footer');
  footerNode.hidden = catalog || step === 4;
  if (catalog) {
    renderCatalog();
    return;
  }
  $('#steps').innerHTML = labels.map((label, index) => `<button type="button" data-step="${index}" ${index === step ? 'aria-current="step"' : ''}><span class="step-number">0${index + 1}</span><span class="step-label">${label}</span></button>`).join('');
  const code = renderCodePanel(draft, step, uploads);
  const content = step === 3 ? tasksPage(code) : [scenePage, agentsPage, worldPage, null, reviewPage][step]() + code;
  $('#panel').innerHTML = `<div class="section-head step-heading"><h1>${labels[step]}</h1>${renderPageTools()}</div>`
    + content;
  $('#navigation').innerHTML = footerNode.hidden ? '' : navigation();
  if (step === 4) {
    const errors = validate(draft, uploads);
    runApi = mountRun(runPayload, draftHasHandler, () => draft.scenarioRef);
    if (errors.length) toast(errors[0].message);
  } else {
    runApi = null;
  }
}

function renderPageTools() {
  return `<div class="page-tools">
    <div class="code-entry">
      <button type="button" class="custom-code-btn" data-action="custom-code" aria-haspopup="dialog" aria-controls="custom-code-dialog" aria-describedby="code-tip">
        <svg class="wrench-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/>
        </svg>
        Code
      </button>
      <span id="code-tip" role="tooltip">Customize your scenario with Python.</span>
    </div>
    <button type="button" class="help-trigger" data-action="help" aria-label="${esc(labels[step])} field help" aria-haspopup="dialog">?</button>
  </div>`;
}

const catalogName = scenario => scenario.displayName || scenario.title || scenario.name;

function catalogResults() {
  const query = catalogQuery.trim().toLowerCase();
  const matches = values => !query || values.some(value => String(value || '').toLowerCase().includes(query));
  const caseMatches = entry => matches([entry.name, entry.title, entry.description]);
  const cards = [];
  for (const scenario of catalogScenarios) {
    const caseHit = Boolean(query) && (scenario.cases || []).some(caseMatches);
    if (caseHit || matches([catalogName(scenario), scenario.name, scenario.title, scenario.description])) {
      cards.push(scenarioCard(scenario, caseHit));
    }
  }
  return cards.join('') || `<div class="empty">No matches for “${esc(catalogQuery)}”.</div>`;
}

function renderCatalog() {
  $('#panel').innerHTML = `<div class="section-head catalog-heading">
    <h1>Choose a scenario</h1>
    <button type="button" class="primary" data-action="blank">Create Custom Scenario</button>
  </div>
  ${catalogScenarios ? `<input id="catalog-search" type="search" data-catalog-search autocomplete="off" aria-label="Search scenarios and cases" placeholder="Search scenarios and cases" value="${esc(catalogQuery)}">` : ''}
  <div class="scenario-catalog">${catalogScenarios ? catalogResults() : `
    <button type="button" class="catalog-main" data-action="open-library"><strong>Open Library</strong>${openCue}</button>
    <p class="catalog-offline" role="status">Offline preview. Start the local server to save or run scenarios.</p>`}</div>
  ${draft.title ? `<button type="button" class="text-button resume" data-action="resume">Resume ${esc(draft.title)}</button>` : ''}`;
}

const openCue = '<span class="catalog-open" aria-hidden="true">Open</span>';

function scenarioCard(scenario, caseHit) {
  const cases = Array.isArray(scenario.cases) ? scenario.cases : [];
  const expanded = expandedScenario === scenario.name || (caseHit && !collapsedMatches.has(scenario.name));
  const name = esc(scenario.name);
  const count = (n, label) => `${Number(n) || 0} ${label}${Number(n) === 1 ? '' : 's'}`;
  const caseRows = cases.map(entry => `<li><button type="button" class="case-row" data-action="open-case" data-scenario="${name}" data-case="${esc(entry.name)}">
    <strong>${esc(entry.title || entry.name)}</strong>${entry.title && entry.title !== entry.name ? `<span>${esc(entry.name)}</span>` : ''}
  </button></li>`).join('');
  return `<article class="scenario-card">
    <div class="catalog-row">
      <button type="button" class="catalog-main" data-action="open-scenario" data-scenario="${name}">
        <strong>${esc(catalogName(scenario))}</strong>
        <span class="catalog-counts">${count(scenario.agents_count, 'agent')} · ${count(scenario.tasks_count, 'initial task')}</span>
        ${openCue}
      </button>
      ${cases.length ? `<button type="button" class="catalog-case-count" data-action="toggle-cases" data-scenario="${name}" aria-expanded="${expanded}">${count(cases.length, 'case')}</button>` : ''}
    </div>
    ${cases.length && expanded ? `<div class="cases-panel"><ul class="case-list" aria-label="Cases">${caseRows}</ul></div>` : ''}
  </article>`;
}

async function refreshCatalog() {
  try {
    const response = await fetch('/api/scenarios', {headers: {Accept: 'application/json'}});
    const type = response.headers.get('content-type') || '';
    if (!response.ok || !type.includes('json')) throw new Error('offline');
    const data = await response.json();
    if (!data || !Array.isArray(data.scenarios)) throw new Error('offline');
    catalogScenarios = quickStartCatalog(data.scenarios);
  } catch {
    catalogScenarios = null;
  }
  return catalogScenarios;
}

function encodePath(path) {
  return String(path || '').split('/').map(encodeURIComponent).join('/');
}

async function readJson(response) {
  const text = await response.text();
  let data;
  try {
    data = JSON.parse(text);
  } catch {
    throw new Error('The scenario service returned no JSON. Start the backend with python3 -m trulab.web and open this page from it.');
  }
  if (!response.ok) throw new Error(data.error || 'The request failed.');
  return data;
}

async function fetchBundleAssets(base, paths) {
  const entries = await Promise.all(paths.map(async path => {
    const response = await fetch(base + '/files/' + encodePath(path));
    if (!response.ok) throw new Error(`The scenario file ${path} could not be read.`);
    return [path, new Uint8Array(await response.arrayBuffer())];
  }));
  return new Map(entries);
}

function applyBundle(bundle, assets, initialStep = 0) {
  const nextUploads = new Map();
  draft = draftFromBundle(bundle, assets, nextUploads);
  uploads = nextUploads;
  presetAssets = assets;
  saveNotice = '';
  saveWarnings = [];
  catalog = false;
  step = initialStep;
  resetCustomCodeState();
  bumpDraftRevision();
  render();
  window.scrollTo(0, 0);
}

async function openScenario(scenarioName, button, caseName = null, initialStep = 0) {
  if (draft.title && !confirm('Opening a Scenario or Case replaces the current draft. Continue?')) return;
  if (button) button.disabled = true;
  try {
    const base = caseName
      ? `/api/scenarios/${encodeURIComponent(scenarioName)}/cases/${encodeURIComponent(caseName)}`
      : `/api/scenarios/${encodeURIComponent(scenarioName)}`;
    const bundle = await readJson(await fetch(base));
    if (!bundle || !bundle.manifest) throw new Error('The Scenario or Case bundle is empty.');
    const assets = await fetchBundleAssets(base, Array.isArray(bundle.files) ? bundle.files : []);
    applyBundle(bundle, assets, initialStep);
    expandedScenario = caseName ? scenarioName : null;
  } catch (error) {
    toast(error.message);
  } finally {
    if (button) button.disabled = false;
  }
}

async function openLibraryFallback(button) {
  if (draft.title && !confirm('Opening the example replaces the current draft. Continue?')) return;
  if (button) button.disabled = true;
  try {
    const response = await fetch('builder/presets/openlibrary/manifest.json');
    if (!response.ok) throw new Error('The example preset could not be loaded.');
    const preset = await response.json();
    const files = Array.isArray(preset.files) ? preset.files : [];
    const entries = await Promise.all(files.map(async path => {
      const fileResponse = await fetch('builder/presets/openlibrary/' + encodePath(path));
      if (!fileResponse.ok) throw new Error('A preset scenario file could not be read.');
      return [path, new Uint8Array(await fileResponse.arrayBuffer())];
    }));
    applyBundle({
      kind: 'scenario',
      scenario: 'openlibrary_sampled',
      case: null,
      ref: 'openlibrary_sampled',
      manifest: preset.manifest,
      files,
      handler_summary: preset.handler_summary ?? null,
    }, new Map(entries));
  } catch (error) {
    toast(error.message);
  } finally {
    if (button) button.disabled = false;
  }
}

function showSaveError(message) {
  const box = $('#save-error');
  if (!box) return;
  box.textContent = message;
  box.hidden = false;
}

function populateSaveParents() {
  const select = $('#save-parent');
  if (!select) return;
  const names = new Map((catalogScenarios || []).map(item => [item.name, item.displayName || item.name]));
  const current = draft.origin?.kind === 'scenario' ? draft.origin.scenario : '';
  if (current && !names.has(current)) names.set(current, current);
  select.innerHTML = '<option value="">Choose a parent Scenario</option>' + Array.from(names, ([name, label]) => `<option value="${esc(name)}" ${name === current ? 'selected' : ''}>${esc(label)}</option>`).join('');
}

function setSaveMode(mode) {
  const caseOrigin = saveTargetModes(draft).length === 1;
  const caseMode = caseOrigin || mode === 'case';
  const scenarioField = $('#save-scenario-field');
  const caseField = $('#save-case-field');
  const parentField = $('#save-parent-field');
  const parentLocked = $('#save-parent-locked');
  const caseLock = $('#save-case-lock');
  if (scenarioField) scenarioField.hidden = caseMode;
  if (caseField) caseField.hidden = !caseMode;
  if (parentField) parentField.hidden = caseOrigin || !caseMode;
  if (parentLocked) parentLocked.hidden = !caseOrigin;
  if (caseLock) caseLock.hidden = !caseOrigin;
  for (const radio of document.querySelectorAll('input[name="save-mode"]')) radio.checked = radio.value === (caseMode ? 'case' : 'scenario');
  const submit = $('#save-submit');
  if (submit) submit.textContent = caseMode ? 'Save Case' : 'Save Scenario';
}

async function openSaveDialog() {
  if (!guardCustomCodeSync()) return;
  if (saving) return;
  const caseOrigin = saveTargetModes(draft).length === 1;
  $('#save-dialog-title').textContent = caseOrigin ? 'Save Case' : 'Save Scenario or Case';
  $('#save-error').hidden = true;
  $('#save-error').textContent = '';
  if (catalogScenarios === null) await refreshCatalog();
  populateSaveParents();
  const modeField = $('#save-mode');
  if (modeField) modeField.hidden = caseOrigin;
  $('#save-scenario-name').value = draft.origin?.kind === 'scenario' ? draft.origin.scenario : slugFromTitle(draft.title);
  $('#save-case-name').value = caseOrigin ? draft.origin.case : slugFromTitle(draft.title);
  $('#save-parent-label').textContent = caseParent(draft) || '';
  setSaveMode(caseOrigin ? 'case' : 'scenario');
  $('#save-dialog').showModal();
  const scenarioInput = $('#save-scenario-name');
  if (scenarioInput && !caseOrigin) {
    scenarioInput.focus();
    scenarioInput.select();
  }
}

// A Case, and a user-saved copy of the Open Library Scenario, is edited from
// its own package.  After a successful save the effective manifest becomes the
// new base, so scenario-declared rules (task machine, templates, events,
// handler) round-trip unchanged and the Open Library task gallery only ever
// appears for the packaged openlibrary_sampled Scenario.
function adoptSavedManifest(manifest, handlerSummary, assets) {
  const rebuiltUploads = new Map();
  const rebuilt = draftFromBundle({
    kind: 'case',
    scenario: draft.origin?.scenario,
    case: draft.origin?.case,
    ref: draft.scenarioRef,
    manifest,
    files: [],
    handler_summary: handlerSummary || null,
  }, assets, rebuiltUploads);
  draft.baseManifest = structuredClone(manifest);
  draft.tasks = rebuilt.tasks;
  draft.libraryTasks = rebuilt.libraryTasks;
  delete draft.galleryTasks;
  draft.sourceTasks = rebuilt.sourceTasks;
  draft.codeTasks = rebuilt.codeTasks;
  draft.events = rebuilt.events;
  draft.codeEvents = rebuilt.codeEvents;
  draft.presetCode = rebuilt.presetCode;
  draft.files = rebuilt.files;
  draft.fileCollections = rebuilt.fileCollections;
  draft.workspaces = rebuilt.workspaces;
  draft.mounts = rebuilt.mounts;
  draft.database = rebuilt.database;
  uploads = rebuiltUploads;
  presetAssets = assets;
  if (draft.presetCode && !draft.presetCode.source && draft.customCode?.source) {
    draft.presetCode.source = draft.customCode.source;
  }
  draft.customCode = null;
  draft.customCodeEdited = false;
  draft.preset = null;
  resetCustomCodeState();
  bumpDraftRevision();
}

function applySavedTarget(data, mode, scenarioName, caseName) {
  if (data.kind === 'case' || mode === 'case') {
    if (!draft.baseManifest && draft.preset) draft.baseManifest = structuredClone(draft.preset);
    draft.preset = null;
    const parent = data.scenario || scenarioName;
    const name = data.name || caseName;
    draft.origin = {kind: 'case', scenario: parent, case: name};
    draft.scenarioRef = data.ref || `${parent}/${name}`;
  } else {
    draft.origin = {kind: 'scenario', scenario: data.name || scenarioName, case: null};
    draft.scenarioRef = data.ref || scenarioName;
  }
  saveWarnings = Array.isArray(data.warnings) ? data.warnings : [];
  saveNotice = `Saved ${draft.scenarioRef}` + (saveWarnings.length
    ? ` (Warning: ${saveWarnings.map(warning => warning.message).filter(Boolean).join(' ')})`
    : '');
}

async function saveScenarioOrCase(event) {
  event.preventDefault();
  if (!guardCustomCodeSync()) return;
  if (saving) return;
  const submit = $('#save-submit');
  const caseOrigin = saveTargetModes(draft).length === 1;
  const mode = caseOrigin ? 'case' : (document.querySelector('input[name="save-mode"]:checked')?.value || 'scenario');
  const scenarioName = (mode === 'case' ? (caseParent(draft) || $('#save-parent').value) : $('#save-scenario-name').value).trim();
  const caseName = mode === 'case' ? $('#save-case-name').value.trim() : '';

  const problems = validate(draft, uploads);
  if (problems.length) {
    showSaveError(problems[0].message);
    return;
  }
  if (mode === 'case' && !scenarioName) {
    showSaveError('Choose the Parent Scenario for this Case.');
    return;
  }
  if (!SLUG_PATTERN.test(scenarioName)) {
    showSaveError('Scenario Name must start with a lowercase letter and use 1-40 lowercase letters, digits, underscores or hyphens.');
    return;
  }
  if (mode === 'case' && !SLUG_PATTERN.test(caseName)) {
    showSaveError('Case Name must start with a lowercase letter and use 1-40 lowercase letters, digits, underscores or hyphens.');
    return;
  }

  saving = true;
  if (submit) {
    submit.disabled = true;
    submit.textContent = 'Saving...';
  }
  try {
    const builtManifest = buildManifest(draft, uploads);
    const handlerSummary = draft.customCode?.handler_summary || draft.presetCode?.summary || null;
    const bytes = await buildPackageBytes(draft, uploads, presetAssets);
    // The saved ZIP is the authority for the adopted draft: taking its entries
    // instead of merging over presetAssets keeps a deleted managed file deleted
    // when the saved copy is reloaded.
    const packageAssets = (mode === 'case' || draft.preset) ? new Map(unzipEntries(bytes)) : new Map(presetAssets);
    const response = await fetch('/api/scenarios/save', {
      method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-Quickstart-Request': '1'},
      body: JSON.stringify({
        target_kind: mode,
        scenario_name: scenarioName,
        case_name: mode === 'case' ? caseName : null,
        editing_origin: draft.origin,
        package_zip_base64: bytesToBase64(bytes),
      }),
    });
    const text = await response.text();
    let data = {};
    try {
      data = JSON.parse(text);
    } catch {
      data = {};
    }
    if (response.status === 409) {
      showSaveError(`${data.error || 'A Scenario or Case with this name already exists.'} Choose another name, or open the existing entry from the catalog and save updates to it.`);
      return;
    }
    if (!response.ok) {
      showSaveError(data.error || 'The Scenario or Case could not be saved.');
      return;
    }
    applySavedTarget(data, mode, scenarioName, caseName);
    // Only the packaged openlibrary_sampled Scenario keeps the preset flag and
    // its task gallery.  A Case, or a user-saved copy under a new name, becomes
    // a normal scenario package with its effective manifest as the new base.
    if (mode === 'case' || (draft.preset && draft.scenarioRef !== 'openlibrary_sampled')) {
      adoptSavedManifest(builtManifest, handlerSummary, packageAssets);
    }
    $('#save-dialog').close();
    await refreshCatalog();
    render();
    toast(`Saved ${draft.scenarioRef}.`);
    if (runApi) await runApi.refresh();
  } catch (error) {
    showSaveError(error.message);
  } finally {
    saving = false;
    if (submit) {
      submit.disabled = false;
      submit.textContent = mode === 'case' ? 'Save Case' : 'Save Scenario';
    }
  }
}

function navigation() {
  const back = step === 0 ? action('catalog', 'Back to Scenarios') : action('back', 'Back to ' + labels[step - 1]);
  return back + action('next', stepActions[step][0], 'primary');
}

// ---------------------------------------------------------------------------
// Step 1: Scenario
// ---------------------------------------------------------------------------

function scenePage() {
  return `<label class="field"><span>Scenario Title<b class="required">*</b></span><input data-root="title" value="${esc(draft.title)}" autocomplete="off" placeholder="For example: Release Review Board"></label>
  <label class="field"><span>Shared Briefing<b class="required">*</b></span><textarea data-root="briefing" class="briefing" placeholder="State the common goal, the evidence rules, the working norms and the finish line.">${esc(draft.briefing)}</textarea></label>`;
}

// ---------------------------------------------------------------------------
// Step 2: Agents
// ---------------------------------------------------------------------------

const agentLabel = name => displayAgentName(draft.origin?.scenario, name);

// Keep the full scenario instructions in the editor and in the runtime payload.
const roleSummaries = new Map([
  ['openlibrary_sampled', new Map([
    ['Contributor', 'Reviews reader reports and corrects catalog entries.'],
    ['LIT', 'Checks for duplicate records and proposes merges.'],
    ['SuperLib', 'Reviews proposals, merges records and redirects old links.'],
    ['ImportOp', 'Investigates import errors and fixes affected editions.'],
    ['Maintainer', 'Traces data errors to their source and checks validation rules.'],
  ])],
  ['tau_retail_fulfillment', new Map([
    ['Support', 'Handles customer requests under the store’s policies.'],
  ])],
  ['science_virtual_lab', new Map([
    ['PI', 'Coordinates the team and approves proposed studies.'],
    ['Critic', 'Reviews the evidence and checks whether results can be reproduced.'],
    ['DomainScientist', 'Explores the data and proposes hypotheses.'],
    ['DataAnalyst', 'Runs statistical analyses and records the results.'],
    ['CompEngineer', 'Builds models and checks predictions on held-out data.'],
  ])],
]);

function rolePreview(agent) {
  const source = draft.preset || draft.baseManifest;
  const original = source?.config?.agents?.find(item => item.name === agent.name);
  if (draft.origin?.kind === 'scenario' && original && original.role === agent.role) {
    const summary = roleSummaries.get(draft.origin.scenario)?.get(agent.name);
    if (summary) return summary;
  }
  return agent.role || '';
}

function agentsPage(groupsOnly = Boolean($('#group-directory'))) {
  if (groupsOnly) {
    const locked = new Set((draft.preset?.config?.agents || []).flatMap(agent => agent.groups || []));
    const rows = draft.groups.map(group => {
      const members = draft.agents.filter(agent => agent.groups.includes(group.id)).map(agent => agentLabel(agent.name));
      return `<div class="space-row">
        <div><strong>${esc(group.name)}</strong><p>${esc(members.join(', ') || 'No members')}</p></div>
        ${locked.has(group.name) ? '' : editButtons('groups', group.id)}
      </div>`;
    }).join('');
    return `<section id="group-directory">
      <div class="block-head"><button type="button" data-agent-page="agents">← Agents</button><button type="button" data-edit="groups">+ Add Group</button></div>
      <h2>Groups</h2>
      <p class="hint">Groups control access to files, channels and tasks. Edit an agent to change its groups.</p>
      ${rows || '<div class="empty">No groups yet.</div>'}
    </section>`;
  }
  const rows = draft.agents.map(agent => {
    const name = agentLabel(agent.name);
    const initials = name.replace(/([a-z])([A-Z])/g, '$1 $2').split(/[ _-]+/).slice(0, 2).map(word => word[0]).join('').toUpperCase();
    const meta = [agent.enabled === false ? 'Waiting for an event' : '', Number(agent.poolCount) > 1 ? `Pool of ${agent.poolCount}` : ''].filter(Boolean).join(' · ');
    return `<div class="agent-row">
      <button type="button" class="agent-profile" data-edit="agents" data-id="${esc(agent.id)}" aria-label="Edit ${esc(name)}" aria-haspopup="dialog">
        <span class="agent-initials" aria-hidden="true">${esc(initials)}</span>
        <strong>${esc(name)}</strong>
        <span class="agent-description"><span>${esc(rolePreview(agent))}</span>${meta ? `<small>${esc(meta)}</small>` : ''}</span>
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="m15 5 4 4M4 16 17 3a2.8 2.8 0 0 1 4 4L8 20l-5 1z"/>
        </svg>
      </button>
      ${draft.preset ? '' : `<button type="button" class="text-button danger" data-delete="agents" data-id="${esc(agent.id)}" aria-label="Remove ${esc(name)}">Remove</button>`}
    </div>`;
  }).join('');
  return `<section id="agent-directory">
    <div class="agent-list">${rows || '<div class="empty">No agents yet.</div>'}</div>
    <div class="agent-tools">${draft.preset ? '' : '<button type="button" data-edit="agents">+ Add Agent</button>'}
      <button type="button" class="text-button" data-agent-page="groups">Manage groups →</button>
    </div>
  </section>`;
}

// ---------------------------------------------------------------------------
// Step 3: World
// ---------------------------------------------------------------------------

function worldPage() {
  return `${databaseSection()}
  ${filesSection()}
  ${workspacesSection()}
  ${mountsSection()}`;
}

function databaseSection() {
  const database = uploads.get('database');
  const rows = draft.database.tables.map(table => `<div class="space-row"><div><strong>${esc(table.name)}</strong><p>Read: ${esc(selectors(table.read).map(agentLabel).join(', '))} · Write: ${esc(selectors(table.write).map(agentLabel).join(', '))} · ${table.concurrency === 'optimistic' ? 'Optimistic locking on ' + esc(table.versionColumn || 'version') : 'No lock'}</p></div>${editButtons('tables', table.id)}</div>`).join('');
  const optimistic = draft.database.concurrency === 'optimistic';
  // The packaged example always keeps a bundled database, so replacing it offers
  // a one-click reset right next to Replace Database instead of Remove.
  const resetDatabase = draft.preset && draft.databaseReplaced
    ? '<button type="button" data-action="reset-database">Use Bundled Database</button>'
    : '';
  const removeDatabase = !draft.preset && database
    ? '<button type="button" data-action="remove-database">Remove</button>'
    : '';
  return `<section class="world-section"><div class="block-head"><div><h2>Database</h2></div><div class="inline-actions"><label class="upload-button">${database ? 'Replace Database' : 'Upload .sqlite / .db / .sql'}<input data-upload="database" type="file" accept=".sqlite,.sqlite3,.db,.sql"></label>${resetDatabase}${removeDatabase}</div></div>
    ${database ? `<div class="data-source"><div><strong>${esc(database.name)}</strong><span class="muted small">Packed as ${esc(draft.database.sourcePath || ('world/' + (/\.sql$/i.test(database.name) ? 'seed.sql' : 'data.sqlite')))}</span></div><span class="ready">${draft.databaseReplaced ? 'Replacement selected' : 'Ready'}</span></div>` : '<div class="empty">No database.</div>'}
    <details class="advanced-panel"><summary>Advanced Settings · Database Rules</summary>
      ${inlineSelector('database', 'defaults', 'defaultsRead', 'Default Read Access', draft.database.defaultsRead)}
      <div class="world-grid">
        <label class="field"><span>Default Concurrency</span><select data-database-field="concurrency"><option value="none" ${!optimistic ? 'selected' : ''}>No lock (allow overwrites and log signals)</option><option value="optimistic" ${optimistic ? 'selected' : ''}>Optimistic locking</option></select></label>
        ${optimistic ? `<label class="field"><span>Default Version Column</span><input data-database-field="versionColumn" value="${esc(draft.database.versionColumn)}" placeholder="version"><span class="hint">A writable, non-primary integer column on every table that uses optimistic locking.</span></label>` : ''}
      </div>
      <div class="block-head"><div><h3>Table Overrides <span class="muted small">${draft.database.tables.length}</span></h3></div><button type="button" data-edit="tables">+ Add Table Rule</button></div>
      ${rows || '<p class="muted small">No table overrides. Defaults apply to every discovered table.</p>'}
      <label class="field" style="margin-top:16px"><span>World Description</span><textarea data-root="worldDescription" placeholder="Domain context shown to agents.">${esc(draft.worldDescription)}</textarea></label>
      <label class="field"><span>Schema Notes</span><textarea data-root="schemaNotes" placeholder="Columns, nullability, invariants and other schema notes.">${esc(draft.schemaNotes)}</textarea></label>
      <label class="upload-button">Import M-Schema / Text<input data-import="schema" type="file" accept=".txt,.md,.json,.mschema"></label>
    </details>
  </section>`;
}

function filesSection() {
  const cards = draft.files.map(file => {
    const upload = uploads.get('file:' + file.id);
    const privateFile = file.visibility === 'private';
    return `<div class="world-card">
      <div class="world-card-head"><div><strong>${esc(file.name)}</strong><small>${esc(upload?.name || file.name)} · ${privateFile ? 'Private' : 'Public'}</small></div><div class="inline-actions"><button type="button" data-action="remove-file" data-id="${file.id}">Remove</button></div></div>
      <div class="world-grid" style="margin-top:12px">
        <label class="field"><span>Visibility</span><select data-file-field="visibility" data-id="${file.id}"><option value="public" ${!privateFile ? 'selected' : ''}>Public (all agents read-only)</option><option value="private" ${privateFile ? 'selected' : ''}>Private (selected agents read-only)</option></select></label>
        ${privateFile ? `<label class="field"><span>Owner</span><select data-file-field="ownerId" data-id="${file.id}"><option value="">Choose an owner</option>${draft.agents.map(agent => `<option value="${agent.id}" ${file.ownerId === agent.id ? 'selected' : ''}>${esc(agentLabel(agent.name))}</option>`).join('')}</select></label>` : ''}
      </div>
      ${privateFile ? inlineSelector('files', file.id, 'readBy', 'Readers', file.readBy) : ''}
      <details class="advanced-panel"><summary>Advanced Settings</summary>
        <div class="world-grid">
          <label class="field"><span>Access Mode</span><select data-file-field="accessMode" data-id="${file.id}"><option value="readonly" ${file.accessMode === 'readonly' ? 'selected' : ''}>Read-only</option><option value="writable" ${file.accessMode === 'writable' ? 'selected' : ''}>Writable</option><option value="append" ${file.accessMode === 'append' ? 'selected' : ''}>Append-only</option></select></label>
          <label class="field"><span>Concurrency</span><select data-file-field="concurrency" data-id="${file.id}"><option value="none" ${file.concurrency === 'none' ? 'selected' : ''}>No lock</option><option value="optimistic" ${file.concurrency === 'optimistic' ? 'selected' : ''}>Optimistic locking</option></select></label>
        </div>
        <label class="check"><input type="checkbox" data-file-field="autoStampActor" data-id="${file.id}" ${file.autoStampActor ? 'checked' : ''}> Auto-stamp Actor</label>
        ${file.accessMode !== 'readonly' ? inlineSelector('files', file.id, 'writeBy', 'Writers', file.writeBy) : ''}
      </details>
    </div>`;
  }).join('');
  return `<section class="world-section"><div class="block-head"><div><h2>Files</h2></div><label class="upload-button">+ Add File<input data-upload="file" type="file" multiple></label></div>
    ${cards || '<div class="empty">No files yet.</div>'}
    <details class="advanced-panel"><summary>Advanced Settings · Dynamic File Collections</summary>
      <div class="block-head"><h3>Collections <span class="muted small">${draft.fileCollections.length}</span></h3><button type="button" data-edit="fileCollections">+ Add Collection</button></div>
      ${draft.fileCollections.map(collection => `<div class="space-row"><div><strong>${esc(collection.id)}</strong><p>Prefix ${esc(collection.prefix)} · read ${esc(selectors(collection.read).map(agentLabel).join(', '))} · create ${esc(selectors(collection.create).map(agentLabel).join(', ')) || 'none'} · write ${esc(selectors(collection.write).map(agentLabel).join(', ')) || 'none'}</p></div>${editButtons('fileCollections', collection.id)}</div>`).join('') || '<p class="muted small">No dynamic collections.</p>'}
    </details>
  </section>`;
}

function workspacesSection() {
  const cards = draft.workspaces.map(workspace => `<div class="world-card">
    <div class="world-card-head"><div><strong>${esc(workspace.id)}</strong><small>${esc(modeLabels[workspace.mode] || workspace.mode)} · ${workspace.seeds.length} seed files</small></div><div class="inline-actions"><button type="button" data-action="remove-workspace" data-id="${workspace.id}">Remove</button></div></div>
    <div class="world-grid" style="margin-top:12px">
      <label class="field"><span>Mode</span><select data-workspace-field="mode" data-id="${workspace.id}">${Object.entries(modeLabels).map(([value, label]) => `<option value="${value}" ${workspace.mode === value ? 'selected' : ''}>${label}</option>`).join('')}</select></label>
      <div>${inlineSelector('workspaces', workspace.id, 'access', 'Access', workspace.access)}</div>
    </div>
    <div class="inline-actions" style="margin-top:8px"><label class="upload-button">Add Seed Files<input data-workspace-seed="${workspace.id}" type="file" multiple></label></div>
    ${workspace.seeds.length ? `<ul class="payload-list">${workspace.seeds.map(seed => `<li><span>${esc(seed.path)}</span><button type="button" data-remove-seed="${workspace.id}" data-path="${esc(seed.path)}">Remove</button></li>`).join('')}</ul>` : '<p class="hint">Empty directory: agents start with no files.</p>'}
    <details class="advanced-panel"><summary>Advanced Settings</summary><label class="field"><span>Git Branch</span><input data-workspace-field="branch" data-id="${workspace.id}" value="${esc(workspace.branch || 'main')}" placeholder="main"><span class="hint">Used only by Git Branch & Merge workspaces.</span></label></details>
  </div>`).join('');
  return `<section class="world-section"><div class="block-head"><div><h2>Workspaces</h2></div><button type="button" data-edit="workspaces">+ Add Workspace</button></div>
    ${cards || '<div class="empty">No workspaces.</div>'}
  </section>`;
}

function mountsSection() {
  const rows = draft.mounts.map(mount => `<div class="space-row"><div><strong>${esc(mount.name)}</strong><p>${mount.type === 'web' ? 'Web Read-only' : `Read-only MCP · ${esc(mount.transport)}`} · ${esc(selectors(mount.access).map(agentLabel).join(', '))}${mount.allowedDomains ? ' · ' + esc(mount.allowedDomains) : ''}${mount.allowTools ? ' · tools: ' + esc(mount.allowTools) : ''}</p></div>${editButtons('mounts', mount.id)}</div>`).join('');
  return `<section class="world-section"><details class="advanced-panel"><summary>Advanced Settings · External Mounts</summary>
    <div class="block-head"><h3>Mounts <span class="muted small">${draft.mounts.length}</span></h3><button type="button" data-edit="mounts">+ Add Mount</button></div>
    ${rows || '<p class="muted small">No external mounts.</p>'}
  </details></section>`;
}

// ---------------------------------------------------------------------------
// Step 4: Tasks
// ---------------------------------------------------------------------------

function taskGallery() {
  const active = new Set(draft.tasks.map(task => task.id));
  return `<div class="task-gallery">${taskCards(draft).map(task => {
    const selected = active.has(task.id);
    return `<div class="task-tile ${selected ? 'selected' : ''}">
      <button type="button" class="task-edit" data-edit="tasks" data-id="${esc(task.id)}" aria-label="Edit ${esc(task.title)}">
        <span class="task-category">${esc(task.label || 'Initial task')}</span>
        <strong>${esc(task.title)}</strong>
        <small>${esc(taskAssignmentLabel(draft, task, agentLabel))}</small>
      </button>
      <label class="task-state"><input type="checkbox" data-select-task="${esc(task.id)}" aria-label="Include ${esc(task.title)} in run" ${selected ? 'checked' : ''}>
        <span>${selected ? 'Selected' : 'Select'}</span>
      </label>
    </div>`;
  }).join('')}</div>`;
}

function selectTaskView(view) {
  const bar = $('.task-switch');
  if (!bar) return;
  bar.querySelectorAll('button').forEach((button, index) => {
    const active = button.dataset.taskView === view;
    button.setAttribute('aria-pressed', String(active));
    if (active) bar.style.setProperty('--active', index);
    document.getElementById(button.getAttribute('aria-controls')).hidden = !active;
  });
  $('#add-task').hidden = view !== 'tasks';
}

function tasksPage(code) {
  const views = ['Tasks', 'Channels', 'Events'];
  if (code) views.push('Code');
  const prior = $('.task-switch [aria-pressed="true"]')?.dataset.taskView;
  const index = Math.max(0, views.findIndex(name => name.toLowerCase() === prior));
  const useCards = showTaskGallery(draft);
  const rows = useCards ? taskGallery() : draft.tasks.map(task => `<div class="space-row"><div><strong>${esc(task.title)}</strong><p>${esc(taskAssignmentLabel(draft, task, agentLabel))}${task.collectFile ? ` · Delivery ${esc(task.deliveryName)}` : ''}${task.acceptance?.trim() ? ' · Acceptance criteria set' : ''}</p></div>${editButtons('tasks', task.id)}</div>`).join('');
  return `<div class="task-toolbar">
    <div class="task-switch" role="group" aria-label="Task settings" style="--count:${views.length};--active:${index}">
      ${views.map((name, i) => `<button type="button" data-task-view="${name.toLowerCase()}" aria-controls="view-${name.toLowerCase()}" aria-pressed="${i === index}">${name === 'Code' ? 'Rules' : name}</button>`).join('')}
    </div>
    <button type="button" id="add-task" data-edit="tasks" ${index ? 'hidden' : ''}>+ Add Task</button>
  </div>
  <section id="view-tasks" class="task-view" aria-label="${useCards ? 'Example Tasks' : 'Tasks'}" ${index === 0 ? '' : 'hidden'}>
    ${rows || '<div class="empty">No tasks yet.</div>'}
  </section>
  <section id="view-channels" class="task-view" aria-label="Collaboration channels" ${index === 1 ? '' : 'hidden'}>
    <label class="check"><input type="checkbox" data-root="defaultChannel" ${draft.defaultChannel ? 'checked' : ''}> Default #general Channel</label>
    <label class="field" style="margin-top:14px"><span>Ad-hoc Channels</span><select data-root="adhocChannels">${Object.entries(adhocLabels).map(([value, label]) => `<option value="${value}" ${draft.adhocChannels === value ? 'selected' : ''}>${label}</option>`).join('')}</select></label>
    <div class="block-head"><h3>Custom Channels <span class="muted small">${draft.channels.length}</span></h3>${draft.preset ? '' : '<button type="button" data-edit="channels">+ Add Channel</button>'}</div>
    ${draft.channels.map(channel => `<div class="space-row"><div><strong>#${esc(channel.name)}</strong><p>${esc(selectors(channel.access).map(agentLabel).join(', '))} · ${esc(wakeLabels[channel.wakeMode] || channel.wakeMode)}</p></div>${draft.preset ? `<div class="card-actions"><button type="button" data-edit="channels" data-id="${channel.id}">Edit</button></div>` : editButtons('channels', channel.id)}</div>`).join('') || '<p class="muted small">No custom channels. Default #general applies when enabled.</p>'}
  </section>
  <section id="view-events" class="task-view" aria-label="Timed events and queue" ${index === 2 ? '' : 'hidden'}>
    <label class="field"><span>Max Claims per Turn</span><input type="number" min="1" step="1" data-root="maxClaims" value="${esc(draft.maxClaims)}"></label>
    <div class="block-head"><h3>Timed Events <span class="muted small">${draft.events.length}</span></h3><button type="button" data-edit="events">+ Add Event</button></div>
    ${draft.events.map(event => `<div class="space-row"><div><strong>T + ${esc(event.seconds)}s · ${esc(eventTitle(event))}</strong></div>${editButtons('events', event.id)}</div>`).join('') || '<p class="muted small">No timed events.</p>'}
  </section>
  ${code ? `<section id="view-code" class="task-view" aria-label="Defined in code" ${index === 3 ? '' : 'hidden'}>${code}</section>` : ''}`;
}

function eventTitle(event) {
  if (event.type === 'task_create') return `Create task · ${event.title || 'Untitled'}`;
  if (event.type === 'task_update') return `Update task · ${eventTasks(draft).find(task => task.id === event.taskId)?.title || 'Choose a task'}`;
  const name = agentLabel(agentName(draft, event.agentId));
  return `${event.type === 'agent_wake' ? 'Wake agent' : 'Suspend agent'} · ${name || 'Choose an agent'}`;
}

// ---------------------------------------------------------------------------
// Step 5: Run
// ---------------------------------------------------------------------------

function reviewPage() {
  const errors = validate(draft, uploads);
  return `${saveNotice ? `<p class="notice ${saveWarnings.length ? 'warning' : 'success'}" id="save-notice" role="status">${esc(saveNotice)}</p>` : ''}
  ${errors.length ? `<div class="error-list"><strong>${errors.length} item${errors.length === 1 ? '' : 's'} need attention</strong>${errors.map((error, index) => `<button type="button" data-error="${index}">${esc(error.message)} · Fix</button>`).join('')}</div>` : ''}
  ${runPanel()}
  <section class="block"><h3>Final configuration</h3><div class="export-actions"><button type="button" data-action="save">Save</button><button type="button" data-action="preview">Preview scenario.json</button><button type="button" data-action="export">Download Package (.zip)</button></div></section>`;
}

async function runPayload(durationSeconds) {
  // Never build a package while the async Custom Code parse or the conflict
  // confirmation is still pending.
  if (!guardCustomCodeSync()) return null;
  const errors = validate(draft, uploads);
  if (errors.length) {
    toast(errors[0].message);
    return null;
  }
  const manifest = buildManifest(draft, uploads);
  if (draft.preset && !manifest.config.tasks.length) {
    const starts = manifest.config.events.filter(event => event.actions.some(a => a.type === 'task_create'))
      .map(event => event.trigger.seconds);
    if (starts.length && Math.min(...starts) >= durationSeconds) {
      toast(`The first task starts at ${Math.min(...starts)}s. Choose a longer run duration.`);
      return null;
    }
  }
  if (presetManifestEligible(draft)) {
    let database = null;
    if (uploads.has('database') && draft.databaseReplaced) {
      const file = uploads.get('database');
      database = {base64: bytesToBase64(new Uint8Array(await file.arrayBuffer()))};
    }
    return {manifest, database, hasHandler: false};
  }
  const bytes = await buildPackageBytes(draft, uploads, presetAssets);
  return {package_zip_base64: bytesToBase64(bytes), hasHandler: draftHasHandler()};
}

// ---------------------------------------------------------------------------
// Custom Code dialog
// ---------------------------------------------------------------------------

function renderCustomCodeDialog({keepError = false} = {}) {
  const errorBox = $('#custom-code-error');
  if (errorBox && !keepError) {
    errorBox.hidden = true;
    errorBox.textContent = '';
  }
  const hatch = draft.customCode;
  const busyRow = customCodeBusy ? '<dt>Status</dt><dd>Parsing the uploaded file…</dd>' : '';
  const pendingRow = pendingCustomCodeMerge ? '<dt>Status</dt><dd>Waiting for conflict confirmation.</dd>' : '';
  const status = $('#custom-code-status');
  status.innerHTML = busyRow + pendingRow;
  if (hatch) {
    status.innerHTML += `<dt>File</dt><dd>${esc(hatch.fileName || 'world/handler.py')}</dd>`;
    if (hatch.override_keys.length) status.innerHTML += `<dt>Settings</dt><dd>${esc(hatch.override_keys.join(', '))}</dd>`;
    if (hatch.has_handler) status.innerHTML += `<dt>World handler</dt><dd>${esc(hatch.handler_class)} (requires --allow-custom-handler)</dd>`;
  }
  status.hidden = !status.childElementCount;
  $('[data-action="custom-code-clear"]').hidden = !hatch && !draft.eventPayloads.length;
  $('#event-files').hidden = !hatch && !draft.eventPayloads.length;
  $('#custom-code-payload-list').innerHTML = draft.eventPayloads.map(payload => `<li><span>events/${esc(payload.name)} · ${esc(payload.sizeLabel || '')}</span><button type="button" data-remove-payload="${esc(payload.name)}">Remove</button></li>`).join('');
}

async function parseCustomCodeSource(source) {
  if (backendLive !== false) {
    try {
      const response = await fetch('/api/custom-code/parse', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({source}),
      });
      const text = await response.text();
      let data;
      try {
        data = JSON.parse(text);
      } catch {
        backendLive = false;
        return parseCustomCode(source);
      }
      if (response.status === 404 || response.status === 501) {
        backendLive = false;
        return parseCustomCode(source);
      }
      if (!response.ok) throw new Error(data.error || 'The Custom Code file could not be parsed.');
      backendLive = true;
      return data;
    } catch (error) {
      if (error.name === 'TypeError') {
        backendLive = false;
        return parseCustomCode(source);
      }
      throw error;
    }
  }
  return parseCustomCode(source);
}

function showCustomCodeError(message) {
  const box = $('#custom-code-error');
  if (box) {
    box.textContent = message;
    box.hidden = false;
    return;
  }
  toast(message);
}

function renderMergeConfirmDialog() {
  const pending = pendingCustomCodeMerge;
  const dialog = $('#merge-confirm-dialog');
  if (!pending || !dialog) return;
  $('#merge-confirm-file').textContent = pending.fileName || 'scenario_custom_code.py';
  $('#merge-confirm-count').textContent = `${pending.conflicts.length} conflicting field${pending.conflicts.length === 1 ? '' : 's'}`;
  $('#merge-conflict-list').innerHTML = pending.conflicts.map(conflict => {
    const scope = conflict.scope === 'code' ? 'Defined in Code' : 'UI Setting';
    const change = conflict.kind === 'delete' ? 'Remove' : 'Replace';
    return `<tr><td><strong>${esc(conflict.label)}</strong><code>${esc(conflict.path)}</code></td><td><span class="merge-badge merge-scope-${conflict.scope === 'code' ? 'code' : 'ui'}">${scope}</span></td><td><span class="merge-badge merge-change-${conflict.kind === 'delete' ? 'delete' : 'replace'}">${change}</span></td><td class="merge-preview">${esc(conflict.currentPreview)}</td><td class="merge-preview">${esc(conflict.incomingPreview)}</td></tr>`;
  }).join('');
}

function openMergeConfirmDialog() {
  if (!pendingCustomCodeMerge) return;
  renderMergeConfirmDialog();
  const dialog = $('#merge-confirm-dialog');
  if (dialog && !dialog.open) dialog.showModal();
}

// Cancel paths (button, native close and ESC) always drop the pending merge
// without touching the draft: conflicts are detected before any mutation.
function closeMergeConfirmDialog() {
  pendingCustomCodeMerge = null;
  const dialog = $('#merge-confirm-dialog');
  if (dialog && dialog.open) dialog.close();
}

function mergedCustomCodeToast(pending) {
  const code = draft.customCode;
  const sections = Object.keys(code?.residualOverrides || {}).length;
  const conflictNote = pending.conflicts.length
    ? `${pending.conflicts.length} conflict${pending.conflicts.length === 1 ? '' : 's'} applied, `
    : '';
  toast(`Custom Code merged: ${conflictNote}UI settings hydrated, ${sections} non-UI section${sections === 1 ? '' : 's'} kept${code?.has_handler ? `, L2 ${code.handler_class}` : ''}.`);
}

function applyPendingCustomCodeMerge() {
  const pending = pendingCustomCodeMerge;
  if (!pending) {
    closeMergeConfirmDialog();
    return;
  }
  if (pending.reqId !== uploadRequestId || pending.draftRev !== draftRevision) {
    closeMergeConfirmDialog();
    toast('This Custom Code update became stale because the draft changed. Upload the file again.');
    return;
  }
  try {
    commitCustomCodeMerge(draft, pending, {assets: presetAssets, uploads});
    pendingCustomCodeMerge = null;
    bumpDraftRevision();
    const dialog = $('#merge-confirm-dialog');
    if (dialog && dialog.open) dialog.close();
    renderCustomCodeDialog();
    render();
    mergedCustomCodeToast(pending);
  } catch (error) {
    closeMergeConfirmDialog();
    renderCustomCodeDialog();
    render();
    toast('The Custom Code merge failed and the draft was restored: ' + error.message);
  }
}

async function handleCustomCodeUpload(file) {
  if (!file) return;
  const myReqId = ++uploadRequestId;
  const myDraftRev = draftRevision;
  customCodeBusy = true;
  renderCustomCodeDialog();
  try {
    if (!/\.py$/i.test(file.name)) throw new Error('Upload a Python (.py) file.');
    if (!file.size || file.size > 1024 * 1024) throw new Error('Custom Code must be a non-empty .py file no larger than 1 MiB.');
    const source = await file.text();
    const parsed = await parseCustomCodeSource(source);
    // A response that arrives after another upload started, after the draft
    // changed, or after a load/reset is discarded silently.
    if (myReqId !== uploadRequestId || myDraftRev !== draftRevision) return;
    const conflicts = detectCustomCodeConflicts(draft, uploads, parsed, source);
    const pending = {
      reqId: myReqId,
      draftRev: myDraftRev,
      fileName: file.name,
      source,
      parsed,
      conflicts,
    };
    if (!conflicts.length) {
      commitCustomCodeMerge(draft, pending, {assets: presetAssets, uploads});
      bumpDraftRevision();
      renderCustomCodeDialog();
      render();
      mergedCustomCodeToast(pending);
    } else {
      // Conflicts never mutate the draft: wait for explicit Apply & Merge.
      pendingCustomCodeMerge = pending;
      renderCustomCodeDialog();
      openMergeConfirmDialog();
    }
  } catch (error) {
    if (myReqId === uploadRequestId) showCustomCodeError(error.message);
  } finally {
    if (myReqId === uploadRequestId) {
      customCodeBusy = false;
      renderCustomCodeDialog({keepError: true});
    }
    const input = $('#custom-code-file');
    if (input) input.value = '';
  }
}

async function downloadTemplate() {
  const title = draft.title || 'Scenario';
  if (backendLive !== false) {
    try {
      const response = await fetch('/api/custom-code/template?title=' + encodeURIComponent(title));
      const type = response.headers.get('content-type') || '';
      if (response.ok && type.includes('python')) {
        backendLive = true;
        download(await response.blob(), 'scenario_custom_code.py');
        return;
      }
      if (response.status === 404 || !type.includes('json') && !type.includes('python')) backendLive = false;
    } catch {
      backendLive = false;
    }
  }
  download(new Blob([renderCustomCodeTemplate(title)], {type: 'text/x-python'}), 'scenario_custom_code.py');
}

async function detectBackend() {
  try {
    const response = await fetch('/api/health');
    const text = await response.text();
    let data;
    try { data = JSON.parse(text); } catch { backendLive = false; return; }
    backendLive = Boolean(data && data.capabilities && data.capabilities.custom_code);
  } catch {
    backendLive = false;
  }
}

// ---------------------------------------------------------------------------
// Editor
// ---------------------------------------------------------------------------

const kindLabels = {
  agents: 'Agent', groups: 'Group', tasks: 'Task', channels: 'Channel', events: 'Timed Event',
  fileCollections: 'File Collection', workspaces: 'Workspace', mounts: 'Mount', tables: 'Table Rule',
};

function freshItem(kind) {
  if (kind === 'agents') return {id: uid(), name: '', role: '', groups: [], enabled: true, poolCount: 1};
  if (kind === 'groups') return {id: uid(), name: ''};
  if (kind === 'tasks') return {id: uid(), title: '', instruction: '', acceptance: '', assignment: draft.agents.length === 1 ? 'auto' : 'eligible', assigneeId: draft.agents[0]?.id || '', allAgents: true, agentIds: [], collectFile: false, deliveryName: 'delivery.md'};
  if (kind === 'channels') return {id: uid(), name: '', access: allAgents(), wakeMode: 'all'};
  if (kind === 'events') return {id: uid(), seconds: 60, type: 'task_create', title: '', instruction: '', acceptance: '', assignment: 'eligible', assigneeId: '', allAgents: true, agentIds: [], collectFile: false, deliveryName: 'delivery.md', taskId: '', body: '', agentId: draft.agents[0]?.id || ''};
  if (kind === 'fileCollections') return {id: '', prefix: '', read: allAgents(), create: noAgents(), write: noAgents(), extensions: '', concurrency: 'none', autoStampActor: false};
  if (kind === 'workspaces') return {id: '', mode: 'readonly', access: allAgents(), branch: 'main', seeds: []};
  if (kind === 'mounts') return {id: uid(), name: '', type: 'web', access: allAgents(), allowedDomains: '', blockedDomains: '', transport: 'stdio', command: '', url: '', allowTools: ''};
  if (kind === 'tables') return {id: uid(), name: '', read: allAgents(), write: noAgents(), concurrency: 'none', versionColumn: 'version'};
  return {id: uid()};
}

function openEditor(kind, id) {
  $('#editor-error').hidden = true;
  $('#editor-error').textContent = '';
  let item;
  let isNew = false;
  if (id) {
    item = structuredClone(listFor(draft, kind).find(candidate => candidate.id === id));
    if (!item && kind === 'tasks') {
      item = structuredClone(taskCards(draft).find(candidate => candidate.id === id));
      isNew = Boolean(item);
    }
  }
  if (!item) {
    item = freshItem(kind);
    isNew = true;
  }
  editing = {kind, item, isNew};
  const title = kind === 'agents' && agentLabel(item.name) !== item.name ? agentLabel(item.name) : kindLabels[kind];
  $('#editor-title').textContent = `${isNew ? 'Add' : 'Edit'} ${title}`;
  $('#editor-body').innerHTML = editorBody();
  $('#editor-form button[type="submit"]').textContent = kind === 'tasks' && isNew && draft.preset ? 'Add to Run' : 'Save';
  const remove = $('#remove-task');
  remove.hidden = kind !== 'tasks' || isNew || !showTaskGallery(draft);
  remove.dataset.id = item.id;
  remove.textContent = draft.libraryTasks?.some(task => task.id === item.id) ? 'Remove from run' : 'Remove';
  $('#editor').showModal();
}

function editorBody() {
  const {kind, item} = editing;
  if (kind === 'groups') {
    const presetGroups = new Set((draft.preset?.config?.agents || []).flatMap(agent => agent.groups || []));
    const locked = Boolean(draft.preset && presetGroups.has(item.name));
    return field('name', 'Name', item.name, {required: true, readonly: locked, hint: 'Starts with a letter; 1-32 letters, digits, underscore or hyphen.'});
  }
  if (kind === 'agents') {
    const preset = Boolean(draft.preset);
    return `${field('name', agentLabel(item.name) !== item.name ? 'Agent ID' : 'Name', item.name, {required: true, readonly: preset})}
      ${field('role', 'Role', item.role, {area: true, optional: true})}
      <div class="agent-settings">
        <label class="check"><input type="checkbox" name="enabled" ${item.enabled !== false ? 'checked' : ''}> Enabled at Start</label>
        <label>Pool Count <input type="number" name="poolCount" min="1" max="50" step="1" value="${esc(item.poolCount || 1)}"></label>
      </div>
      ${selectionEditor('groups', 'Groups', draft.groups, item.groups || [], {optional: true, hint: 'Groups control access to files, channels and tasks.'})}`;
  }
  if (kind === 'tasks') return taskFields(item, 'task');
  if (kind === 'channels') {
    return `<div class="field-row">${field('name', 'Name', item.name, {required: true, readonly: Boolean(draft.preset)})}${field('wakeMode', 'Wake Mode', item.wakeMode, {type: 'select', options: Object.entries(wakeLabels).map(([value, label]) => [value, label])})}</div>
      ${editorSelector('access', 'Access', item.access, {allLabel: 'All Agents', groups: true})}
      <p class="hint">Selected access can include individual agents and groups. All Agents uses the * wildcard.</p>`;
  }
  if (kind === 'events') {
    const eventFields = item.type === 'task_create' ? taskFields(item, 'event')
      : item.type === 'task_update' ? `<label class="field"><span>Target Task<b class="required">*</b></span><select name="taskId">${eventTasks(draft).map(task => `<option value="${task.id}" ${item.taskId === task.id ? 'selected' : ''}>${esc(task.title || 'Untitled task')}</option>`).join('')}</select></label>${field('body', 'Update Body', item.body, {required: true, area: true, hint: 'Sent to the task channel when the timer fires.'})}`
      : `<label class="field"><span>Target Agent<b class="required">*</b></span><select name="agentId">${draft.agents.map(agent => `<option value="${agent.id}" ${item.agentId === agent.id ? 'selected' : ''}>${esc(agentLabel(agent.name))}</option>`).join('')}</select></label>`;
    return `<div class="field-row"><label class="field"><span>Trigger at (seconds)<b class="required">*</b></span><input type="number" name="seconds" min="0" step="1" value="${esc(item.seconds)}"></label><label class="field"><span>Action<b class="required">*</b></span><select name="type">${['task_create', 'task_update', 'agent_wake', 'agent_suspend'].map(value => `<option value="${value}" ${item.type === value ? 'selected' : ''}>${({task_create: 'Create Task', task_update: 'Update Task', agent_wake: 'Wake Agent', agent_suspend: 'Suspend Agent'})[value]}</option>`).join('')}</select></label></div><div id="event-fields">${eventFields}</div>`;
  }
  if (kind === 'fileCollections') {
    return `<div class="field-row">${field('id', 'Collection ID', item.id, {required: true, readonly: !editing.isNew, hint: 'Starts with a letter; 1-32 letters, digits, underscore or hyphen.'})}${field('prefix', 'Prefix', item.prefix, {required: true, hint: 'Relative directory ending with /, for example reports/.'})}</div>
      ${editorSelector('read', 'Read Access', item.read, {allLabel: 'All Agents'})}
      ${editorSelector('create', 'Who May Create Files', item.create, {allLabel: 'All Agents'})}
      ${editorSelector('write', 'Who May Write Files', item.write, {allLabel: 'All Agents'})}
      <div class="field-row">${field('extensions', 'Allowed Extensions', item.extensions, {optional: true, hint: 'Comma-separated lowercase suffixes, for example .md, .csv. Leave empty to allow all formats.'})}<label class="field"><span>Concurrency</span><select name="concurrency"><option value="none" ${item.concurrency === 'none' ? 'selected' : ''}>No lock</option><option value="optimistic" ${item.concurrency === 'optimistic' ? 'selected' : ''}>Optimistic locking</option></select></label></div>
      <label class="check"><input type="checkbox" name="autoStampActor" ${item.autoStampActor ? 'checked' : ''}> Auto-stamp Actor</label>`;
  }
  if (kind === 'workspaces') {
    return `<div class="field-row">${field('id', 'Workspace Name', item.id, {required: true, readonly: !editing.isNew, hint: 'Starts with a letter; 1-63 letters, digits, underscore or hyphen.'})}<label class="field"><span>Mode</span><select name="mode">${Object.entries(modeLabels).map(([value, label]) => `<option value="${value}" ${item.mode === value ? 'selected' : ''}>${label}</option>`).join('')}</select></label></div>
      ${editorSelector('access', 'Access', item.access, {allLabel: 'All Agents'})}
      <details class="advanced-panel" open><summary>Advanced Settings</summary>${field('branch', 'Git Branch', item.branch || 'main', {optional: true, hint: 'Used only by Git Branch & Merge; defaults to main.'})}</details>
      <label class="field"><span>Seed Files <span class="muted small">Optional</span></span><input type="file" name="seeds" multiple></label><p class="hint">Upload a directory tree as files. Leave empty for an empty workspace.</p>`;
  }
  if (kind === 'mounts') {
    const mcp = item.type === 'mcp';
    return `<div class="field-row">${field('name', 'Mount Name', item.name, {required: true, hint: 'Starts with a lowercase letter; 1-32 lowercase letters, digits, underscore or hyphen.'})}<label class="field"><span>Type</span><select name="type"><option value="web" ${!mcp ? 'selected' : ''}>Web Read-only</option><option value="mcp" ${mcp ? 'selected' : ''}>Read-only MCP</option></select></label></div>
      ${editorSelector('access', 'Allowed Agents', item.access, {allLabel: 'All Agents'})}
      ${mcp ? `<div class="field-row"><label class="field"><span>Transport</span><select name="transport"><option value="stdio" ${item.transport === 'stdio' ? 'selected' : ''}>stdio</option><option value="http" ${item.transport === 'http' ? 'selected' : ''}>http</option></select></label>${item.transport === 'stdio' ? field('command', 'Command', item.command, {required: true, hint: 'Executable and arguments, for example example-mcp --stdio.'}) : field('url', 'URL', item.url, {required: true, hint: 'HTTP(S) endpoint of the read-only MCP server.'})}</div>${field('allowTools', 'Allowed Tools', item.allowTools, {optional: true, hint: 'Comma-separated tool names. Leave empty for none.'})}`
        : `<div class="field-row">${field('allowedDomains', 'Allowed Domains', item.allowedDomains, {optional: true, hint: 'Comma-separated hostnames, for example example.org.'})}${field('blockedDomains', 'Blocked Domains', item.blockedDomains, {optional: true, hint: 'Comma-separated hostnames; blocked wins over allowed.'})}</div>`}`;
  }
  if (kind === 'tables') {
    return `${field('name', 'Table Name', item.name, {required: true, hint: 'An exact user table name in the uploaded database.'})}
      ${editorSelector('read', 'Read Access', item.read, {allLabel: 'All Agents'})}
      ${editorSelector('write', 'Write Access', item.write, {allLabel: 'All Agents'})}
      <div class="field-row"><label class="field"><span>Concurrency</span><select name="concurrency"><option value="none" ${item.concurrency === 'none' ? 'selected' : ''}>No lock</option><option value="optimistic" ${item.concurrency === 'optimistic' ? 'selected' : ''}>Optimistic locking</option></select></label>${item.concurrency === 'optimistic' ? field('versionColumn', 'Version Column', item.versionColumn, {required: true, hint: 'Writable, non-primary integer column.'}) : ''}</div>`;
  }
  return '';
}

function taskFields(item, prefix) {
  const many = draft.agents.length > 1;
  const direct = item.assignment === 'direct';
  const all = item.allAgents !== false;
  return `${field('title', 'Title', item.title, {required: true})}${field('instruction', 'Instruction', item.instruction, {required: true, area: true})}
    ${many ? `<label class="field"><span>Assignment</span><select name="${prefix}Assignment" data-assignment><option value="eligible" ${!direct ? 'selected' : ''}>Eligible Pool</option><option value="direct" ${direct ? 'selected' : ''}>Direct Assignee</option></select></label>${direct ? `<label class="field"><span>Direct Assignee<b class="required">*</b></span><select name="assigneeId">${draft.agents.map(agent => `<option value="${agent.id}" ${item.assigneeId === agent.id ? 'selected' : ''}>${esc(agentLabel(agent.name))}</option>`).join('')}</select></label>` : `<fieldset class="selector"><legend>Eligible Pool</legend><label class="check"><input type="checkbox" name="allAgents" ${all ? 'checked' : ''}> All agents</label><div class="checks">${draft.agents.map(agent => `<label class="check"><input type="checkbox" name="agentIds" value="${agent.id}" ${!all && (item.agentIds || []).includes(agent.id) ? 'checked' : ''}>${esc(agentLabel(agent.name))}</label>`).join('')}</div></fieldset>`}` : `<p class="hint">Single agent: this task is assigned directly to ${esc(agentLabel(draft.agents[0]?.name) || 'the only agent')}.</p>`}
    ${field('acceptance', 'Acceptance Criteria', item.acceptance, {optional: true, area: true, hint: 'Appended to the instruction; states what reviewers check.'})}
    <label class="check"><input type="checkbox" name="collectFile" data-collect-file ${item.collectFile ? 'checked' : ''}> Collect Delivery File</label>
    <div id="delivery-fields" ${item.collectFile ? '' : 'hidden'}>${field('deliveryName', 'Delivery Filename', item.deliveryName || 'delivery.md', {hint: 'Agents upload this name into the shared deliveries/ collection.'})}</div>`;
}

function field(name, label, value, options = {}) {
  const attrs = [
    options.required ? 'required' : '',
    options.readonly ? 'readonly' : '',
    options.type === 'number' ? 'type="number" min="0" step="1"' : 'type="text"',
    `value="${esc(value ?? '')}"`,
  ].filter(Boolean).join(' ');
  const control = options.type === 'select'
    ? `<select name="${name}">${options.options.map(([optionValue, optionLabel]) => `<option value="${esc(optionValue)}" ${String(value) === String(optionValue) ? 'selected' : ''}>${esc(optionLabel)}</option>`).join('')}</select>`
    : options.area
      ? `<textarea name="${name}" ${options.readonly ? 'readonly' : ''}>${esc(value ?? '')}</textarea>`
      : `<input name="${name}" ${attrs} autocomplete="off">`;
  return `<label class="field"><span>${esc(label)}${options.required ? '<b class="required">*</b>' : ''}${options.optional ? ' <span class="muted small">Optional</span>' : ''}</span>${control}${options.hint ? `<span class="hint">${esc(options.hint)}</span>` : ''}</label>`;
}

function selectionEditor(name, label, items, selected, options = {}) {
  return `<fieldset class="selector"><legend>${esc(label)}${options.optional ? '' : ''}</legend><div class="checks">${items.map(item => `<label class="check"><input type="checkbox" name="${name}" value="${item.id}" ${selected.includes(item.id) ? 'checked' : ''}>${esc(item.name)}</label>`).join('') || '<p class="hint">No options yet.</p>'}</div>${options.hint ? `<p class="hint">${esc(options.hint)}</p>` : ''}</fieldset>`;
}

function editorSelector(prefix, label, selection, options = {}) {
  const all = selection?.all !== false;
  return `<fieldset class="selector" data-editor-selector="${prefix}"><legend>${esc(label)}</legend><div class="selector-modes"><label><input type="radio" name="${prefix}Mode" value="all" ${all ? 'checked' : ''}> ${esc(options.allLabel || 'All agents')}</label><label><input type="radio" name="${prefix}Mode" value="selected" ${!all ? 'checked' : ''}> Selected</label></div><div class="checks">${selectorOptions(prefix + 'Ids', selection?.names || [])}</div></fieldset>`;
}

function selectorOptions(name, selected) {
  const options = [
    ...draft.groups.map(group => `<label class="check"><input type="checkbox" name="${name}" value="${esc(group.name)}" ${selected.includes(group.name) ? 'checked' : ''}>Group · ${esc(group.name)}</label>`),
    ...draft.agents.map(agent => `<label class="check"><input type="checkbox" name="${name}" value="${esc(agent.name)}" ${selected.includes(agent.name) ? 'checked' : ''}>${esc(agentLabel(agent.name))}</label>`),
  ];
  return options.join('') || '<p class="hint">Add an agent first.</p>';
}

function inlineSelector(kind, id, fieldName, label, selection, options = {}) {
  const all = selection?.all !== false;
  const unique = `${kind}-${fieldName}-${id}`.replace(/[^A-Za-z0-9_-]/g, '-');
  return `<fieldset class="selector compact" data-sel-kind="${esc(kind)}" data-sel-id="${esc(id)}" data-sel-field="${esc(fieldName)}"><legend>${esc(label)}</legend><div class="selector-modes"><label><input type="radio" name="${unique}-mode" value="all" data-sel-mode ${all ? 'checked' : ''}> ${esc(options.allLabel || 'All agents')}</label><label><input type="radio" name="${unique}-mode" value="selected" data-sel-mode ${!all ? 'checked' : ''}> Selected</label></div><div class="checks">${inlineOptions(selection?.names || [])}</div></fieldset>`;
}

function inlineOptions(selected) {
  const options = [
    ...draft.groups.map(group => `<label class="check"><input type="checkbox" data-sel-value="${esc(group.name)}" ${selected.includes(group.name) ? 'checked' : ''}>Group · ${esc(group.name)}</label>`),
    ...draft.agents.map(agent => `<label class="check"><input type="checkbox" data-sel-value="${esc(agent.name)}" ${selected.includes(agent.name) ? 'checked' : ''}>${esc(agentLabel(agent.name))}</label>`),
  ];
  return options.join('') || '<p class="hint">Add an agent first.</p>';
}

function collectEditor() {
  const form = new FormData($('#editor-form'));
  const item = structuredClone(editing.item);
  const text = name => String(form.get(name) ?? '');
  const checked = name => form.has(name);
  const {kind} = editing;
  if (kind === 'groups') item.name = text('name').trim();
  if (kind === 'agents') {
    item.name = text('name').trim();
    item.role = text('role');
    item.enabled = checked('enabled');
    item.poolCount = Number(text('poolCount')) || 1;
    item.groups = form.getAll('groups');
  }
  if (kind === 'tasks') {
    item.title = text('title');
    item.instruction = text('instruction');
    item.acceptance = text('acceptance');
    item.collectFile = checked('collectFile');
    item.deliveryName = text('deliveryName');
    if (draft.agents.length > 1) {
      item.assignment = text('taskAssignment') || text('eventAssignment') || 'eligible';
      item.assigneeId = text('assigneeId');
      item.allAgents = checked('allAgents');
      item.agentIds = item.allAgents ? [] : form.getAll('agentIds');
    } else {
      item.assignment = 'auto';
    }
  }
  if (kind === 'channels') {
    item.name = text('name').trim();
    item.wakeMode = text('wakeMode');
    item.access = readSelector(form, 'access');
  }
  if (kind === 'events') {
    item.seconds = Number(text('seconds')) || 0;
    item.type = text('type');
    if (item.type === 'task_create') {
      item.title = text('title');
      item.instruction = text('instruction');
      item.acceptance = text('acceptance');
      item.collectFile = checked('collectFile');
      item.deliveryName = text('deliveryName');
      if (draft.agents.length > 1) {
        item.assignment = text('eventAssignment') || text('taskAssignment') || 'eligible';
        item.assigneeId = text('assigneeId');
        item.allAgents = checked('allAgents');
        item.agentIds = item.allAgents ? [] : form.getAll('agentIds');
      } else {
        item.assignment = 'auto';
      }
    } else if (item.type === 'task_update') {
      item.taskId = text('taskId');
      item.body = text('body');
    } else {
      item.agentId = text('agentId');
    }
  }
  if (kind === 'fileCollections') {
    item.id = text('id').trim();
    item.prefix = text('prefix').trim();
    item.read = readSelector(form, 'read');
    item.create = readSelector(form, 'create');
    item.write = readSelector(form, 'write');
    item.extensions = text('extensions');
    item.concurrency = text('concurrency');
    item.autoStampActor = checked('autoStampActor');
  }
  if (kind === 'workspaces') {
    item.id = text('id').trim();
    item.mode = text('mode');
    item.access = readSelector(form, 'access');
    item.branch = text('branch') || 'main';
    const files = form.getAll('seeds').filter(file => file instanceof File && file.name);
    item.seeds = [...(editing.item.seeds || [])];
    for (const file of files) {
      const path = (file.webkitRelativePath || file.name).replace(/^\/+/, '');
      if (!item.seeds.some(seed => seed.path === path)) item.seeds.push({path, file});
    }
  }
  if (kind === 'mounts') {
    item.name = text('name').trim();
    item.type = text('type');
    item.access = readSelector(form, 'access');
    item.allowedDomains = text('allowedDomains');
    item.blockedDomains = text('blockedDomains');
    item.transport = text('transport');
    item.command = text('command');
    item.url = text('url');
    item.allowTools = text('allowTools');
  }
  if (kind === 'tables') {
    item.name = text('name').trim();
    item.read = readSelector(form, 'read');
    item.write = readSelector(form, 'write');
    item.concurrency = text('concurrency');
    item.versionColumn = text('versionColumn') || 'version';
  }
  return item;
}

function renameSelectors(root, oldName, newName) {
  if (!oldName || !newName || oldName === newName) return;
  const rename = selection => {
    if (!selection || selection.all || !Array.isArray(selection.names)) return;
    selection.names = selection.names.map(name => name === oldName ? newName : name);
  };
  rename(root.database.defaultsRead);
  for (const table of root.database.tables) { rename(table.read); rename(table.write); }
  for (const file of root.files) { rename(file.readBy); rename(file.writeBy); }
  for (const collection of root.fileCollections) { rename(collection.read); rename(collection.create); rename(collection.write); }
  for (const workspace of root.workspaces) rename(workspace.access);
  for (const mount of root.mounts) rename(mount.access);
  for (const channel of root.channels) rename(channel.access);
}

function readSelector(form, prefix) {
  const mode = form.get(prefix + 'Mode') || 'all';
  return {all: mode === 'all', names: mode === 'all' ? [] : form.getAll(prefix + 'Ids')};
}

function saveEditor(event) {
  event.preventDefault();
  const item = collectEditor();
  const candidate = structuredClone(draft);
  const list = listFor(candidate, editing.kind);
  const index = list.findIndex(entry => entry.id === item.id);
  if (index < 0) list.push(item);
  else list[index] = item;
  assignList(candidate, editing.kind, list);
  if (['agents', 'groups'].includes(editing.kind) && editing.item.name && editing.item.name !== item.name) {
    renameSelectors(candidate, editing.item.name, item.name);
  }
  if (editing.kind === 'events' && item.type !== 'task_create') {
    const referencing = candidate.events.some(other => other.type === 'task_update' && other.taskId === item.id);
    if (referencing) {
      toast('An Update Task event still references this task. Change that event first.');
      return;
    }
  }
  const allErrors = validate(candidate, uploads);
  const errors = allErrors.filter(error => error.target === item.id || error.target === editing.kind);
  const named = String(item.name || '').trim();
  const namedError = named ? allErrors.find(error => error.message.includes(`"${named}"`)) : null;
  if (errors.length || namedError) {
    toast((errors[0] || namedError).message);
    return;
  }
  if (WORLD_KINDS.has(editing.kind)) candidate.worldCustomized = true;
  draft = candidate;
  bumpDraftRevision();
  if (editing.kind === 'workspaces') {
    const workspace = draft.workspaces.find(entry => entry.id === item.id);
    for (const seed of workspace?.seeds || []) {
      if (seed.file) uploads.set(`workspace:${workspace.id}:${seed.path}`, seed.file);
    }
  }
  $('#editor').close();
  render();
  toast(`${kindLabels[editing.kind]} saved.`);
}

// ---------------------------------------------------------------------------
// Inline editor change handling
// ---------------------------------------------------------------------------

function listFor(root, kind) {
  return kind === 'tables' ? root.database.tables : (root[kind] || []);
}

function assignList(root, kind, list) {
  if (kind === 'tables') root.database.tables = list;
  else root[kind] = list;
}

function selectionItem(kind, id) {
  if (kind === 'database') return draft.database;
  return listFor(draft, kind).find(item => item.id === id);
}

function handleInlineSelector(event) {
  const fieldset = event.target.closest('[data-sel-kind]');
  if (!fieldset) return false;
  const item = selectionItem(fieldset.dataset.selKind, fieldset.dataset.selId);
  if (!item) return false;
  const fieldName = fieldset.dataset.selField;
  const current = item[fieldName] && typeof item[fieldName] === 'object' ? item[fieldName] : {all: true, names: []};
  if (event.target.matches('[data-sel-mode]')) {
    item[fieldName] = {all: event.target.value === 'all', names: current.names || []};
    markWorldCustomized(fieldset.dataset.selKind);
    return true;
  }
  if (event.target.matches('[data-sel-value]')) {
    const names = new Set(current.names || []);
    if (event.target.checked) names.add(event.target.value);
    else names.delete(event.target.value);
    item[fieldName] = {all: false, names: [...names]};
    const radio = fieldset.querySelector('[data-sel-mode][value="selected"]');
    if (radio) radio.checked = true;
    markWorldCustomized(fieldset.dataset.selKind);
    return true;
  }
  return false;
}

function updateRoot(target) {
  const key = target.dataset.root;
  if (!key) return false;
  draft[key] = target.type === 'checkbox' ? target.checked : target.type === 'number' ? Number(target.value) : target.value;
  if (key === 'title' && !draft.origin) renderScenarioPath();
  bumpDraftRevision();
  return true;
}

function totalUploadBytes() {
  return [...uploads.values()].reduce((total, file) => total + (file.size || 0), 0)
    + draft.eventPayloads.reduce((total, payload) => total + (payload.file?.size || 0), 0);
}

// ---------------------------------------------------------------------------
// Event wiring
// ---------------------------------------------------------------------------

document.addEventListener('input', event => {
  if (event.target.id === 'catalog-search') {
    collapsedMatches.clear();
    catalogQuery = event.target.value;
    $('.scenario-catalog').innerHTML = catalogResults();
    return;
  }
  if (event.target.dataset.root) {
    updateRoot(event.target);
    // Schema notes are also packed as world/schema-notes.txt, so a preset draft
    // must switch to the complete package path as soon as they are typed.
    if (event.target.dataset.root === 'schemaNotes') markWorldCustomized('database');
  }
});

document.addEventListener('change', async event => {
  const target = event.target;

  if (target.dataset.selectTask) {
    const id = target.dataset.selectTask;
    if (!target.checked && referencesFor('tasks', id).length) {
      target.checked = true;
      toast('An event updates this task. Change the event first.');
      return;
    }
    selectTask(draft, id, target.checked);
    bumpDraftRevision();
    target.closest('.task-tile').classList.toggle('selected', target.checked);
    target.nextElementSibling.textContent = target.checked ? 'Selected' : 'Select';
    return;
  }
  if (target.name === 'save-mode') { setSaveMode(target.value); return; }
  if (target.id === 'custom-code-file') { await handleCustomCodeUpload(target.files[0]); return; }
  if (target.id === 'custom-code-payloads') {
    if (!draft.customCode) {
      toast('Attach a Custom Code .py file before adding event payload files.');
      target.value = '';
      return;
    }
    for (const file of target.files) {
      if (!file.size || file.size > 20 * 1024 * 1024) {
        toast('Each event payload must be non-empty and no larger than 20 MiB.');
        continue;
      }
      if (totalUploadBytes() + file.size > 40 * 1024 * 1024) {
        toast('Total uploads cannot exceed 40 MiB; the server package limit is 50 MiB.');
        continue;
      }
      if (draft.eventPayloads.some(payload => payload.name === file.name)) {
        toast(`A payload named ${file.name} is already attached.`);
        continue;
      }
      draft.eventPayloads.push({name: file.name, file, sizeLabel: `${Math.max(1, Math.round(file.size / 1024))} KiB`});
      draft.customCodeEdited = true;
      bumpDraftRevision();
    }
    target.value = '';
    renderCustomCodeDialog();
    return;
  }

  if (handleInlineSelector(event)) {
    bumpDraftRevision();
    if (step === 4) render();
    return;
  }

  if (target.dataset.root) {
    updateRoot(target);
    if (target.dataset.root === 'adhocChannels' && step === 3) render();
    return;
  }

  if (target.dataset.upload === 'database') {
    const file = target.files[0];
    if (!file) return;
    if (file.size > 20 * 1024 * 1024 || !file.size) { toast('Choose a non-empty database file no larger than 20 MiB.'); target.value = ''; return; }
    if (!/\.(sqlite|sqlite3|db|sql)$/i.test(file.name)) { toast('Choose a .sqlite, .db or .sql file.'); target.value = ''; return; }
    if (draft.preset && /\.sql$/i.test(file.name)) { toast('Open Library only accepts a SQLite replacement database.'); target.value = ''; return; }
    if (!/\.sql$/i.test(file.name)) {
      const header = new TextDecoder().decode(await file.slice(0, 16).arrayBuffer());
      if (header !== 'SQLite format 3\0') { toast('This file does not have a valid SQLite header.'); target.value = ''; return; }
    }
    markWorldCustomized('database');
    uploads.set('database', file);
    draft.database.present = true;
    draft.databaseReplaced = true;
    bumpDraftRevision();
    render();
    toast('Database selected. The loader validates it against the scenario.');
    return;
  }

  if (target.dataset.upload === 'file') {
    const incoming = [...target.files];
    if (totalUploadBytes() + incoming.reduce((total, file) => total + file.size, 0) > 40 * 1024 * 1024) {
      toast('Total uploads cannot exceed 40 MiB; the server package limit is 50 MiB.');
      target.value = '';
      return;
    }
    if (incoming.length) markWorldCustomized('files');
    for (const file of incoming) {
      if (!file.size || file.size > 20 * 1024 * 1024) { toast('Each file must be non-empty and no larger than 20 MiB.'); continue; }
      const id = uid();
      uploads.set('file:' + id, file);
      draft.files.push({
        id, name: file.name, visibility: 'public', ownerId: draft.agents[0]?.id || '',
        readBy: allAgents(), accessMode: 'readonly', writeBy: noAgents(),
        autoStampActor: false, concurrency: 'none',
      });
    }
    if (incoming.length) bumpDraftRevision();
    target.value = '';
    render();
    return;
  }

  if (target.dataset.fileField) {
    const file = draft.files.find(entry => entry.id === target.dataset.id);
    if (!file) return;
    markWorldCustomized('files');
    bumpDraftRevision();
    const key = target.dataset.fileField;
    if (key === 'visibility') {
      file.visibility = target.value;
      if (file.visibility === 'private') {
        file.ownerId = file.ownerId || draft.agents[0]?.id || '';
        file.readBy = {all: false, names: [agentName(draft, file.ownerId)].filter(Boolean)};
      } else {
        file.readBy = allAgents();
      }
      render();
      return;
    }
    if (key === 'ownerId') {
      file.ownerId = target.value;
      file.readBy = {all: false, names: [agentName(draft, file.ownerId)].filter(Boolean)};
      render();
      return;
    }
    if (key === 'autoStampActor') file[key] = target.checked;
    else file[key] = target.value;
    if (key === 'accessMode') render();
    return;
  }

  if (target.dataset.workspaceField) {
    const workspace = draft.workspaces.find(entry => entry.id === target.dataset.id);
    if (!workspace) return;
    markWorldCustomized('workspaces');
    workspace[target.dataset.workspaceField] = target.value;
    bumpDraftRevision();
    if (target.dataset.workspaceField === 'mode') render();
    return;
  }

  if (target.dataset.workspaceSeed) {
    const workspace = draft.workspaces.find(entry => entry.id === target.dataset.workspaceSeed);
    if (!workspace) return;
    markWorldCustomized('workspaces');
    for (const file of target.files) {
      if (totalUploadBytes() + file.size > 40 * 1024 * 1024) {
        toast('Total uploads cannot exceed 40 MiB; the server package limit is 50 MiB.');
        break;
      }
      const path = (file.webkitRelativePath || file.name).replace(/^\/+/, '');
      if (!path || draft.workspaces.some(entry => entry.id === target.dataset.workspaceSeed && entry.seeds.some(seed => seed.path === path))) {
        continue;
      }
      workspace.seeds.push({path, file});
      uploads.set(`workspace:${workspace.id}:${path}`, file);
    }
    if (target.files.length) bumpDraftRevision();
    target.value = '';
    render();
    return;
  }

  if (target.dataset.databaseField) {
    markWorldCustomized('database');
    draft.database[target.dataset.databaseField] = target.value;
    bumpDraftRevision();
    if (target.dataset.databaseField === 'concurrency') render();
    return;
  }

  if (target.dataset.import === 'schema') {
    const file = target.files[0];
    if (!file) return;
    if (!file.size || file.size > 256 * 1024) { toast('Schema notes must be a non-empty text file no larger than 256 KiB.'); target.value = ''; return; }
    const text = await file.text();
    if (text.includes('\0')) { toast('Choose a text schema document.'); target.value = ''; return; }
    markWorldCustomized('database');
    draft.schemaNotes = text;
    bumpDraftRevision();
    render();
    return;
  }

  if (editing && target.closest('#editor-form') && (target.dataset.assignment !== undefined || target.hasAttribute('data-collect-file') || ['type', 'transport', 'concurrency', 'mode'].includes(target.name))) {
    editing.item = collectEditor();
    $('#editor-body').innerHTML = editorBody();
  }
});

document.addEventListener('submit', event => {
  // A form control named "id" shadows form.id, so match the element instead.
  if (event.target.matches && event.target.matches('#editor-form')) saveEditor(event);
  if (event.target.matches && event.target.matches('#save-form')) saveScenarioOrCase(event);
});

document.addEventListener('click', async event => {
  const button = event.target.closest('button');
  if (!button) return;

  if (button.hasAttribute('data-close')) {
    button.closest('dialog').close();
    return;
  }
  if (button.dataset.agentPage) {
    const directory = button.closest('#agent-directory, #group-directory');
    directory.outerHTML = agentsPage(button.dataset.agentPage === 'groups');
    $('[data-agent-page]').focus({preventScroll: true});
    return;
  }
  if (button.dataset.taskView) {
    selectTaskView(button.dataset.taskView);
    return;
  }
  if (button.dataset.step !== undefined) {
    step = Number(button.dataset.step);
    render();
    window.scrollTo({top: 0, behavior: 'smooth'});
    return;
  }
  if (button.dataset.edit) { openEditor(button.dataset.edit, button.dataset.id); return; }
  if (button.dataset.delete) { removeItem(button.dataset.delete, button.dataset.id); return; }
  if (button.dataset.removePayload) {
    draft.eventPayloads = draft.eventPayloads.filter(payload => payload.name !== button.dataset.removePayload);
    uploads.delete(`event:${button.dataset.removePayload}`);
    bumpDraftRevision();
    renderCustomCodeDialog();
    return;
  }
  if (button.dataset.removeSeed) {
    const workspace = draft.workspaces.find(entry => entry.id === button.dataset.removeSeed);
    if (workspace) {
      markWorldCustomized('workspaces');
      uploads.delete(`workspace:${workspace.id}:${button.dataset.path}`);
      workspace.seeds = workspace.seeds.filter(seed => seed.path !== button.dataset.path);
      bumpDraftRevision();
      render();
    }
    return;
  }
  if (button.dataset.error !== undefined) {
    const issue = validate(draft, uploads)[Number(button.dataset.error)];
    if (!issue) return;
    const kind = ['agents', 'groups', 'channels', 'tasks', 'events', 'fileCollections', 'workspaces', 'mounts', 'tables']
      .find(name => listFor(draft, name).some(item => item.id === issue.target));
    if (kind) { openEditor(kind, issue.target); return; }
    step = Math.min(3, Math.max(0, issue.step));
    render();
    const target = document.querySelector(`[data-root="${issue.target}"]`) || document.getElementById(issue.target);
    if (target) {
      const view = target.closest('.task-view');
      if (view) selectTaskView(view.id.slice('view-'.length));
      const details = target.closest('details');
      if (details) details.open = true;
      target.scrollIntoView({block: 'center'});
      target.focus();
    }
    return;
  }

  const act = button.dataset.action;
  if (!act) return;
  try {
    if (act === 'help') {
      $('#help-title').textContent = labels[step] + ' · Field Help';
      $('#help-options').innerHTML = pageHelp[step].map(([name, description]) => `<dt>${esc(name)}</dt><dd>${esc(description)}</dd>`).join('');
      $('#page-help').showModal();
    }
    if (act === 'custom-code') {
      renderCustomCodeDialog();
      $('#custom-code-error').hidden = true;
      $('#custom-code-dialog').showModal();
    }
    if (act === 'custom-code-template') await downloadTemplate();
    if (act === 'custom-code-download-current') {
      // Always regenerate from the current draft, so the download carries the
      // exact non-UI OVERRIDES that Defined in Code shows plus the full existing
      // WorldHandler source when one is active.
      const source = buildCurrentCustomCodePy(draft, uploads);
      download(new Blob([source], {type: 'text/x-python'}), 'scenario_custom_code.py');
      toast('Downloaded the current scenario as scenario_custom_code.py.');
    }
    if (act === 'custom-code-clear') {
      clearCustomCode(draft);
      resetCustomCodeState();
      bumpDraftRevision();
      renderCustomCodeDialog();
      render();
      toast('Custom Code and event payloads cleared. UI configuration is used.');
    }
    if (act === 'merge-cancel') {
      closeMergeConfirmDialog();
      toast('Custom Code upload cancelled. The draft is unchanged.');
    }
    if (act === 'merge-apply') applyPendingCustomCodeMerge();
    if (act === 'catalog') { catalog = true; render(); window.scrollTo({top: 0, behavior: 'smooth'}); }
    if (act === 'resume') { catalog = false; render(); window.scrollTo(0, 0); }
    if (act === 'toggle-cases') {
      const closing = button.getAttribute('aria-expanded') === 'true';
      if (closing) collapsedMatches.add(button.dataset.scenario);
      else collapsedMatches.delete(button.dataset.scenario);
      expandedScenario = closing ? null : button.dataset.scenario;
      renderCatalog();
      $(`[data-action="toggle-cases"][data-scenario="${CSS.escape(button.dataset.scenario)}"]`)?.focus({preventScroll: true});
    }
    if (act === 'open-scenario') await openScenario(button.dataset.scenario, button);
    if (act === 'open-case') await openScenario(button.dataset.scenario, button, button.dataset.case);
    if (act === 'open-library') await openLibraryFallback(button);
    if (act === 'save') await openSaveDialog();
    if (act === 'blank') {
      if (draft.title && !confirm('Creating a new scenario replaces the current draft. Continue?')) return;
      draft = emptyDraft();
      uploads = new Map();
      presetAssets = new Map();
      saveNotice = '';
      saveWarnings = [];
      catalog = false;
      step = 0;
      resetCustomCodeState();
      bumpDraftRevision();
      render();
      window.scrollTo(0, 0);
    }
    if (act === 'back') { step = Math.max(0, step - 1); render(); window.scrollTo({top: 0, behavior: 'smooth'}); }
    if (act === 'next') { step = Math.min(4, step + 1); render(); window.scrollTo({top: 0, behavior: 'smooth'}); }
    if (act === 'preview') {
      if (!guardCustomCodeSync()) return;
      const manifest = buildManifest(draft, uploads);
      $('#json-code').textContent = JSON.stringify(manifest, null, 2);
      $('#json-dialog').showModal();
    }
    if (act === 'download-json') {
      if (!guardCustomCodeSync()) return;
      download(new Blob([JSON.stringify(buildManifest(draft, uploads), null, 2)], {type: 'application/json'}), 'scenario.json');
    }
    if (act === 'export') {
      if (!guardCustomCodeSync()) return;
      const problems = validate(draft, uploads);
      if (problems.length) {
        toast(problems[0].message);
        return;
      }
      button.disabled = true;
      try {
        const bytes = await buildPackageBytes(draft, uploads, presetAssets);
        download(new Blob([bytes], {type: 'application/zip'}), `${(draft.title || 'scenario').replace(/[^A-Za-z0-9_-]+/g, '_') || 'scenario'}-package.zip`);
        toast('Scenario package downloaded.');
      } finally {
        button.disabled = false;
      }
    }
    if (act === 'remove-database') {
      markWorldCustomized('database');
      uploads.delete('database');
      draft.database.present = Boolean(draft.preset);
      draft.databaseReplaced = false;
      bumpDraftRevision();
      render();
    }
    if (act === 'reset-database') {
      markWorldCustomized('database');
      const path = draft.database.sourcePath;
      const source = path ? presetAssets.get(path) : null;
      if (source) {
        const name = path.split('/').pop() || 'database.sqlite';
        uploads.set('database', typeof File === 'function' ? new File([source], name) : {
          name, size: source.length,
          async arrayBuffer() { return source.buffer.slice(source.byteOffset, source.byteOffset + source.byteLength); },
        });
        draft.database.present = true;
        draft.databaseReplaced = false;
      }
      bumpDraftRevision();
      render();
    }
    if (act === 'remove-file') {
      markWorldCustomized('files');
      const removed = draft.files.find(file => file.id === button.dataset.id);
      uploads.delete('file:' + button.dataset.id);
      draft.files = draft.files.filter(file => file.id !== button.dataset.id);
      // Prune the matching residual key too: a non-UI rule attached to a
      // deleted file must never resurrect it in scenario.json.
      if (removed) pruneCustomCodeResidual(draft, 'files', removed.itemId || removed.name);
      bumpDraftRevision();
      render();
    }
    if (act === 'remove-workspace') {
      markWorldCustomized('workspaces');
      const workspace = draft.workspaces.find(entry => entry.id === button.dataset.id);
      for (const seed of workspace?.seeds || []) uploads.delete(`workspace:${workspace.id}:${seed.path}`);
      draft.workspaces = draft.workspaces.filter(entry => entry.id !== button.dataset.id);
      if (workspace) pruneCustomCodeResidual(draft, 'workspaces', workspace.id);
      bumpDraftRevision();
      render();
    }
  } catch (error) {
    toast('The action did not complete: ' + error.message);
    button.disabled = false;
  }
});

function removeItem(kind, id) {
  if (!id) return;
  if (draft.preset && ['agents', 'channels'].includes(kind)) {
    toast('The packaged example keeps its agent and channel identities. Edit members and roles instead.');
    return;
  }
  if (draft.preset && kind === 'groups') {
    const presetGroups = new Set((draft.preset?.config?.agents || []).flatMap(agent => agent.groups || []));
    const group = draft.groups.find(candidate => candidate.id === id);
    if (group && presetGroups.has(group.name)) {
      toast('This group belongs to the packaged example. Edit agent membership or add a new group instead.');
      return;
    }
  }
  const item = listFor(draft, kind).find(candidate => candidate.id === id);
  if (!item) return;
  const references = referencesFor(kind, id);
  if (references.length) {
    toast(`Still referenced by: ${references.join(', ')}. Change those entries first.`);
    return;
  }
  if (kind === 'tasks' && $('#editor').open) $('#editor').close();
  if (kind === 'tasks' && draft.galleryTasks) draft.galleryTasks = draft.galleryTasks.filter(task => task.id !== id);
  assignList(draft, kind, listFor(draft, kind).filter(candidate => candidate.id !== id));
  if (WORLD_KINDS.has(kind)) markWorldCustomized(kind);
  // Deleting a table rule, file collection, file, workspace or mount also
  // removes its residual non-UI rule so the deleted entity cannot resurrect.
  const identifier = kind === 'tables' || kind === 'mounts' ? item.name : (item.itemId || item.id);
  if (identifier) pruneCustomCodeResidual(draft, kind, identifier);
  if (kind === 'agents') {
    draft.agents.forEach(agent => { agent.groups = (agent.groups || []).filter(groupId => draft.groups.some(group => group.id === groupId)); });
  }
  bumpDraftRevision();
  render();
  toast(`${kindLabels[kind]} removed.`);
}

function referencesFor(kind, id) {
  const item = listFor(draft, kind).find(candidate => candidate.id === id);
  const references = [];
  if (!item) return references;
  const hasName = (selection, name) => selection && !selection.all && (selection.names || []).includes(name);
  if (kind === 'groups') {
    for (const agent of draft.agents) if ((agent.groups || []).includes(id)) references.push(agent.name);
    for (const channel of draft.channels) if (hasName(channel.access, item.name)) references.push('#' + channel.name);
    for (const task of draft.libraryTasks || []) {
      if ((task.eligible || []).some(selector => selector === item.name || selector === `group:${item.name}`)) references.push(task.title);
    }
  }
  if (kind === 'agents' || kind === 'groups') {
    const name = item.name;
    const selections = [];
    for (const file of draft.files) selections.push([file.readBy, 'file ' + file.name], [file.writeBy, 'file ' + file.name]);
    for (const collection of draft.fileCollections) {
      selections.push([collection.read, 'collection ' + collection.id], [collection.create, 'collection ' + collection.id], [collection.write, 'collection ' + collection.id]);
    }
    for (const workspace of draft.workspaces) selections.push([workspace.access, 'workspace ' + workspace.id]);
    for (const mount of draft.mounts) selections.push([mount.access, 'mount ' + mount.name]);
    for (const [selection, label] of selections) if (hasName(selection, name) && !references.includes(label)) references.push(label);
  }
  if (kind === 'agents') {
    for (const channel of draft.channels) if (hasName(channel.access, item.name)) references.push('#' + channel.name);
    for (const task of draft.tasks) if (task.assignment === 'direct' && task.assigneeId === id) references.push(task.title);
    for (const event of draft.events) {
      if (isAgentEvent(event.type) && event.agentId === id) references.push(eventTitle(event));
      if (event.type === 'task_create' && event.assignment === 'direct' && event.assigneeId === id) references.push(eventTitle(event));
    }
  }
  if (kind === 'tasks' || kind === 'events') {
    if (kind === 'tasks') {
      for (const event of draft.events) if (event.type === 'task_update' && event.taskId === id) references.push(eventTitle(event));
    }
  }
  return references;
}

// ---------------------------------------------------------------------------
// Boot
// ---------------------------------------------------------------------------

// Native close and ESC both arrive here, so a dismissed conflict dialog can
// never leave a pending merge (and its busy guard) behind.
const mergeConfirmDialog = $('#merge-confirm-dialog');
if (mergeConfirmDialog) {
  mergeConfirmDialog.addEventListener('close', () => { pendingCustomCodeMerge = null; });
  mergeConfirmDialog.addEventListener('cancel', () => { pendingCustomCodeMerge = null; });
}

window.addEventListener('focus', () => {
  if (!catalog && step === 4) runApi?.recheck();
});
render();
refreshCatalog().then(async scenarios => {
  if (!catalog) return;
  renderCatalog();
  const runId = location.hash.match(/^#run\/([A-Za-z0-9_-]{1,64})$/)?.[1];
  if (runId) {
    try {
      const run = await readJson(await fetch('/api/runs/' + runId));
      if (!catalog) return;
      const [name, caseName] = (run.scenario || '').split('/');
      const scenario = scenarios?.find(entry => entry.name === name);
      if (!scenario || (caseName && !scenario.cases?.some(entry => entry.name === caseName))) {
        toast('This run’s scenario is no longer available in Quick Start.');
        return;
      }
      await openScenario(name, null, caseName, 4);
      if (run.worker_active) runApi?.watch(runId);
    } catch (error) {
      toast(error.message);
    }
    return;
  }
  // Guide links open a preset for review. Only Start can submit a run.
  if (location.hash === '#open-library/run' && scenarios?.some(s => s.name === 'openlibrary_sampled')) {
    openScenario('openlibrary_sampled', null, null, 4);
  }
});
detectBackend();
