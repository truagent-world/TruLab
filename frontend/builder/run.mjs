// Run step: environment selection, the live run status bar and the
// per-Scenario Run Artifact Manager.  Every saved run keeps a Raft-style chat
// page (/runs/<id>/chat.html), a Trace Viewer page (/runs/<id>/trace.html) and
// a downloadable bundle; the whole bundle can be deleted from here.

const esc = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[char]));
const stateLabels = {
  queued: 'Queued', initializing: 'Preparing environment', running: 'Running',
  completed: 'Completed', incomplete: 'Ended with unfinished tasks', failed: 'Failed', cancelled: 'Stopped',
  unknown: 'Unknown',
};
const ACTIVE_STATUSES = new Set(['queued', 'initializing', 'running']);
let current = null, timer = null, last = null, health = null, busy = false;
let runtimeOptions = null, runtimeLocked = false;
let choice = {harness: 'dsh', provider: 'deepseek', model: ''};
let runFilter = '';
let savedRuns = [];
let runsLoading = false;
let runsError = '';
let deletePending = '';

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
  const summary = run?.task_summary;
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
  return `<div id="run-console"><div id="connection">
<div id="runtime-picker" class="run-inputs">
<label class="field"><span>Harness</span><select id="runtime-harness"><option value="dsh">dsh</option><option value="pi">Pi</option></select></label>
<label class="field"><span>Model provider</span><select id="model-provider"><option value="deepseek">DeepSeek</option></select></label>
</div><p id="harness-hint" class="hint">Every agent uses this configuration but keeps its own session and memory.</p>
<div id="model-options" hidden><label class="field"><span>Model</span><select id="model-name"></select></label><p class="hint">Pick a model; the API endpoint is configured by the provider.</p></div>
<div class="run-inputs"><label class="field"><span id="model-key-label">DeepSeek API Key</span><input id="model-key" type="password" autocomplete="off" placeholder="Enter the model API key"></label><label class="field"><span>Run duration</span><select id="run-duration"><option value="300">5 minutes</option><option value="600" selected>10 minutes</option><option value="1800">30 minutes</option><option value="3600">60 minutes</option></select></label></div>
<p id="provider-note" class="hint"></p><p class="hint">The key is used only for this run and is never stored in the browser. Sessions and memory are managed by the harness.</p><div class="run-actions"><button class="primary" data-run-action="start">Start Run</button><button data-run-action="health">Check Environment</button><span id="run-message" role="status"></span></div><p id="runtime-bindings" class="hint"></p><p id="handler-notice" class="notice" hidden></p><div id="environment"></div><p id="workspace-note" class="hint"></p></div>
<section id="live-run" class="live-run" hidden aria-live="polite"></section>
<section class="block run-artifacts"><div class="block-head"><div><h3>Saved Runs &amp; Artifacts</h3><p class="hint">Open the Raft Chat page or the Trace Viewer page, download the bundle files, or delete a whole run bundle.</p></div><div class="run-filters" role="group" aria-label="Run filters"><button type="button" data-run-filter="scenario">Current Scenario / Case</button><button type="button" data-run-filter="all">All Runs</button><button type="button" data-run-action="runs-refresh">Refresh</button></div></div><div id="run-list"><p class="muted small">Loading saved runs...</p></div></section></div>`;
}

