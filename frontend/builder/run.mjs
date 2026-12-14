import {displayAgentName} from './agent-labels.mjs';
// Run step: environment selection, the live run status bar and the
// per-Scenario Run Artifact Manager.  Every saved run keeps a Chat
// page (/runs/<id>/chat.html), a Trace page (/runs/<id>/trace.html) and
// a downloadable bundle; the whole bundle can be deleted from here.

const esc = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[char]));
const stateLabels = {
  queued: 'Queued', initializing: 'Preparing environment', running: 'Running', finalizing: 'Saving results',
  completed: 'Completed', incomplete: 'Incomplete', failed: 'Failed', cancelled: 'Stopped',
  unknown: 'Unknown',
};
const ACTIVE_STATUSES = new Set(['queued', 'initializing', 'running', 'finalizing']);
let current = null, timer = null, last = null, health = null, busy = false;
let submitted = false;
let runtimeOptions = null, runtimeLocked = false;
let choice = {harness: 'pi', provider: 'deepseek', model: ''};
let durationPreset = '600', customMinutes = '';
let runFilter = 'scenario';
let expandedRun = null;
let savedRuns = [];
let runsLoading = false;
let runsError = '';
let deletePending = '';
const stopping = new Set();
const stopButton = id => `<button type="button" data-run-action="stop" data-run-id="${esc(id)}" ${stopping.has(id) ? 'disabled' : ''}>${stopping.has(id) ? 'Stopping…' : 'Stop Run'}</button>`;

const formatSize = bytes => {
  const value = Number(bytes) || 0;
  if (value <= 0) return '0 KB';
  if (value < 1024) return value + ' B';
  if (value < 1024 * 1024) return (value / 1024).toFixed(1) + ' KB';
  return (value / (1024 * 1024)).toFixed(1) + ' MB';
};

const formatWhen = value => {
  if (!value) return 'No timestamp';
  const moment = new Date(value);
  if (Number.isNaN(moment.getTime())) return String(value);
  return moment.toLocaleString();
};

const taskCount = run => {
  const summary = run?.selected_tasks || run?.task_summary;
  if (summary && Number.isFinite(Number(summary.done)) && Number.isFinite(Number(summary.total))) {
    return {done: Number(summary.done), total: Number(summary.total)};
  }
  return {done: 0, total: 0};
};

const modelLabel = run => {
  const model = run?.model;
  if (!model || typeof model !== 'object') return '';
  return [model.harness, model.provider, model.model].filter(Boolean).join(' / ');
};

