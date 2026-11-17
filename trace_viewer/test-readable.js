const assert=require('node:assert/strict'),M=require('./trace-model.js');
let seq=0;const e=(type,t,data={},extra={})=>({event_id:'e'+(++seq),run_id:'r',experiment_id:'exp',agent_id:'a',channel_id:'c',session_id:'s',turn_id:'1',invocation_id:'i',source:'dsh',source_seq:seq,type,occurred_at:new Date(t).toISOString(),data,...extra});
const start=e('harness.started',0,{attempt_id:'try'}),ctx=e('context.prepared',1,{cwd:'/shared'});
const events=[start,ctx,e('tool.called',2,{callId:'1',name:'bash',arguments:{command:'sqlite3 db.sqlite .tables'}}),
e('tool.returned',3,{message:{toolCallId:'1',isError:false,content:[{type:'text',text:'[stderr]\nbash: sqlite3: command not found\n[exit code: 127]'}]}}),
e('tool.called',4,{callId:'2',name:'read',arguments:{file_path:'./report.md'}}),
e('tool.returned',5,{message:{toolCallId:'2',content:[{type:'text',text:'hello'}]}}),
e('tool.called',6,{callId:'3',name:'write',arguments:{file_path:'/shared/report.md',content:'changed'}},{agent_id:'b'}),
e('tool.returned',7,{message:{toolCallId:'3',content:[{type:'text',text:'Created file'}]}},{agent_id:'b'}),
e('harness.ended',8,{attempt_id:'try',outcome:'succeeded'}),e('invocation.ended',9,{outcome:'publication_failed'})];
const before=JSON.stringify(events),p=M.decorate(M.project(events));
const actions=p.items.filter(i=>i.track==='action');
assert.equal(actions[0].result.exitCode,127);assert.equal(actions[0].error,true);assert(actions[0].statuses.some(s=>s.label.includes('127')));
assert.equal(p.files.length,1);assert.equal(p.files[0].agents.length,2);assert.equal(p.files[0].operations.length,2);
assert.equal(p.files[0].path,'/shared/report.md');
assert.equal(JSON.stringify(events),before,'projection never changes original events');
const call=p.items.find(i=>i.track==='execution');
assert(call.statuses.some(s=>s.label==='执行完成'));assert(call.statuses.some(s=>s.kind==='publication'&&s.tone==='warning'));
assert.equal(M.toolResult({end:{data:{message:{content:[{type:'text',text:'this document mentions error and exit code: 127'}]}}}}).error,false);
const cut=M.decorate(M.project([start,e('agent.turn_ended',5,{reason:{kind:'max-tokens'}}),e('harness.ended',6,{attempt_id:'try',outcome:'process_exit'}),e('invocation.ended',7,{outcome:'process_exit'})]));
assert(cut.items.find(i=>i.track==='execution').statuses.some(s=>s.label==='模型输出截断'));
console.log('PASS: readable records, explicit exit status, separate publication state, normalized shared paths, original events intact');

assert.equal(M.preview('@stock — **Verdict: PASS**\nNo changes.'),'Verdict: PASS No changes.');
assert.equal(M.preview('WH_DISPATCH_001/output/submission.json'),'WH_DISPATCH_001/output/submission.json','preview preserves identifiers');

const systemEvent={event_id:'system-message',run_id:'r',type:'message.received',occurred_at:'2026-01-01T00:00:00Z',data:{}};
const systemMessage={key:'system',id:'system',seq:1,sender_type:'system',event:systemEvent,events:[systemEvent],start:0,body:'@stock was added.',consumers:[{}],status:'已观测'};
const systemProjection=M.decorate({items:[],events:[],stats:{}},{messages:[systemMessage]});
assert.equal(systemProjection.items[0].rowGroup,'system-message');
assert.equal(systemProjection.items[0].preview,'@stock was added.');
assert.equal(systemProjection.items[0].message.key,'system','context-connected system messages remain clickable graph endpoints');