function renderRuntime() {
  const harness = document.querySelector('#runtime-harness'), provider = document.querySelector('#model-provider');
  if (!harness || !runtimeOptions) return;
  document.querySelector('#runtime-picker').hidden = runtimeLocked;
  document.querySelector('#model-options').hidden = runtimeLocked || choice.harness === 'dsh';
  harness.value = choice.harness;
  const allowed = runtimeOptions.harnesses.find(item => item.id === choice.harness).providers;
  if (!allowed.includes(choice.provider)) choice.provider = allowed[0];
  provider.innerHTML = allowed.map(id => `<option value="${esc(id)}">${esc(runtimeOptions.providers[id].label)}</option>`).join('');
  provider.value = choice.provider;
  provider.disabled = allowed.length === 1;
  const models = runtimeOptions.providers[choice.provider].models;
  if (choice.harness === 'pi' && !models.includes(choice.model)) choice.model = runtimeOptions.providers[choice.provider].model;
  document.querySelector('#model-name').innerHTML = models.map(id => `<option value="${esc(id)}">${esc(id)}</option>`).join('');
  document.querySelector('#model-name').value = choice.model;
  document.querySelector('#provider-note').textContent = runtimeLocked ? '' : runtimeOptions.providers[choice.provider].note || '';
  document.querySelector('#model-key-label').textContent = runtimeLocked ? 'DeepSeek API Key (dsh)' : runtimeOptions.providers[choice.provider].label + ' API Key';
  document.querySelector('#harness-hint').textContent = runtimeLocked
    ? 'Agent runtimes are fixed by the server operator.'
    : choice.harness === 'dsh'
      ? 'Every agent uses dsh + DeepSeek with the default profile; sessions stay independent.'
      : 'Every agent uses Pi with the selected model; Pi manages the tool loop, session and memory.';
  const key = document.querySelector('#model-key');
  key.disabled = runtimeLocked && health?.requires_api_key === false;
  const start = document.querySelector('[data-run-action="start"]');
  if (start) start.disabled = busy;
}

function runtimePayload() {
  return runtimeLocked ? undefined : {
    ...choice,
    model: choice.harness === 'pi' ? document.querySelector('#model-name').value.trim() : '',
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
    element.textContent = 'This scenario includes a Custom Code L2 WorldHandler, but this server was started with custom handlers disabled. Restart with python3 -m trulab.web --allow-custom-handler, or download the package and run it with the CLI.';
    return;
  }
  element.hidden = true;
  element.textContent = '';
}

