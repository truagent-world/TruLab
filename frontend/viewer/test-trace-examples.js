const assert = require('node:assert/strict');
const {extractMessageLinks} = require('./message-links.js');
const {project, decorate} = require('./trace-model.js');

const {kind, pack} = require('./trace-views.js');

function checkClustering() {
  const read = {track:'action', cat:'file_read', start:0, e:{run_id:'run', invocation_id:'a'}};
  const nearby = {...read, start:5};
  const write = {...read, cat:'file_write', start:6};
  const separate = {...read, start:7, e:{...read.e, invocation_id:'b'}};
  const {marks, lines} = pack([read, nearby, write, separate], t=>t);
  assert.equal(lines, 3);
  assert.deepEqual(marks.map(m=>m.items), [[read,nearby],[write],[separate]]);
  assert.equal(pack([read, nearby], t=>t*5).marks.length, 2);
  assert.equal(kind({...read, error:true}), 'failed');
}
checkClustering();

async function check(name, rejection) {
  const {events, presentation, synthetic} = require('./examples/' + name + '.json');
  assert.equal(synthetic, true);
  const graph = await extractMessageLinks(events);
  const {items} = decorate(project(events), graph);
  const byId = new Map(items.map(item => [item.e.event_id, item]));
  assert(graph.links.length > 0);
  for (const item of items) {
    if (!item.message && item.track !== 'action' && item.track !== 'execution') continue;
    if (item.message) assert.equal(kind(item), 'message');
    if (item.track === 'action')
      assert.equal(kind(item), item.error ? 'rejected' : item.e.data.mutated ? 'write' : 'read');
    const {title, text} = presentation.notes[item.e.event_id];
    assert(title && (text || item.message?.body), item.e.event_id);
    assert(!item.e.agent_id || presentation.agents.includes(item.e.agent_id));
  }
  const evidence = Object.keys(presentation.evidence).map(id => byId.get(id));
  assert(evidence.every(item => item?.track === 'action'));
  assert(evidence.some(item => item.error && item.e.data.error_code === rejection));
  for (const [id, [other, caption]] of Object.entries(presentation.related)) {
    assert(caption && byId.get(other).start < byId.get(id).start);
  }
}

(async () => {
  await check('library', 'CONFLICT');
  await check('retail', 'INVALID_STATUS');
  await check('research', 'FORBIDDEN_SELF_VERIFICATION');
  console.log('PASS: three synthetic timelines, event explanations and evidence');
})().catch(error => { console.error(error); process.exitCode = 1; });
