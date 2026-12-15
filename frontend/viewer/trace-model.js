/* Local trace projection: lossless raw events, conservative observable actions. */
(function(root){
'use strict';
const categories={model:{label:'Model call',color:'#8b5cf6',bg:'#f0eafa'},file_read:{label:'Read / query',color:'#0ea5e9',bg:'#e7f4fb'},file_list:{label:'List / search',color:'#4196b5',bg:'#e8f3f7'},file_write:{label:'Write / edit',color:'#c9468e',bg:'#f9e8f1'},file_delete:{label:'Delete',color:'#df5353',bg:'#fbeaea'},message_send:{label:'Channel message',color:'#10a57b',bg:'#e5f5ee'},agent_delegate:{label:'Delegate',color:'#6366f1',bg:'#eeeefa'},wait:{label:'Wait',color:'#c38a23',bg:'#fbf2dc'},execute:{label:'Execute / mixed command',color:'#8b8175',bg:'#f0ede8'},state:{label:'State change',color:'#89939d',bg:'#edf0f3'},block:{label:'Block change',color:'#a479b8',bg:'#f3ebf6'},channel:{label:'Channel change',color:'#b78644',bg:'#f8efdf'},other:{label:'Other events',color:'#8d969f',bg:'#eff1f3'}};
// Keep identities intact for matching events and permissions across saved runs.
const libraryRoles = new Map([
 ['Contributor','Catalog Editor'], ['LIT','Librarian'], ['SuperLib','Lead Librarian'],
 ['ImportOp','Import Analyst'], ['Maintainer','Data Engineer']
]);
function agentLabel(scenario, name) {
 return scenario === 'openlibrary_sampled' ? libraryRoles.get(name) || name : name;
}
function time(e){const t=Date.parse(e.occurred_at||e.observed_at);return Number.isFinite(t)?t:null}
function scope(e){return JSON.stringify([e.run_id,e.agent_id,e.channel_id,e.session_id,e.turn_id,e.invocation_id])}
function content(e){const c=e?.data?.message?.content;if(typeof c==='string')return c;if(!Array.isArray(c))return '';return c.filter(v=>v.type==='text'||v.type==='output').map(v=>v.text||'').join('\n')}
function args(e){let d=e.data||{};let a=d.arguments??d.input??{};if(typeof a==='string'){try{return JSON.parse(a)}catch{return{command:a}}}return a}
function classify(e){const d=e.data||{},a=args(e),name=String(d.name||'').toLowerCase();const command=String(a.command||a.action||'');
 if(['read','read_file','file_read'].includes(name))return'file_read';
 if(['glob','grep','search','list','list_files'].includes(name))return'file_list';
 if(['write','write_file','edit','patch','apply_patch','file_write'].includes(name))return'file_write';
 if(['delete','delete_file','file_delete'].includes(name))return'file_delete';
 const text=command||name;const [head,sub]=text.trim().split(/\s+/);
 if(head==='file'){if(['write','create','edit','append'].includes(sub))return'file_write';if(sub==='delete')return'file_delete';if(sub==='read')return'file_read';if(sub==='list')return'file_list'}
 if(head==='message'&&['send','broadcast','reply','notify'].includes(sub))return'message_send';
 if(head==='agent'&&['delegate','spawn','fork','assign'].includes(sub))return'agent_delegate';
 if(head==='wait'||name==='sleep')return'wait';
 if(['bash','shell','exec','run_command'].includes(name)){
  // Only classify simple, unambiguous shell actions. Scripts/compound actions stay mixed.
  if(!/[;&|\n><]/.test(command)){
   if(/^\s*(ls|find|pwd|rg|grep)\b/.test(command))return'file_list';
   if(/^\s*(cat|head|tail|stat|shasum)\b/.test(command))return'file_read';
   if(/^\s*(rm|rmdir)\b/.test(command))return'file_delete';
   if(/^\s*sqlite3\b/i.test(command)&&/\bSELECT\b|\.schema|\.tables/i.test(command)&&!/\b(INSERT|UPDATE|DELETE|CREATE|DROP|ALTER|REPLACE|ATTACH)\b/i.test(command))return'file_read';
  }return'execute';
 }return'execute';
}
function serviceAudience(d){
 const keys=Array.isArray(d.target_keys)?d.target_keys:[];
 const extra=d.details&&d.details.doc_id?String(d.details.doc_id):'';
 const blob=keys.map(String).concat(extra?['doc:'+extra]:[]).join(' ');
 if(blob.includes('doc:private/')||/(^|\s)private\//.test(blob))return 'Private';
 if(blob.includes('doc:public/')||/(^|\s)public\//.test(blob))return 'Public';
 return '';
}
function serviceLabel(d){
 const op=String((d&&d.op)||'service');
 const mutated=d&&d.mutated===true;
 if(op.startsWith('file.')||d&&d.resource_kind==='file'){
  const write=mutated||/^file\.(create|write|patch|append|delete|upload)$/.test(op);
  return (serviceAudience(d)?serviceAudience(d)+' ':'')+(write?'Controlled Files write · ':'Controlled Files read · ')+op;
 }
 if(op.startsWith('doc.')||d&&d.resource_kind==='document'){
  const write=mutated||/^doc\.(create|write|patch|append|delete)$/.test(op);
  return (serviceAudience(d)?serviceAudience(d)+' ':'')+(write?'document write · ':'document read · ')+op;
 }
 if(op==='ws.submit')return 'Workspace artifact submission · ws.submit';
 if(op==='ws.fetch')return 'Workspace artifact fetch · ws.fetch';
 if(op.startsWith('ws.')||d&&d.resource_kind==='workspace')return (mutated?'Controlled Workspaces write · ':'Controlled Workspaces query · ')+op;
 return (mutated?'Service resource write · ':'Service resource query · ')+op;
}
function channelObservedLabel(e){
 const d=e.data||{},after=d.after||{};
 const kind=e.channel_kind||d.channel_kind||after.kind;
 const name=e.channel_name||d.channel_name||after.name||e.channel_id||'';
 const task=e.platform_task_id||d.platform_task_id||after.task_id;
 if(kind==='task')return 'Task Channel · '+name+(task?' · '+task:'');
 if(kind==='collab')return 'Collaboration Channel · '+name;
 if(name)return 'Channel observed · '+name;
 return 'channel.observed';
}
function toolKey(e,id){return JSON.stringify([e.run_id,e.agent_id,e.channel_id,e.session_id,id])}
function callId(e){const d=e.data||{};return d.callId||d.tool_call_id||d.message?.toolCallId||d.message?.source?.callId}
function project(input){const sorted=input.filter(e=>time(e)!==null).slice().sort((a,b)=>time(a)-time(b)||((scope(a)===scope(b)&&a.source===b.source)?((a.source_seq??0)-(b.source_seq??0)):0));const index=new Map(),calls=[],steps=[],jobs=[],states=[],points=[],turns=[],executions=[];const pending=new Map(),permissionState=new Map();
 const messageIdentity=e=>{const d=e.data||{},r=d.receipt||{};return d.message_id||r.messageId||r.id||r.message?.id||null};
 const sentById=new Map();for(const e of sorted)if(e.type==='message.sent'&&messageIdentity(e))sentById.set(JSON.stringify([e.run_id,e.channel_id,messageIdentity(e)]),e);
 const observedDuplicates=new Map();for(const e of sorted)if(e.type==='message.received'&&messageIdentity(e)){const k=JSON.stringify([e.run_id,e.channel_id,messageIdentity(e)]);if(sentById.has(k)){const id=sentById.get(k).event_id;if(!observedDuplicates.has(id))observedDuplicates.set(id,[]);observedDuplicates.get(id).push(e)}}
  function pair(e,kind,id){const k=(kind==='harness'?JSON.stringify([e.run_id,e.agent_id,e.channel_id,e.invocation_id]):scope(e))+'|'+kind+'|'+id;const start=kind==='tool'?e.type==='tool.called':kind==='job'?e.type==='job.started':kind==='step'?e.type==='step.started':kind==='harness'?e.type==='harness.started':e.type==='agent.turn_started';if(start){if(pending.has(k))finish(pending.get(k),null,kind);pending.set(k,e)}else{const a=pending.get(k);if(a){pending.delete(k);finish(a,e,kind)}else points.push(item(e,null,'other','Unpaired end event','event'))}}
 function item(e,end,cat,label,track){return{id:e.event_id,e,end,cat,label,track,start:time(e),stop:end?time(end):null,events:end?[e,end]:[e],unknown:!end,notes:[]}}
  function finish(e,end,kind){if(kind==='tool'){const a=args(e),name=e.data?.name||'tool',purpose=a.description||a.title||a.objective;const label=purpose||(['read','write','edit'].includes(name)?name+' '+String(a.path||a.file_path||a.filePath||'').split('/').pop():name);const i=item(e,end,classify(e),label,'action');i.input=a;i.output=end?.data?.message??end?.data;i.error=Boolean(end?.data?.message?.isError);calls.push(i);index.set(toolKey(e,callId(e)),i)}else if(kind==='harness'){const i=item(e,end,'execute',(e.data?.runtime_kind||'dsh')+' call · '+(e.data?.attempt??1),'execution');i.error=['failed','timeout','process_exit','cancelled','missing_output'].includes(end?.data?.outcome);i.notes.push('The full runtime call interval includes model, tool, and adapter overhead; it is not pure model inference time.');executions.push(i)}else if(kind==='step')steps.push(item(e,end,'model','Model response · '+(e.data?.step??''),'model'));else if(kind==='job')jobs.push(item(e,end,'execute',e.data?.label||'Background task','action'));else turns.push(item(e,end,'state','Turn run','state'))}
 for(const e of sorted){switch(e.type){case'harness.started':case'harness.ended':pair(e,'harness',e.data?.attempt_id||e.invocation_id);break;case'agent.channel_left':case'channel.member_left':case'channel.member_removed':{const i=item(e,null,'state','Left Channel · terminal','execution');i.terminal=true;i.unknown=false;points.push(i);break}case'message.received':{const d=e.data||{};if(messageIdentity(e)&&sentById.has(JSON.stringify([e.run_id,e.channel_id,messageIdentity(e)])))break;const system=d.sender_type==='system'||d.sender==='System';const i=item(e,null,system?'channel':'message_send',system?'System notification':'External message · first observed',system?'configuration':'message');i.rowGroup=system?'system':'external';i.notes.push('Only the first observation time is recorded; there is no send confirmation. Observation time is not treated as send time.');points.push(i);break}
 case'message.sent':case'message.published':{if(e.data?.sender_type==='system'){const i=item(e,null,'channel','System message','configuration');i.rowGroup='system';points.push(i);break}const i=item(e,null,'message_send',e.agent_id?'Agent message':'User message','message');i.events.push(...(observedDuplicates.get(e.event_id)||[]));i.notes.push('Each message is shown once; controller receipt records remain in the raw event details.');points.push(i);break}
 case'channel.permission_applied':{const d=e.data||{},k=JSON.stringify([e.run_id,e.channel_id,d.agent_name]);if(permissionState.get(k)===d.status)break;permissionState.set(k,d.status);const i=item(e,null,'channel',(d.status==='granted'?'Granted: ':'Revoked: ')+(d.agent_name||''),'configuration');points.push(i);break}
 case'user.command':case'user.command_applied':{const i=item(e,null,'other',e.data?.label||e.data?.command||'User action','interaction');i.rowGroup='human';points.push(i);break}case'registry.snapshot':break;
 case'task.state_changed':{const i=item(e,null,'state','Task state changed','configuration');i.rowGroup='system';points.push(i);break}
 case'resource.service_called':case'world.tool_called':{const d=e.data||{};const i=item(e,null,d.mutated?'file_write':'file_read',serviceLabel(d),e.agent_id?'action':'event');i.agentId=e.agent_id;i.rowGroup=e.agent_id?undefined:'system';i.unknown=false;i.error=d.ok===false;if(i.track==='action')calls.push(i);else points.push(i);break}
 case'workspace.fs_changed':{const d=e.data||{},created=Array.isArray(d.created)?d.created:[],modified=Array.isArray(d.modified)?d.modified:[],deleted=Array.isArray(d.deleted)?d.deleted:[];const counts=[created.length?'+'+created.length:'',modified.length?'~'+modified.length:'',deleted.length?'-'+deleted.length:''].filter(Boolean).join(' ');const i=item(e,null,'file_write','Workspace change · '+(d.workspace||'')+(d.actor?' · '+d.actor:'')+(counts?' · '+counts:''),'event');i.agentId=e.agent_id;i.rowGroup=e.agent_id?undefined:'system';i.unknown=false;points.push(i);break}
 case'channel.observed':{const i=item(e,null,'channel',channelObservedLabel(e),'configuration');i.rowGroup='system';i.unknown=false;points.push(i);break}
 case'scenario.event_fired':{const d=e.data||{},trigLabels={at:'Scheduled',task:'Task',file:'File',observer:'Observer',world:'Service resource'},tlabel=trigLabels[d.trigger]||d.trigger||'event';const i=item(e,null,'state','Event fired · '+(d.event_id||tlabel),'event');i.rowGroup='system';i.unknown=false;points.push(i);break}
 case'harness.stream_ended':case'result.saved':case'context.prepared':case'turn.prepared':case'harness.session_bound':case'invocation.started':case'invocation.ended':case'message.submit_started':break;case'tool.called':case'tool.returned':pair(e,'tool',callId(e)||e.event_id);break;case'job.started':case'job.ended':pair(e,'job',e.data?.jobId||e.event_id);break;case'step.started':case'step.ended':pair(e,'step',e.data?.step);break;case'agent.turn_started':case'agent.turn_ended':pair(e,'turn','turn');break;case'message.output':case'message.input':break;case'agent.state_changed':states.push(e);break;default:if(e.type==='run.started'||e.type==='run.ended')break;const cat=e.type.startsWith('block.')?'block':e.type.startsWith('channel.')?'channel':/message\.(sent|published|received)/.test(e.type)?'message_send':'other';points.push(item(e,null,cat,e.type,/^(channel\.|registry\.|resource\.|block\.)/.test(e.type)?'configuration':'event'))}}
 for(const [k,e]of pending){const kind=k.split('|').at(-2);finish(e,null,kind)}
 let merged=0;for(const job of jobs){const d=job.e.data||{},cid=d.toolCall?.callId||d.toolCall?.rootCallId;const tool=index.get(toolKey(job.e,cid));if(tool){merged++;tool.events.push(...job.events);tool.job=job;const finished=job.end?.data?.finishedAt;const jt=typeof finished==='number'?finished:job.stop;if(jt!==null&&(tool.stop===null||jt>tool.stop)){tool.stop=jt;tool.unknown=false;tool.notes.push('Interval includes the completion time of the associated background job.')}if(job.end?.data?.status==='failed')tool.error=true}else calls.push(job)}
 // A step includes tool execution. Show only its observable response prefix, not a duplicate full-step bar.
 for(const step of steps){const members=sorted.filter(e=>scope(e)===scope(step.e)&&e.data?.step===step.e.data?.step&&time(e)>=step.start&&(step.stop===null||time(e)<=step.stop));const response=members.find(e=>e.type==='message.output');const firstTool=members.find(e=>e.type==='tool.called');const ends=[response,firstTool].filter(Boolean).map(time);if(ends.length){step.stop=Math.min(...ends);step.unknown=false;step.response=response;step.output=response?.data?.message;step.notes.push('From step/start to the first model output or tool call; this is an observable response interval, not pure inference time.')}step.context=members.filter(e=>e.type==='message.input');step.input={note:'The full context may not be recorded; only input messages actually present for this step are shown.',messages:step.context.map(e=>e.data?.message)};step.tools=calls.filter(i=>scope(i.e)===scope(step.e)&&i.e.data?.step===step.e.data?.step);step.events.push(...members.filter(e=>e!==step.e&&e!==step.end));}
 // State transitions remain in raw events; they do not create a redundant timeline row.

 for(const i of executions){const related=sorted.filter(e=>e.invocation_id&&e.invocation_id===i.e.invocation_id&&e.run_id===i.e.run_id);const context=related.find(e=>e.type==='context.prepared');const terminal=related.find(e=>e.type==='invocation.ended');i.input=context?.data??{note:'No context recorded'};i.output={execution:i.end?.data,invocation:terminal?.data,published_messages:related.filter(e=>e.type==='message.sent').map(e=>e.data)};i.events.push(...related.filter(e=>e!==i.e&&e!==i.end));i.publishedMessages=related.filter(e=>e.type==='message.sent');i.tools=calls.filter(c=>c.e.invocation_id&&c.e.invocation_id===i.e.invocation_id&&c.e.run_id===i.e.run_id);i.nativeSteps=steps.filter(c=>c.e.invocation_id===i.e.invocation_id&&c.e.run_id===i.e.run_id);i.session_id=related.find(e=>e.type==='harness.session_bound')?.session_id??i.end?.session_id;i.outcome=terminal?.data?.outcome;i.error=i.error||['failed','publication_failed','timeout','process_exit'].includes(i.outcome);i.running=!i.end&&!terminal&&!sorted.some(e=>e.run_id===i.e.run_id&&e.type==='run.ended');if(i.outcome==='no_reply')i.label='dsh call · No reply';}
 const all=[...steps,...calls,...executions,...points];for(const i of all){if(i.stop!==null&&i.stop<i.start){i.notes.push('Timestamps are reversed; duration is not drawn.');i.stop=null;i.unknown=true}if(['event','configuration','message'].includes(i.track))i.unknown=false}
 return{items:all,turns,events:sorted,stats:{raw:input.length,steps:steps.length,actions:calls.length,mergedJobs:merged,invocations:executions.length,deduplicatedReceipts:[...observedDuplicates.values()].reduce((n,a)=>n+a.length,0),modelMessages:sorted.filter(e=>e.type==='message.output').length,untimed:input.length-sorted.length}};
}

function messageText(message){
 if(typeof message==='string')return message;
 const c=message?.content;if(typeof c==='string')return c;
 return Array.isArray(c)?c.filter(v=>['text','output'].includes(v.type)).map(v=>v.text||'').join('\n'):'';
}
function toolResult(item){
 const data=item.end?.data||{},message=data.message||data;
 const text=messageText(message);
 const explicit=data.exit_code??data.exitCode??data.meta?.exit_code??message.exit_code;
 const match=text.match(/(?:^|\n)\[exit code: (-?\d+)\]\s*$/);
 const exitCode=Number.isInteger(explicit)?explicit:match?Number(match[1]):null;
 const clean=match?text.slice(0,match.index):text;
 const split=clean.indexOf('[stderr]\n');
 return {text,stdout:split<0?clean:clean.slice(0,split),stderr:split<0?'':clean.slice(split+9),exitCode,
  error:message.isError===true||exitCode!==null&&exitCode!==0||item.job?.end?.data?.status==='failed',
  diffs:data.meta?.diffs||[],operation:data.meta?.operation||null};
}
function objectPath(item,context){
 const a=item.input||{},name=item.e.data?.name;
 if(!['read','read_file','file_read','write','write_file','file_write','edit','patch','delete','delete_file'].includes(name))return null;
 let path=a.file_path||a.filePath||a.path||item.end?.data?.meta?.path;
 if(typeof path!=='string'||!path.trim())return null;
 path=path.replace(/\\/g,'/');
 if(!path.startsWith('/')&&!/^[a-z]:\//i.test(path)){
  const cwd=item.end?.data?.meta?.cwd||context?.data?.cwd;
  if(!cwd)return null;path=cwd.replace(/\\/g,'/')+'/'+path;
 }
 const parts=[];for(const part of path.split('/')){if(part==='..')parts.pop();else if(part&&part!=='.')parts.push(part);}
 return(path.startsWith('/')?'/':'')+parts.join('/');
}
function fileOperationLabel(i){const action=i.cat==='file_write'?(i.e.data?.name==='edit'||i.e.data?.name==='patch'?'Edit':'Write'):i.cat==='file_read'?'Read':i.cat==='file_delete'?'Delete':'Operation';return action+(i.error?' failed':i.end?'':' (unconfirmed)');}
function preview(text){
 return String(text??'').replace(/^\s*@[\w-]+[\s,:;：—-]*/, '').replace(/[`*]/g,'').replace(/^\s*#+\s+/gm,'').replace(/\s+/g,' ').trim();
}
function decorate(p,graph){
 const executions=p.items.filter(i=>i.track==='execution'&&!i.terminal);
 const byInvocation=new Map(executions.map(i=>[JSON.stringify([i.e.run_id,i.e.invocation_id]),i]));
 if(graph){
  p.items=p.items.filter(i=>i.track!=='message');
  for(const call of executions){call.messages=[];call.publishedMessages=[];}
  for(const m of graph.messages){
   const system=m.sender_type==='system';
   if(system&&!m.consumers.length)continue; // Keep system messages that are actual context inputs as graph endpoints.
   const e=m.event;
   const i={id:'message:'+m.key,e,end:null,cat:'message_send',track:'message',start:m.start,stop:m.start,
    events:m.events,unknown:false,notes:['A link means the message entered the recorded context; it does not prove model adoption.'],message:m,
    agentId:m.sender_agent_id,rowGroup:system?'system-message':m.sender_agent_id?undefined:(m.sender_type==='user'||m.sender_type==='human'?'human':'external'),
    label:(system?'System message':'Message')+' · #'+(m.seq??m.id.slice(0,8)),preview:(system?String(m.body||'').replace(/\s+/g,' ').trim():preview(m.body))||'Body not recorded',output:m.body};
   p.items.push(i);
   const call=byInvocation.get(JSON.stringify([m.source_run_id,m.source_invocation_id]));
   if(call&&!m.ambiguous){call.messages.push(m);call.publishedMessages.push(m.event);}
  }
  p.stats.deduplicatedReceipts=graph.messages.reduce((n,m)=>n+Math.max(0,m.events.length-1),0);
 }
 const files=new Map();
 for(const i of p.items){
  i.statuses=[];const status=(label,tone='neutral',kind='execution')=>i.statuses.push({label,tone,kind});
  if(i.track==='action'&&i.e.type==='tool.called'){
   i.input=args(i.e);i.result=toolResult(i);i.error=i.result.error;
   const parent=byInvocation.get(JSON.stringify([i.e.run_id,i.e.invocation_id]));
   const context=parent?.events.find(e=>e.type==='context.prepared');
   i.filePath=objectPath(i,context);
   const labels={file_read:'Read',file_write:i.e.data.name==='edit'?'Edit':'Write',file_delete:'Delete',file_list:'Search',execute:'Execute'};
   const command=String(i.input.command||''),head=command.trim().split(/\s+/)[0]?.split('/').pop();
   i.description=i.input.description||i.input.title||'';
   i.label=(labels[i.cat]||'Tool')+' · '+(i.filePath?i.filePath.split('/').pop():(/[;&|\n]/.test(command)?i.e.data.name:head)||i.e.data.name||'Unknown tool');
   if(i.result.error)status(i.result.exitCode===null?'Tool failed':'Command exited '+i.result.exitCode,'error');
   else if(!i.end)status('Result not recorded','unknown');
   else if(i.result.exitCode===0)status('Command exited 0','ok');
   else status('Tool returned','ok');
   if(i.result.stderr&&!i.result.error)status('Includes error output; see details','warning');
   if(i.filePath){
    const scope=i.e.experiment_id?'experiment:'+i.e.experiment_id:'run:'+i.e.run_id;
    const key=JSON.stringify([scope,i.filePath]);i.fileKey=key;
    if(!files.has(key))files.set(key,{key,path:i.filePath,operations:[],agents:new Set(),scope});
    const file=files.get(key);file.operations.push(i);if(i.e.agent_id)file.agents.add(i.e.agent_id);
   }
  }else if(i.track==='execution'&&!i.terminal){
   const reasons=i.events.filter(e=>e.type==='agent.turn_ended').map(e=>e.data?.reason?.kind);
   i.label='Agent execution';
   if(reasons.includes('max-tokens'))status('Model output truncated','warning','model');
   else if(reasons.includes('interrupted')||i.outcome==='cancelled')status('Execution interrupted','warning');
   else if(i.end?.data?.outcome==='succeeded')status('Completed','ok');
   else if(i.running)status('Running (as of end of log)','neutral');
   else if(i.error)status('Execution error: '+(i.outcome||i.end?.data?.outcome||'unknown'),'error');
   else status('Execution end state unknown','unknown');
   const recovered=i.messages?.some(m=>m.recovery);
   if(i.outcome==='publication_failed')status(recovered?'Message delivered after recovery':'Message publication failed/deferred',recovered?'ok':'warning','publication');
   else if(i.publishedMessages?.length)status('Message delivered','ok','publication');
   else if(i.outcome==='no_reply')status('No reply','neutral','publication');
   i.error=i.statuses.some(s=>s.tone==='error');
  }else if(i.track==='model'){
   const reason=i.response?.data?.message?.source?.replayState?.response?.stopReason;
   i.label='Model call · '+(i.e.data?.step??'');
   i.stopReason=reason||null;i.usage=i.response?.data?.usage||null;
   status(reason==='length'?'Output truncated':reason==='toolUse'?'Tool requested':i.response?'Model responded':'Full response not recorded',reason==='length'?'warning':i.response?'ok':'unknown','model');
  }else if(i.message){status(i.message.status,i.message.ambiguous?'warning':'ok','publication');}
  else if(i.e.type==='task.state_changed'){
   const d=i.e.data;i.label='Task state · '+(d.to_status==='done'?'done (completed)':(d.from_status||'unknown')+' → '+(d.to_status||'unknown'));
   i.agentId=i.e.agent_id;i.rowGroup=i.agentId?undefined:'system';i.track='state';
   status('State change recorded','ok','task');
  }else if(i.e.type==='message.submit_failed'){i.label='Message submission failed';status('Send did not succeed; see later records','warning','publication');}
  else if(i.e.type==='resource.service_called'||i.e.type==='world.tool_called'){
   const d=i.e.data||{};
   i.agentId=i.e.agent_id;i.rowGroup=i.agentId?undefined:'system';
   i.cat=d.mutated?'file_write':'file_read';
   i.label=serviceLabel(d);
   if(d.ok===false){const code=d.error_code||'ERROR';status('Rejected/conflict: '+code,(code==='CONFLICT'||code==='PRECONDITION_FAILED'||code==='VERSION_CONFLICT')?'warning':'error','execution');i.error=true;}
   else status(d.mutated?'Write committed':'Query succeeded','ok','execution');
  }else if(i.e.type==='workspace.fs_changed'){
   const d=i.e.data||{},signals=Array.isArray(d.concurrency_signals)?d.concurrency_signals:[];
   i.agentId=i.e.agent_id;i.rowGroup=i.agentId?undefined:'system';
   status((d.created||[]).length+' created · '+(d.modified||[]).length+' modified · '+(d.deleted||[]).length+' deleted','ok','workspace');
   if(signals.length)status('Concurrency signals '+signals.map(s=>s.type).join(' / '),'warning','concurrency');
  }else if(i.e.type==='scenario.event_fired'){
   const d=i.e.data||{},trigLabels={at:'Scheduled',task:'Task',file:'File',observer:'Observer',world:'Service resource'},tlabel=trigLabels[d.trigger]||d.trigger||'Event';
   i.rowGroup='system';i.label='Event fired · '+(d.event_id||tlabel);
   status(tlabel+' triggered'+(d.fire_no?' #'+d.fire_no:''),'ok','event');
  }
 }
 p.files=[...files.values()].map(f=>({...f,agents:[...f.agents],operations:f.operations.sort((a,b)=>a.start-b.start)})).sort((a,b)=>b.agents.length-a.agents.length||a.path.localeCompare(b.path));
 return p;
}

root.TraceModel={agentLabel,categories,time,scope,content,args,classify,project,decorate,messageText,toolResult,objectPath,preview,fileOperationLabel,serviceLabel,channelObservedLabel};if(typeof module!=='undefined')module.exports=root.TraceModel;
})(typeof globalThis!=='undefined'?globalThis:this);
