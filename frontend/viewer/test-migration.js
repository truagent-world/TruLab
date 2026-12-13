const assert=require('node:assert/strict'),M=require('./trace-model.js');
const e=(id,type,t,data={})=>({event_id:id,run_id:'r',experiment_id:'exp',task_id:'WH_DISPATCH_001',agent_id:'a',channel_id:'thread',invocation_id:'i',type,occurred_at:new Date(t).toISOString(),data});
let p=M.project([e('1','harness.started',1000,{attempt_id:'x'}),e('2','harness.ended',2000,{attempt_id:'x',outcome:'timeout'}),e('3','invocation.ended',2001,{outcome:'timeout'}),e('4','task.state_changed',2002,{platform_task_id:'K-1',to_status:'done'}),e('5','harness.stream_ended',2003,{complete:true}),e('6','result.saved',2004,{result_id:'res'})]);
assert(p.items.find(i=>i.track==='execution').error);
const change=p.items.find(i=>i.e.event_id==='4');assert.equal(change.rowGroup,'system');
assert(!p.items.some(i=>['5','6'].includes(i.e.event_id)),'transport/result metadata must not duplicate timeline actions');
console.log('PASS: migrated Task system events, timeout failure overlay and metadata dedup');