export function runPanel() {
  return `<div id="run-console">
<ol id="connection" class="run-steps" role="list" aria-label="Run setup">
  <li class="run-step">
    <span class="run-number" aria-hidden="true">1</span>
    <div class="run-config">
      <h3 id="configure-state" aria-live="polite">configure</h3>
      <div class="run-inputs" id="runtime-picker">
        <label class="field"><span>Harness</span>
          <select id="harness" name="harness" disabled>
            <option value="pi">Pi</option>
            <option value="dsh">dsh</option>
          </select>
        </label>
        <div id="model-options" hidden>
          <label class="field"><span>Model provider</span><select id="model-provider"></select></label>
          <label class="field"><span>Model</span><select id="model-name"></select></label>
        </div>
      </div>
      <div class="run-inputs">
        <label class="field" id="key-field"><span id="model-key-label">DeepSeek API Key</span><input id="model-key" type="password" autocomplete="off" placeholder="Enter your API key" aria-describedby="provider-note"></label>
        <div class="field">
          <span><label for="run-duration">Time limit</label></span>
          <div class="duration-controls">
            <select id="run-duration">
              <option value="300">5 minutes</option>
              <option value="600" selected>10 minutes</option>
              <option value="1800">30 minutes</option>
              <option value="3600">60 minutes</option>
              <option value="custom">Custom</option>
            </select>
            <label class="duration-input" hidden>
              <input id="custom-minutes" type="number" min="1" max="60" step="1" required disabled
                inputmode="numeric" placeholder="1–60" aria-label="Duration in minutes" aria-describedby="duration-error">
              <span>min</span>
            </label>
          </div>
          <div id="duration-error" role="status" hidden>Enter a whole number from 1 to 60.</div>
        </div>
      </div>
      <p id="provider-note" class="hint"></p>
      <p id="runtime-bindings" class="hint"></p>
    </div>
  </li>
  <li class="run-step">
    <span class="run-number" aria-hidden="true">2</span>
    <div class="run-actions">
      <button type="button" class="check-environment" data-run-action="health" aria-live="polite" aria-describedby="environment-issues">Environment</button>
      <div id="environment-issues" role="status" hidden>
        <div id="environment"></div>
        <span id="handler-notice" hidden></span>
        <a id="run-help" href="user-guide.html#troubleshooting" target="_blank" rel="noopener">Troubleshooting ↗</a>
      </div>
    </div>
  </li>
  <li class="run-step">
    <span class="run-number" aria-hidden="true">3</span>
    <div class="run-actions">
      <button type="button" class="primary" data-run-action="start" disabled>
        <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true"><path fill="currentColor" d="M3 2.7a1 1 0 0 1 1.52-.85l8.7 5.3a1 1 0 0 1 0 1.7l-8.7 5.3A1 1 0 0 1 3 13.3Z"/></svg>
        Start
      </button>
      <span id="run-message" role="status"></span>
    </div>
  </li>
</ol>
<section id="live-run" class="live-run" hidden aria-live="polite"></section>
<section class="block run-artifacts">
  <div class="block-head">
    <div class="history-heading">
      <h3>Run History</h3>
      <button type="button" class="history-refresh" data-run-action="runs-refresh" aria-label="Refresh run history" aria-controls="run-list">
        <svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
          <path d="M20 10a8.3 8.3 0 1 0-.9 6M20 4v6h-6"/>
        </svg>
        <span aria-hidden="true">Refresh run history</span>
      </button>
    </div>
    <div class="run-filters" role="group" aria-label="Run history views">
      <button type="button" data-run-filter="scenario" aria-controls="run-list">Current</button>
      <button type="button" data-run-filter="all" aria-controls="run-list">All Runs</button>
    </div>
  </div>
  <div id="run-list"><p class="muted small">Loading saved runs...</p></div>
</section></div>`;
}

function renderRuntime() {
  const harness = document.querySelector('#harness'), provider = document.querySelector('#model-provider');
  if (!harness || !runtimeOptions) return;
  document.querySelector('#runtime-picker').hidden = runtimeLocked;
  harness.disabled = runtimeLocked;
  harness.value = choice.harness;
  const spec = runtimeOptions.harnesses.find(item => item.id === choice.harness);
  const fixedModel = choice.harness === 'dsh' && !spec.models?.length;
  document.querySelector('#model-options').hidden = runtimeLocked || fixedModel;
  const allowed = spec.providers;
  if (!allowed.includes(choice.provider)) choice.provider = allowed[0];
  provider.innerHTML = allowed.map(id => `<option value="${esc(id)}">${esc(runtimeOptions.providers[id].label)}</option>`).join('');
  provider.value = choice.provider;
  provider.disabled = allowed.length === 1;
  const models = choice.harness === 'dsh' ? spec.models || [] : runtimeOptions.providers[choice.provider].models;
  if (!models.includes(choice.model)) choice.model = models[0] || '';
  document.querySelector('#model-name').innerHTML = models.map(id => `<option value="${esc(id)}">${esc(id)}</option>`).join('');
  document.querySelector('#model-name').value = choice.model;
  const note = runtimeOptions.providers[choice.provider].note;
  document.querySelector('#provider-note').textContent = runtimeLocked ? '' : note || '';
  document.querySelector('#model-key-label').textContent = runtimeLocked ? 'DeepSeek API Key (dsh)' : runtimeOptions.providers[choice.provider].label + ' API Key';
  const key = document.querySelector('#model-key');
  key.disabled = runtimeLocked && health?.requires_api_key === false;
  document.querySelector('#key-field').hidden = key.disabled;
}

