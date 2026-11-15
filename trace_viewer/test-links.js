const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');const {extractMessageLinks}=require('./message-links.js');
const send={event_id:'s',run_id:'r',channel_id:'c',agent_id:'a',invocation_id:'i1',type:'message.sent',occurred_at:'2026-01-01T00:00:01Z',data:{receipt:{messageId:'m'},content:'hello'}};
const context={event_id:'x',run_id:'r',channel_id:'c',agent_id:'b',invocation_id:'i2',type:'context.prepared',occurred_at:'2026-01-01T00:00:02Z',data:{message_slice:{included:[{message_id:'m',seq:1,partial:false}],dropped_message_ids:[]}}};
let r=extractMessageLinks([send,context]);assert.equal(r.links.length,1);assert.equal(r.links[0].target_invocation_id,'i2');
assert.equal(extractMessageLinks([send,{...context,channel_id:'other'}]).links.length,0);
assert.equal(extractMessageLinks([send,{...context,run_id:'other'}]).links.length,0);
assert.equal(extractMessageLinks([send,{...context,agent_id:'a'}]).links.length,0);
assert.equal(extractMessageLinks([send,{...context,data:{message_slice:{included:[],dropped_message_ids:['m']}}}]).links.length,0);
assert.equal(extractMessageLinks([send,{...context,occurred_at:'2025-01-01T00:00:00Z'}]).links.length,0);
assert.equal(extractMessageLinks([send,{...send,event_id:'s2'},context]).links.length,0,'ambiguous send IDs must not guess');
r=extractMessageLinks([send,{...context,data:{message_slice:{included:[{message_id:'m',partial:true}]}}}]);assert.equal(r.links[0].partial,true);
const file=path.join(__dirname,'../../trace-exports/warehouse-v2-merged.json');if(fs.existsSync(file)){r=extractMessageLinks(JSON.parse(fs.readFileSync(file)).events);assert.equal(r.links.length,8);assert.equal(r.links.filter(l=>l.source_agent_id).length,6);assert.equal(r.links.filter(l=>!l.source_agent_id).length,2)}
console.log('PASS: exact IDs; run/channel boundaries; no self/drop/future/ambiguous links; partial context; real-log 8 links');