async function checkHealth(hasHandler = () => false) {
  const version = ++healthVersion;
  const button = document.querySelector('[data-run-action="health"]');
  if (button) button.textContent = 'Checking...';
  message('Checking the local run environment...');
  try {
    const query = runtimeOptions && !runtimeLocked ? '?harness=' + encodeURIComponent(choice.harness) : '';
    const response = await fetch('/api/health' + query, {signal: AbortSignal.timeout(8000)});
    if (response.status === 404) throw Error('Start the backend from the project root: python3 -m trulab.web --port 8766, then open http://localhost:8766/quick-start.html');
    if (!response.ok) throw Error('The environment check failed. Confirm the web service is running.');
    const result = await response.json();
    if (version !== healthVersion) return;
    health = result;
    runtimeOptions = health.runtime_options;
    runtimeLocked = health.runtime_locked === true;
    if (!runtimeOptions) throw Error('Restart the web service to enable harness selection.');
    renderRuntime();
    const bindings = document.querySelector('#runtime-bindings');
    if (bindings) bindings.textContent = runtimeLocked ? Object.entries(health.runtimes || {}).map(([name, kind]) => name + ': ' + kind).join(' · ') : '';
    const environment = document.querySelector('#environment');
    if (environment) environment.innerHTML = health.checks.map(check => `<span class="environment-check ${check.ok ? 'ok' : 'missing'}">${check.ok ? '✓' : '○'} ${esc(check.name)}</span>`).join('');
    const workspaceNote = document.querySelector('#workspace-note');
    if (workspaceNote) workspaceNote.textContent = health.workspace_note || '';
    renderHandlerNotice(hasHandler());
    message(health.ready ? 'Base environment checks passed; the scenario is validated when the run starts.' : 'Not ready: ' + health.checks.filter(check => !check.ok).map(check => check.name).join(', '));
  } catch (error) {
    if (version === healthVersion) {
      health = null;
      message(error.name === 'TimeoutError' ? 'The check timed out. Confirm the web service is still running.' : error.message);
    }
  } finally {
    if (version === healthVersion && button) button.textContent = 'Check Environment';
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
  if (!u) return '<div class="run-meter muted">Token usage unavailable</div>';
  const headline = `<strong>${count(u.total_tokens)} tokens</strong>
    <span>Uncached input <b>${count(u.input_tokens)}</b></span>
    <span>Cache read <b>${count(u.cache_read_tokens)}</b></span>
    <span>Cache write <b>${count(u.cache_write_tokens)}</b></span>
    <span>Output <b>${count(u.output_tokens)}</b></span>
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
    ${Object.entries(u.by_agent || {}).map(([id, item]) => row('Agent · ' + (agents.get(id) || id), item)).join('')}
    ${Object.entries(u.by_model || {}).map(([id, item]) => row('Model · ' + id, item)).join('')}
    ${Object.entries(u.by_task || {}).map(([id, item]) => row(id === 'unknown' ? 'No linked task' : 'Task · ' + id, item)).join('')}
    </tbody></table></div></details>`;
}

function renderLiveBar() {
  const host = document.querySelector('#live-run');
  if (!host) return;
  const active = last && ACTIVE_STATUSES.has(last.status);
  if (!active) {
    host.hidden = true;
    host.innerHTML = '';
    return;
  }
  const running = taskCount(last);
  const model = modelLabel(last);
  host.hidden = false;
  host.innerHTML = `<div class="live-run-head">
    <span class="status-badge status-${esc(last.status)}">${esc(stateLabels[last.status] || last.status)}</span>
    <strong class="live-run-id">${esc(last.run_id)}</strong>
    ${model ? `<span class="live-run-model">${esc(model)}</span>` : ''}
    <span class="live-run-tasks">${running.done} / ${running.total} tasks</span>
  </div>
  ${renderUsage(last, true)}
  ${last.message ? `<p class="notice">${esc(last.message)}</p>` : ''}
  <div class="live-run-actions">
    ${last.worker_active ? '<button type="button" data-run-action="stop">Stop Run</button>' : ''}
    <a href="/runs/${esc(last.run_id)}/chat.html" target="_blank" rel="noopener">Raft Chat (.html) ↗</a>
    <a href="/runs/${esc(last.run_id)}/trace.html" target="_blank" rel="noopener">Trace Viewer (.html) ↗</a>
  </div>`;
}

function runCard(run) {
  const running = taskCount(run);
  const others = (Array.isArray(run.files) ? run.files : [])
    .filter(file => file && file.name !== 'artifacts/chat.html' && file.name !== 'artifacts/trace.html');
  const deleteDisabled = Boolean(run.worker_active) || deletePending === run.run_id;
  return `<article class="run-card">
    <div class="run-card-head"><strong class="run-id">${esc(run.run_id)}</strong><span class="status-badge status-${esc(run.status)}">${esc(stateLabels[run.status] || run.status)}</span>${run.scenario ? `<span class="chip run-scenario">${esc(run.scenario)}</span>` : ''}<span class="run-tasks">${running.done} / ${running.total} tasks</span><span class="run-size">${esc(formatSize(run.size_bytes))}</span><time class="run-time" datetime="${esc(run.updated_at || '')}">${esc(formatWhen(run.updated_at))}</time></div>
    ${renderUsage(run)}
    <div class="run-card-actions">
      <a class="run-link" href="/runs/${esc(run.run_id)}/chat.html" target="_blank" rel="noopener">Raft Chat (.html) ↗</a>
      <a class="run-link" href="/runs/${esc(run.run_id)}/trace.html" target="_blank" rel="noopener">Trace Viewer (.html) ↗</a>
      <button type="button" class="danger" data-delete-run="${esc(run.run_id)}" ${deleteDisabled ? 'disabled' : ''}>Delete Run</button>
    </div>
    <details class="run-files"><summary>Other Artifacts (${others.length})</summary>
      ${others.length ? `<ul>${others.map(file => `<li><a href="${esc(file.url)}" download="${esc(String(file.name).split('/').pop())}">${esc(file.name)}</a><span>${esc(formatSize(file.size_bytes))}</span></li>`).join('')}</ul>` : '<p class="muted small">No other artifacts in this bundle.</p>'}
    </details>
  </article>`;
}

function renderRuns(getScenarioRef) {
  const host = document.querySelector('#run-list');
  if (!host) return;
  const ref = scenarioRef(getScenarioRef);
  let filter = runFilter || (ref ? 'scenario' : 'all');
  if (filter === 'scenario' && !ref) filter = 'all';
  for (const button of document.querySelectorAll('[data-run-filter]')) {
    button.setAttribute('aria-pressed', String(button.dataset.runFilter === filter));
    if (button.dataset.runFilter === 'scenario') button.disabled = !ref;
  }
  if (runsLoading) {
    host.innerHTML = '<p class="muted small">Loading saved runs...</p>';
    return;
  }
  if (runsError) {
    host.innerHTML = `<p class="error-list">${esc(runsError)}</p>`;
    return;
  }
  host.innerHTML = savedRuns.length
    ? savedRuns.map(runCard).join('')
    : `<p class="empty">No runs yet${filter === 'scenario' && ref ? ` for ${esc(ref)}` : ''}. Start a run above; it appears here with its chat page, Trace Viewer page and downloadable artifacts.</p>`;
}

async function loadRuns(getScenarioRef) {
  const ref = scenarioRef(getScenarioRef);
  let filter = runFilter || (ref ? 'scenario' : 'all');
  if (filter === 'scenario' && !ref) filter = 'all';
  runFilter = filter;
  runsLoading = true;
  runsError = '';
  renderRuns(getScenarioRef);
  try {
    const data = await api(filter === 'scenario'
      ? '/api/runs?scenario=' + encodeURIComponent(ref)
      : '/api/runs');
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
  if (!confirm(`Delete Run ${runId}? This removes the whole run bundle: chat page, Trace Viewer page, trace data and every artifact. It cannot be undone.`)) return;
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
  try {
    last = await api('/api/runs/' + current);
    renderLiveBar();
    if (last.worker_active || ACTIVE_STATUSES.has(last.status)) timer = setTimeout(() => poll(getScenarioRef), 1500);
    else await loadRuns(getScenarioRef);
  } catch (error) {
    message(error.message);
    timer = setTimeout(() => poll(getScenarioRef), 5000);
  }
}

export function mountRun(getPayload, hasCustomHandler = () => false, getScenarioRef = () => null) {
  if (!document.querySelector('#run-console')) return null;
  renderRuntime();
  checkHealth(hasCustomHandler);
  runFilter = runFilter || (scenarioRef(getScenarioRef) ? 'scenario' : 'all');
  renderLiveBar();
  loadRuns(getScenarioRef);
  document.querySelector('#run-console').oninput = event => {
    if (event.target.id === 'model-name') choice.model = event.target.value;
  };
  document.querySelector('#run-console').onchange = event => {
    if (event.target.id === 'runtime-harness' || event.target.id === 'model-provider') {
      if (!runtimeOptions) return;
      choice.harness = document.querySelector('#runtime-harness').value;
      choice.provider = event.target.id === 'model-provider' ? event.target.value : 'deepseek';
      choice.model = choice.harness === 'pi' ? runtimeOptions.providers[choice.provider].model : '';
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
        runFilter = element.dataset.runFilter;
        await loadRuns(getScenarioRef);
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
          if (busy) return;
          if (!runtimeOptions) {
            message('Check the environment first to load the available harnesses.');
            return;
          }
          const payload = await getPayload();
          if (!payload) return;
          if (payload.hasHandler && health?.capabilities?.custom_handler === false) {
            renderHandlerNotice(true);
            message('Restart the server with --allow-custom-handler to run this Custom Code L2 WorldHandler.');
            return;
          }
          const input = document.querySelector('#model-key');
          const key = input.value.trim();
          if (!key && health?.requires_api_key !== false) {
            message('Enter the model API key.');
            return;
          }
          const runtime = runtimePayload();
          busy = true;
          element.disabled = true;
          message('Submitting...');
          try {
            const body = {
              api_key: key,
              duration: Number(document.querySelector('#run-duration').value),
              runtime,
              scenario_ref: getScenarioRef(),
              ...(payload.package_zip_base64
                ? {package_zip_base64: payload.package_zip_base64}
                : {manifest: payload.manifest, database: payload.database || null}),
            };
            const result = await api('/api/runs', body);
            current = result.run_id;
            last = null;
            input.value = '';
            message('Run ' + current + ' was created.');
            await poll(getScenarioRef);
            await loadRuns(getScenarioRef);
          } finally {
            busy = false;
            if (element) element.disabled = false;
          }
          break;
        }
        case 'stop': {
          await api('/api/runs/' + current + '/stop', {});
          message('Stopping the run...');
          await poll(getScenarioRef);
          break;
        }
      }
    } catch (error) {
      message(error.message);
      element.disabled = false;
    }
  };
  return {
    refresh: () => loadRuns(getScenarioRef),
  };
}