function runtimePayload() {
  return runtimeLocked ? undefined : {
    ...choice,
    model: document.querySelector('#model-name').value,
  };
}

async function api(path, body, method) {
  const options = body || method === 'DELETE' ? {
    method: method || 'POST',
    headers: {'Content-Type': 'application/json', 'X-Quickstart-Request': '1'},
    body: body ? JSON.stringify(body) : undefined,
  } : undefined;
  const response = await fetch(path, options);
  let data;
  try {
    data = await response.json();
  } catch {
    throw Error('Open this page through the backend: python3 -m trulab.web');
  }
  if (response.status === 503 && data.ready === false) {
    throw Object.assign(Error(data.error), {environmentChanged: true});
  }
  if (!response.ok) throw Error(data.error || 'The request failed.');
  return data;
}

function message(text) {
  const element = document.querySelector('#run-message');
  if (element) element.textContent = text;
}

let healthVersion = 0;

function renderHandlerNotice(hasHandler) {
  const element = document.querySelector('#handler-notice');
  if (!element) return;
  if (hasHandler && health && health.capabilities && health.capabilities.custom_handler === false) {
    element.hidden = false;
    element.textContent = 'Custom handlers are disabled on this server. This scenario needs one to run.';
    return;
  }
  element.hidden = true;
  element.textContent = '';
}

function configurationReady() {
  const key = document.querySelector('#model-key').value.trim();
  const validKey = health?.requires_api_key === false ||
    (/^[!-~]{10,4096}$/.test(key) && (choice.provider !== 'deepseek' || key.startsWith('sk-')));
  return runtimeOptions && validKey && document.querySelector('#custom-minutes').validity.valid;
}

function updateRunControls() {
  const start = document.querySelector('[data-run-action="start"]');
  if (!start) return;
  const check = document.querySelector('[data-run-action="health"]');
  const issues = Boolean(document.querySelector('#environment').textContent) || !document.querySelector('#handler-notice').hidden;
  const ready = health?.ready && !issues;
  const active = submitted && (busy || last?.worker_active);
  const configured = Boolean(active || configurationReady());
  const title = document.querySelector('#configure-state');
  title.dataset.state = configured ? 'passed' : 'pending';
  title.textContent = configured ? '✓ configure' : 'configure';
  const started = active && last && !['queued', 'initializing'].includes(last.status);
  start.dataset.state = started ? 'passed' : 'pending';
  start.disabled = busy || active || !ready || !configured;
  start.lastChild.textContent = started ? '✓ Started' : active ? 'Starting…' : 'Start';
  document.querySelector('#environment-issues').hidden = !issues;
  check.dataset.state = issues ? 'failed' : ready ? 'passed' : 'checking';
  check.disabled = check.dataset.state === 'checking';
  check.textContent = check.disabled ? 'Environment…' : ready ? '✓ Environment' : 'Environment';
}

