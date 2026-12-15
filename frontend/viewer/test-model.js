const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const M=require('./trace-model.js');
let seq=0;const e=(type,t,data={},extra={})=>({event_id:'e'+(++seq),run_id:'r',agent_id:'a',channel_id:null,session_id:'s',turn_id:'1',source:'dsh',source_seq:seq,type,occurred_at:new Date(t).toISOString(),data,...extra});
let events=[e('step.started',1000,{step:1}),e('message.output',1200,{step:1,message:{content:[{type:'text',text:'hello'}]}}),e('tool.called',1210,{step:1,callId:'c',name:'bash',arguments:{command:'ls -la'}}),e('job.started',1220,{jobId:'j',toolCall:{callId:'c'},startedAt:1220},{turn_id:null}),e('tool.returned',1250,{step:1,message:{toolCallId:'c',content:'started'}}),e('job.ended',1400,{jobId:'j',toolCall:{callId:'c'},finishedAt:1390,status:'completed'},{turn_id:null}),e('step.ended',1410,{step:1})];
let p=M.project(events);assert.equal(p.stats.actions,1);assert.equal(p.stats.mergedJobs,1);let a=p.items.find(i=>i.track==='action');assert.equal(a.stop,1390);assert.equal(a.cat,'file_list');assert.equal(p.items.find(i=>i.track==='model').stop,1200);assert.equal(p.items.filter(i=>i.track==='event').length,0,'model text is not channel speech');
p=M.project([e('tool.called',1000,{callId:'c',name:'read'}),e('tool.returned',1100,{message:{toolCallId:'c'}},{session_id:'other'})]);assert.equal(p.stats.actions,1);assert(p.items.some(i=>i.unknown));
p=M.project([e('tool.called',1000,{callId:'c',name:'read'}),e('tool.returned',1100,{message:{toolCallId:'c',isError:true}})]);assert.equal(p.items[0].cat,'file_read');assert.equal(p.items[0].error,true);
assert.equal(M.project([e('message.sent',1000,{text:'hi'})]).items[0].cat,'message_send');
assert.equal(M.classify(e('tool.called',1000,{name:'bash',arguments:{command:'cat a && python script.py'}})),'execute');
if(fs.existsSync(path.join(__dirname,'../../../trace-exports/warehouse-events.json'))){
const data=JSON.parse(fs.readFileSync(path.join(__dirname,'../../../trace-exports/warehouse-events.json')));p=M.project(data.events);assert.equal(p.stats.actions,85);assert.equal(p.stats.mergedJobs,57);assert.equal(p.stats.steps,55);assert.equal(p.items.filter(i=>i.unknown).length,0);
}
console.log('PASS: real-log deduplication; missing turn jobs; background duration; model prefix; message semantics; session isolation; error overlay; conservative classification');
const v2path=path.join(__dirname,'../../../trace-exports/warehouse-v2-controller.json');
if(fs.existsSync(v2path)){
 const v2=M.project(JSON.parse(fs.readFileSync(v2path)).events);
 assert.equal(v2.stats.invocations,7);assert.equal(v2.stats.actions,0);
 const calls=v2.items.filter(i=>i.track==='execution');
 assert(calls.every(i=>i.stop!==null&&i.session_id));
 assert.equal(calls.filter(i=>i.outcome==='no_reply').length,1);
 assert(calls.every(i=>i.input.prompt));
 console.log('PASS: controller attempt pairing across initial session binding, context lookup and no-reply outcome');
}
const h=e('harness.started',1000,{attempt_id:'x'},{invocation_id:'inv'});
let live=M.project([h]);assert.equal(live.items.find(i=>i.track==='execution').running,true);
let ended=M.project([h,e('harness.ended',2000,{attempt_id:'x'},{invocation_id:'inv'})]);assert.equal(ended.items.find(i=>i.track==='execution').running,false);
let abandoned=M.project([h,e('run.ended',2500)]);assert.equal(abandoned.items.find(i=>i.track==='execution').running,false);
const left=M.project([e('agent.channel_left',2000,{confirmed:true})]);assert.equal(left.items[0].terminal,true);
const revoked=M.project([e('channel.permission_applied',2000,{status:'revoked'})]);assert(!revoked.items[0].terminal);
const stateOnly=M.project([e('agent.state_changed',1000,{to:'running'}),e('agent.state_changed',2000,{to:'stopped'})]);assert.equal(stateOnly.items.length,0);
console.log('PASS: active dot semantics; completed/stopped runs unlit; explicit channel exit only; no redundant state lane');
const msgSent=e('message.sent',1000,{content:'hello',receipt:{messageId:'m1'}});
const msgReceived=e('message.received',1200,{message_id:'m1',content:'hello',sender:'a'},{agent_id:null});
let messages=M.project([msgSent,msgReceived]);assert.equal(messages.items.filter(i=>i.track==='message').length,1);assert.equal(messages.items[0].events.length,2);assert.equal(messages.stats.deduplicatedReceipts,1);
messages=M.project([msgSent,e('message.sent',1300,{content:'hello',receipt:{messageId:'m2'}})]);assert.equal(messages.items.filter(i=>i.track==='message').length,2,'same text does not imply duplicate');
messages=M.project([e('message.received',1200,{message_id:'external',content:'hello',sender:'Visitor'},{agent_id:null})]);assert.equal(messages.items[0].rowGroup,'external');assert(messages.items[0].notes[0].includes('first observation'));
const grants=M.project([e('channel.permission_applied',1000,{agent_name:'stock',status:'granted'}),e('channel.permission_applied',1100,{agent_name:'stock',status:'granted'}),e('channel.permission_applied',1200,{agent_name:'stock',status:'revoked'})]);assert.equal(grants.items.length,2);
console.log('PASS: ID-based message dedup; distinct messages preserved; external observation retained; idempotent permission grants collapsed');
if(fs.existsSync(path.join(__dirname,'../../../trace-exports/warehouse-v2-merged.json'))){
 const merged=M.project(JSON.parse(fs.readFileSync(path.join(__dirname,'../../../trace-exports/warehouse-v2-merged.json'))).events);
 const executions=merged.items.filter(i=>i.track==='execution'&&!i.terminal);
 assert.equal(executions.filter(i=>i.publishedMessages.length).length,6);
 assert.equal(executions.find(i=>i.outcome==='no_reply').publishedMessages.length,0);
 assert(executions.every(i=>i.publishedMessages.every(m=>m.invocation_id===i.e.invocation_id&&m.run_id===i.e.run_id)));
}
const userCommand=M.project([e('user.command',1000,{command:'run',label:'Manual run'},{agent_id:null})]);assert.equal(userCommand.items[0].rowGroup,'human');assert.equal(userCommand.items[0].track,'interaction');
console.log('PASS: green caps only for confirmed invocation messages; no cap for NO_REPLY; user command point attribution');
