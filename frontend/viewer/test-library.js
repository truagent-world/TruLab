const assert = require('node:assert/strict');
const {extractMessageLinks} = require('./message-links.js');
const {project, decorate, agentLabel} = require('./trace-model.js');
const {timelineAxis} = require('./maze-renderer.js');
const example = require('./examples/library.json');

(async () => {
  assert.equal(example.synthetic, true);
  assert.equal(agentLabel(example.scenario_id,'LIT'), 'Librarian');
  assert.equal(agentLabel(example.scenario_id,'SuperLib'), 'Lead Librarian');
  assert.equal(agentLabel('another_scenario','LIT'), 'LIT');
  assert.equal(agentLabel(example.scenario_id,'Custom'), 'Custom');
  const graph = await extractMessageLinks(example.events);
  const {items} = decorate(project(example.events), graph);
  const calls = items.filter(i=>i.track==='execution');
  assert.equal(calls.length, 5);
  assert.equal(graph.links.length, 6);
  const retry = calls.find(i=>i.e.agent_id==='LIT');
  assert.equal(retry.tools.length, 4);
  assert.equal(retry.tools[1].e.data.error_code, 'CONFLICT');
  assert.equal(retry.tools[2].e.data.revisions[0].read_rev, 3);
  assert.equal(retry.tools[3].e.data.revisions[0].after_rev, 4);
  const expanded = new Set([JSON.stringify([retry.e.run_id,retry.e.invocation_id])]);
  const axis = timelineAxis(items,items,expanded,Date.parse(example.events[0].occurred_at),
    Date.parse(example.events.at(-1).occurred_at),false,1100);
  assert(retry.tools.every(t=>axis.visible.includes(t)));
  console.log('PASS: library timeline, context links, conflict and retry');
})().catch(e => { console.error(e); process.exitCode=1; });