async function checkHealth(hasHandler = () => false) {
  health = null;
  document.querySelector('#environment')?.replaceChildren();
  renderHandlerNotice(false);
  updateRunControls();
  const version = ++healthVersion;
  message('');
  try {
    const query = runtimeLocked ? '' : '?harness=' + encodeURIComponent(choice.harness);
    const signal = AbortSignal.timeout(8000);
    let response = await fetch('/api/health' + query, {signal});
    // Operator-managed servers reject harness overrides and report their own bindings.
    const checkBindings = response.status === 422 && !runtimeLocked;
    if (checkBindings) response = await fetch('/api/health', {signal});
    if (response.status === 404) throw Error('Start the backend from the project root: python3 -m trulab.web --port 8766, then open http://localhost:8766/quick-start.html');
    if (!response.ok) throw Error('The environment check failed. Confirm the web service is running.');
    const result = await response.json();
    if (version !== healthVersion) return;
    if (checkBindings && !result.runtime_locked) throw Error('The server could not check the selected harness.');
    health = result;
    runtimeOptions = health.runtime_options;
    runtimeLocked = health.runtime_locked === true;
    if (!runtimeOptions) throw Error('Restart the web service to enable harness selection.');
    renderRuntime();
    const bindings = document.querySelector('#runtime-bindings');
    if (bindings) bindings.textContent = runtimeLocked ? Object.entries(health.runtimes || {}).map(([name, kind]) => name + ': ' + kind).join(' · ') : '';
    const environment = document.querySelector('#environment');
    if (environment) {
      const missing = health.checks.filter(check => !check.ok).map(check => check.name);
      if (missing.length) {
        environment.innerHTML = '<strong>Missing</strong>' + missing.map(name =>
          `<span class="missing-item">${esc(name)}</span>`).join('');
      } else {
        environment.textContent = health.ready ? '' : 'The server is not ready to run this scenario.';
      }
    }
    renderHandlerNotice(hasHandler());
  } catch (error) {
    if (version === healthVersion) {
      health = null;
      const environment = document.querySelector('#environment');
      if (environment) environment.textContent = error.name === 'TimeoutError' ? 'The check timed out. Confirm the web service is still running.' : error.message;
    }
  } finally {
    if (version === healthVersion) updateRunControls();
  }
}

function scenarioRef(getScenarioRef) {
  if (typeof getScenarioRef !== 'function') return null;
  const value = getScenarioRef();
  return typeof value === 'string' && value.trim() ? value.trim() : null;
}

const count = n => Number.isSafeInteger(n) ? n.toLocaleString('en-US') : '—';

export function renderUsage(run, live = false) {
  const u = run.usage;
  const fields = [['Uncached input', u?.input_tokens], ['Cache read', u?.cache_read_tokens],
    ['Cache write', u?.cache_write_tokens], ['Output', u?.output_tokens]];
  const available = fields.filter(([, n]) => Number.isSafeInteger(n));
  const hasTotal = Number.isSafeInteger(u?.total_tokens);
  if (!hasTotal && !available.length) return '<div class="run-meter muted">Token usage unavailable</div>';
  const headline = `<strong>${hasTotal ? count(u.total_tokens) + ' tokens' : 'Token usage'}</strong>
    ${available.map(([name, n]) => `<span>${name} <b>${count(n)}</b></span>`).join('')}
    ${u.partial ? '<span class="meter-warning">Partial data</span>' : ''}`;
  if (live) return `<div class="run-meter">${headline}</div>`;
  const agents = new Map((Array.isArray(run.agents) ? run.agents : []).map(a => [a.id, a.name]));
  const row = (name, item) => `<tr><th scope="row">${esc(name)}</th>
    <td>${count(item.metered)} / ${count(item.records)}</td>
    <td>${count(item.input_tokens)}</td><td>${count(item.cache_read_tokens)}</td>
    <td>${count(item.cache_write_tokens)}</td><td>${count(item.output_tokens)}</td>
    <td>${count(item.total_tokens)}</td></tr>`;
  return `<details class="usage-details"><summary><span class="run-meter">${headline}</span></summary>
    <p class="hint">Token counts available for ${count(u.metered)} of ${count(u.records)} records.
    Attempts without a response: ${count(u.missing_attempts)}.</p>
    <div class="usage-scroll"><table><thead><tr><th>Breakdown</th><th>Coverage</th><th>Uncached input</th><th>Cache read</th>
    <th>Cache write</th><th>Output</th><th>Total tokens</th></tr></thead>
    <tbody>${row('Run', u)}
    ${Object.entries(u.by_agent || {}).map(([id, item]) => row('Agent · ' + displayAgentName(run.scenario, agents.get(id) || id), item)).join('')}
    ${Object.entries(u.by_model || {}).map(([id, item]) => row('Model · ' + id, item)).join('')}
    ${Object.entries(u.by_task || {}).map(([id, item]) => row(id === 'unknown' ? 'No linked task' : 'Task · ' + id, item)).join('')}
    </tbody></table></div></details>`;
}

function renderLiveBar() {
  const host = document.querySelector('#live-run');
  if (!host) return;
  const saving = last && (last.status === 'finalizing' || (last.worker_active && ['completed', 'incomplete'].includes(last.status)));
  const active = last && (saving || ACTIVE_STATUSES.has(last.status));
  if (!active) {
    host.hidden = true;
    host.innerHTML = '';
    return;
  }
  const running = taskCount(last);
  const model = modelLabel(last);
  const failures = (last.events || []).filter(e => e.type === 'operation.failed' && e.data?.error_type === 'HarnessError');
  const warning = failures.length && !running.done
    ? '<p class="notice">An agent failed to finish a turn. Open Trace before retrying.</p>' : '';
  host.hidden = false;
  const content = `<div class="live-run-head">
    <span class="status-badge status-${esc(last.status)}">${esc(saving ? stateLabels.finalizing : stateLabels[last.status] || last.status)}</span>
    <strong class="live-run-id">${esc(last.run_id)}</strong>
    ${model ? `<span class="live-run-model">${esc(model)}</span>` : ''}
    <span class="live-run-tasks">${running.done} / ${running.total} tasks</span>
  </div>
  ${last.message ? `<p class="notice">${esc(last.message)}</p>` : ''}
  ${warning}
  <div class="live-run-actions">
    ${resultLinks(last.run_id)}
    ${last.worker_active && !saving ? stopButton(last.run_id) : ''}
  </div>
  ${renderUsage(last, true)}`;
  // Keep the Stop button under the pointer during routine status polls.
  if (host.firstElementChild && host.renderedRun === content) return;
  host.innerHTML = content;
  host.renderedRun = content;
}

function resultLinks(id) {
  return `<a class="run-link" href="/runs/${esc(id)}/chat.html" target="_blank" rel="noopener">Chat</a>
    <a class="run-link" href="/runs/${esc(id)}/trace.html" target="_blank" rel="noopener">Trace</a>`;
}

export function runEntry(run, compact, open = false) {
  const id = esc(run.run_id);
  const label = `<strong class="run-id">${id}</strong>`;
  const time = `<time class="run-time" datetime="${esc(run.updated_at || '')}">${esc(formatWhen(run.updated_at))}</time>`;
  const row = compact ? `<button type="button" class="run-row" data-run-details="${id}"
    aria-expanded="${open}" aria-controls="details-${id}">${label}${time}</button>` : '';
  return `<article class="${compact ? 'run-entry' : 'run-card'}" id="run/${id}">
    ${row}<div id="details-${id}" class="run-details" ${compact && !open ? 'hidden' : ''}>
      ${compact && !open ? '' : runDetails(run, compact ? '' : label, compact ? '' : time)}
    </div>
  </article>`;
}

function runDetails(run, label = '', time = '') {
  const running = taskCount(run);
  const exit = run.exit_reason === 'converged' ? 'Converged'
    : run.exit_reason === 'duration_limit' ? 'Time limit reached' : '';
  const others = (Array.isArray(run.files) ? run.files : [])
    .filter(file => file && file.name !== 'artifacts/chat.html' && file.name !== 'artifacts/trace.html');
  const deleteDisabled = Boolean(run.worker_active) || deletePending === run.run_id;
  return `<div class="run-card-head">${label}<span class="status-badge status-${esc(run.status)}">${esc(stateLabels[run.status] || run.status)}</span>${run.scenario ? `<span class="chip run-scenario">${esc(run.scenario)}</span>` : ''}<span class="run-tasks">${running.done} / ${running.total} tasks</span>${exit ? `<span class="run-tasks">${exit}</span>` : ''}<span class="run-size">${esc(formatSize(run.size_bytes))}</span>${time}</div>
    <div class="run-card-actions">
      ${resultLinks(run.run_id)}
      ${run.worker_active && run.status === 'running' && run.run_id !== current ? stopButton(run.run_id) : ''}
      <button type="button" class="danger" data-delete-run="${esc(run.run_id)}" ${deleteDisabled ? 'disabled' : ''}>Delete Run</button>
    </div>
    ${renderUsage(run)}
    <details class="run-files"><summary><strong>${count(others.length)} ${others.length === 1 ? 'file' : 'files'}</strong></summary>
      ${others.length ? `<ul>${others.map(file => `<li><a href="${esc(file.url)}" download="${esc(String(file.name).split('/').pop())}">${esc(file.name)}</a><span>${esc(formatSize(file.size_bytes))}</span></li>`).join('')}</ul>` : '<p class="muted small">No files to download.</p>'}
    </details>`;
}

function renderRuns(getScenarioRef) {
  const host = document.querySelector('#run-list');
  if (!host) return;
  const ref = scenarioRef(getScenarioRef);
  const returningId = location.hash.slice(1);
  if (!runsLoading && returningId.startsWith('run/')) {
    const target = savedRuns.find(run => 'run/' + run.run_id === returningId);
    if (target) {
      runFilter = ref && target.scenario === ref ? 'scenario' : 'all';
      expandedRun = runFilter === 'all' ? target.run_id : null;
    }
  }
  const compact = runFilter === 'all';
  const visible = compact ? savedRuns : savedRuns.filter(run => run.scenario === ref);
  host.classList.toggle('compact', compact);
  for (const button of document.querySelectorAll('[data-run-filter]')) {
    button.setAttribute('aria-pressed', String(button.dataset.runFilter === runFilter));
    button.disabled = button.dataset.runFilter === 'scenario' && !ref;
  }
  document.querySelector('.history-refresh').disabled = runsLoading;
  host.setAttribute('aria-busy', String(runsLoading));
  if (runsLoading) {
    host.innerHTML = '<p class="muted small">Loading saved runs...</p>';
    return;
  }
  if (runsError) {
    host.innerHTML = `<p class="error-list">${esc(runsError)}</p>`;
    return;
  }
  host.innerHTML = visible.length
    ? visible.map(run => runEntry(run, compact, run.run_id === expandedRun)).join('')
    : `<p class="empty">${savedRuns.length ? 'No runs here yet. Select All Runs to see other runs.' : 'No runs yet.'}</p>`;
  const returning = document.getElementById(location.hash.slice(1));
  if (returning && host.contains(returning) && returning.matches('.run-card, .run-entry')) {
    returning.scrollIntoView({block: 'center'});
    history.replaceState(null, '', location.pathname + location.search);
  }
}

async function loadRuns(getScenarioRef) {
  if (!scenarioRef(getScenarioRef)) runFilter = 'all';
  runsLoading = true;
  runsError = '';
  renderRuns(getScenarioRef);
  try {
    const data = await api('/api/runs');
    savedRuns = Array.isArray(data.runs) ? data.runs : [];
  } catch (error) {
    savedRuns = [];
    runsError = error.message;
  } finally {
    runsLoading = false;
    renderRuns(getScenarioRef);
  }
}

async function deleteRun(runId, getScenarioRef) {
  if (!runId) return;
  if (!confirm(`Delete Run ${runId}? This removes the whole run bundle: chat page, Trace page, trace data and every artifact. It cannot be undone.`)) return;
  deletePending = runId;
  renderRuns(getScenarioRef);
  try {
    await api('/api/runs/' + encodeURIComponent(runId), null, 'DELETE');
    if (current === runId) {
      current = null;
      last = null;
      clearTimeout(timer);
      renderLiveBar();
    }
    message('Run ' + runId + ' was deleted.');
    await loadRuns(getScenarioRef);
  } catch (error) {
    message(error.message);
  } finally {
    deletePending = '';
    renderRuns(getScenarioRef);
  }
}

async function poll(getScenarioRef) {
  clearTimeout(timer);
  if (!current) return;
  const id = current;
  try {
    const result = await api('/api/runs/' + id);
    if (current !== id) return;
    last = result;
    if (!last.worker_active) submitted = false;
    updateRunControls();
    renderLiveBar();
    if (last.worker_active || ACTIVE_STATUSES.has(last.status)) timer = setTimeout(() => poll(getScenarioRef), 1500);
    else {
      if (stopping.delete(id)) message(last.status === 'cancelled' ? 'Run stopped.' : stateLabels[last.status] || last.status);
      await loadRuns(getScenarioRef);
    }
  } catch (error) {
    message(error.message);
    timer = setTimeout(() => poll(getScenarioRef), 5000);
  }
}

export function mountRun(getPayload, hasCustomHandler = () => false, getScenarioRef = () => null) {
  if (!document.querySelector('#run-console')) return null;
  const duration = document.querySelector('#run-duration');
  const minutes = document.querySelector('#custom-minutes');
  const durationError = document.querySelector('#duration-error');
  function showDurationError(show) {
    durationError.hidden = !show;
    minutes.setAttribute('aria-invalid', String(show));
  }
  function syncDuration() {
    const custom = duration.value === 'custom';
    minutes.disabled = !custom;
    minutes.closest('label').hidden = !custom;
    showDurationError(false);
  }
  duration.value = durationPreset;
  minutes.value = customMinutes;
  syncDuration();
  duration.onchange = () => {
    durationPreset = duration.value;
    syncDuration();
    updateRunControls();
    if (!minutes.disabled) {
      minutes.focus();
      minutes.select();
    }
  };
  minutes.oninput = () => {
    customMinutes = minutes.value;
    showDurationError(!minutes.validity.valid);
  };
  renderRuntime();
  checkHealth(hasCustomHandler);
  runFilter = scenarioRef(getScenarioRef) ? 'scenario' : 'all';
  expandedRun = null;
  renderLiveBar();
  loadRuns(getScenarioRef);
  document.querySelector('#run-console').oninput = event => {
    if (event.target.id === 'model-name') choice.model = event.target.value;
    if (event.target.closest('.run-config')) {
      submitted = false;
      updateRunControls();
    }
  };
  document.querySelector('#run-console').onchange = event => {
    if (event.target.name === 'harness' || event.target.id === 'model-provider') {
      if (!runtimeOptions) return;
      if (event.target.name === 'harness') choice.harness = event.target.value;
      choice.provider = event.target.id === 'model-provider' ? event.target.value : 'deepseek';
      choice.model = runtimeOptions.providers[choice.provider].model;
      document.querySelector('#model-key').value = '';
      health = null;
      renderRuntime();
      checkHealth(hasCustomHandler);
    } else if (event.target.id === 'model-name') {
      choice.model = event.target.value.trim();
    }
  };
  if (last) {
    renderLiveBar();
    if (last.worker_active) poll(getScenarioRef);
  }
  document.querySelector('#run-console').onclick = async event => {
    const element = event.target.closest('button');
    if (!element) return;
    try {
      if (element.dataset.runFilter) {
        if (runFilter === element.dataset.runFilter) return;
        runFilter = element.dataset.runFilter;
        expandedRun = null;
        renderRuns(getScenarioRef);
        return;
      }
      if (element.dataset.runDetails) {
        const id = element.dataset.runDetails;
        const run = savedRuns.find(item => item.run_id === id);
        if (!run) return;
        const opening = expandedRun !== id;
        const previous = document.querySelector('.run-row[aria-expanded="true"]');
        if (previous) {
          previous.setAttribute('aria-expanded', 'false');
          previous.nextElementSibling.hidden = true;
          previous.nextElementSibling.replaceChildren();
        }
        expandedRun = opening ? id : null;
        if (opening) {
          element.nextElementSibling.innerHTML = runDetails(run);
          element.nextElementSibling.hidden = false;
          element.setAttribute('aria-expanded', 'true');
          element.scrollIntoView({block: 'nearest'});
        }
        return;
      }
      if (element.dataset.deleteRun) {
        await deleteRun(element.dataset.deleteRun, getScenarioRef);
        return;
      }
      switch (element.dataset.runAction) {
        case 'health':
          await checkHealth(hasCustomHandler);
          break;
        case 'runs-refresh':
          await loadRuns(getScenarioRef);
          break;
        case 'start': {
          if (busy || !health?.ready) return;
          if (!minutes.checkValidity()) {
            showDurationError(true);
            minutes.focus();
            return;
          }
          const durationSeconds = duration.value === 'custom' ? minutes.valueAsNumber * 60 : Number(duration.value);
          if (!runtimeOptions) {
            message('Check the environment first to load the available harnesses.');
            return;
          }
          const payload = await getPayload(durationSeconds);
          if (!payload) return;
          if (payload.hasHandler && health?.capabilities?.custom_handler === false) {
            renderHandlerNotice(true);
            updateRunControls();
            return;
          }
          const input = document.querySelector('#model-key');
          const key = input.value.trim();
          if (!key && health?.requires_api_key !== false) {
            message('Enter your API key.');
            input.focus();
            return;
          }
          const runtime = runtimePayload();
          busy = true;
          element.disabled = true;
          message('Submitting...');
          try {
            const body = {
              api_key: key,
              duration: durationSeconds,
              runtime,
              scenario_ref: getScenarioRef(),
              ...(payload.package_zip_base64
                ? {package_zip_base64: payload.package_zip_base64}
                : {manifest: payload.manifest, database: payload.database || null}),
            };
            const result = await api('/api/runs', body);
            current = result.run_id;
            last = null;
            submitted = true;
            input.value = '';
            updateRunControls();
            message('Run ' + current + ' was created.');
            await poll(getScenarioRef);
            await loadRuns(getScenarioRef);
          } finally {
            busy = false;
            updateRunControls();
          }
          break;
        }
        case 'stop': {
          const id = element.dataset.runId;
          if (!id || stopping.has(id)) break;
          stopping.add(id);
          element.disabled = true;
          element.textContent = 'Stopping…';
          message('Stopping the run...');
          try {
            await api('/api/runs/' + id + '/stop', {});
          } catch (error) {
            stopping.delete(id);
            element.textContent = 'Stop Run';
            renderLiveBar();
            throw error;
          }
          if (id === current) await poll(getScenarioRef);
          else {
            const check = async () => {
              await loadRuns(getScenarioRef);
              if (savedRuns.some(r => r.run_id === id && r.worker_active)) setTimeout(check, 1500);
              else {
                stopping.delete(id);
                if (savedRuns.some(r => r.run_id === id && r.status === 'cancelled')) message('Run stopped.');
              }
            };
            await check();
          }
          break;
        }
      }
    } catch (error) {
      if (error.environmentChanged) {
        await checkHealth(hasCustomHandler);
        return;
      }
      message(error.message);
      if (element.dataset.runAction === 'start') updateRunControls();
      else element.disabled = false;
    }
  };
  return {
    watch: id => {
      current = id;
      submitted = true;
      poll(getScenarioRef);
    },
    refresh: () => loadRuns(getScenarioRef),
    recheck: () => {
      if (!busy && health?.ready === false) checkHealth(hasCustomHandler);
    },
  };
}
