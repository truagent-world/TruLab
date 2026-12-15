'use strict';
const $=id=>document.getElementById(id),M=TraceModel;
let linkData={links:[],messages:[]},edgeSelection=null,edgeMode='both',expanded=new Set(),channelNames={},agentNames={};
let trace,projection,selected=null,origin=0,last=1,currentItems=[],loadVersion=0,selectedFile='',viewMode=['#metro','#timing'].includes(location.hash) || (!location.hash && location.pathname?.startsWith('/runs/')) ? 'metro' : 'timeline';
let highlightMetro=null;
const detailCards=new Map();let timelineScene=null,selectionAnchors=[];
const agentName=id=>agentNames[id]||id||'User / external';
const senderName=m=>m?.sender_type==='system'?'System':agentName(m?.sender_agent_id);
const recordAgent=i=>i.track==='file-association'?'File':i.track==='dependency'?'Message link':i.message?senderName(i.message):agentName(i.agentId||i.e.agent_id);
const sourceName=l=>senderName(linkData.messages.find(m=>m.key===l.message_key)||{sender_agent_id:l.source_agent_id});
const invocationKey=i=>JSON.stringify([i.e.run_id,i.e.invocation_id]);
const stamp=ms=>'T+'+((ms-origin)/1000).toFixed(3)+'s';
const fmt=x=>typeof x==='string'?x:JSON.stringify(x??null,null,2);
function node(tag,text,cls){const n=document.createElement(tag);if(text!=null)n.textContent=String(text);if(cls)n.className=cls;return n;}
function button(text,action,cls='btn'){const n=node('button',text,cls);n.type='button';n.addEventListener('click',action);return n;}
function preserveViewport(update,anchor){
 const x=window.scrollX,y=window.scrollY,top=anchor?.getBoundingClientRect().top,scrolls=[];
 for(let p=anchor?.parentElement;p&&p!==document.body;p=p.parentElement)scrolls.push([p,p.scrollLeft,p.scrollTop]);
 update();
 for(const [p,left,top]of scrolls){p.scrollLeft=left;p.scrollTop=top;}
 const delta=anchor?.isConnected&&top!==undefined?anchor.getBoundingClientRect().top-top:0;
 window.scrollTo({left:x,top:y+delta,behavior:'instant'});
}
function disclosure(label,populate,cls='record-card'){
 const panel=node('details',null,cls),summary=node('summary'),body=node('div',null,'record-content');
 summary.append(node('span',label,'record-summary-label'));panel.append(summary,body);
 let ready=false;
 panel.setOpen=open=>preserveViewport(()=>{
  if(open&&!ready){populate(body);body.append(button('Collapse this block',()=>{panel.setOpen(false);summary.focus({preventScroll:true});},'btn close-record'));ready=true;}
  panel.open=open;
 },summary);
 summary.addEventListener('click',event=>{event.preventDefault();panel.setOpen(!panel.open);});
 return panel;
}
const recordKey=i=>JSON.stringify([i.track,i.message?.key||i.associationKey||i.link?.link_id||[i.e.run_id,i.e.event_id],i.label]);
function recordDisclosure(i,label=i.label){
 const panel=disclosure(label,target=>renderDetail(i,target));panel.dataset.recordKey=recordKey(i);
 panel.querySelector('summary').addEventListener('click',()=>selectRecords([i]));return panel;
}
function openCard(key,create){
 let panel=detailCards.get(key);
 if(!panel){panel=create();detailCards.set(key,panel);$('detail-body').querySelector('.empty')?.remove();}
 $('detail-body').prepend(panel);
 // Move the existing panel, retaining its DOM and every expanded child.
 for(const other of detailCards.values())if(other!==panel)other.open=false;
 panel.setOpen(true);
}
function toggleInvocation(call,anchor=document.querySelector('.board')){
 viewMode='timeline';
 preserveViewport(()=>{const id=invocationKey(call),opening=!expanded.has(id);if(opening){expanded.add(id);}else expanded.delete(id);show(call);render();if(opening)focusRecord(call.tools?.[0]||call);},anchor);
}
function normalize(p){
 if(Array.isArray(p))p={events:p};if(p.event_id)p={events:[p]};
 if(p.sessions){const events=[],types={'turn/start':'agent.turn_started','turn/end':'agent.turn_ended','step/start':'step.started','step/end':'step.ended','tool/call':'tool.called','tool/result':'tool.returned','job/registered':'job.started','job/settled':'job.ended','user/message':'message.input','assistant/message':'message.output'};
  for(const s of p.sessions)for(const e of s.events)events.push({event_id:s.agent+':'+s.session_id+':'+e.seq,run_id:'import-local',type:types[e.type]||e.type,occurred_at:Number.isFinite(e.time)?new Date(e.time).toISOString():null,source:'dsh',source_seq:e.seq,agent_id:s.agent,channel_id:null,session_id:s.session_id,turn_id:e.data?.turn==null?null:String(e.data.turn),data:e.data||{}});
  p={events,warnings:['Legacy logs have no controller context or Channel records; associations remain unknown.']};
 }
 if(!p.events?.length)throw Error('No events found');
 const seen=new Set();for(const e of p.events){if(!e.event_id||!e.type)throw Error('Event is missing event_id / type');const k=JSON.stringify([e.run_id,e.event_id]);if(seen.has(k))throw Error('Duplicate event_id');seen.add(k);for(const k of ['occurred_at','observed_at'])if(e[k]!=null&&(!/(Z|[+-]\d{2}:\d{2})$/.test(e[k])||!Number.isFinite(Date.parse(e[k]))))throw Error('Timestamp must be timezone-aware ISO format');}
 return p;
}
function option(id,values,title){const e=$(id);e.replaceChildren(new Option(title,''));for(const v of [...new Set(values)].sort())e.add(new Option((id==='agent'?(v==='environment'?'Human / system':agentNames[v]):id==='channel'?channelNames[v]:null)||v,v));}
function channelDisplay(id,name,kind,task){
 if(!id)return;
 const base=name||channelNames[id]||id;
 let label=base;
 if(kind==='task')label=base+' · Task Channel'+(task?' '+task:'');
 else if(kind==='collab')label=base+' · Collaboration Channel';
 else if(name)label=name;
 channelNames[id]=label;
}
function channelKindText(e){
 const d=e.data||{},kind=e.channel_kind||d.channel_kind||(d.after&&d.after.kind);
 if(kind==='task')return 'Task Channel';
 if(kind==='collab')return 'Collaboration Channel';
 return null;
}
function boundTask(e){
 const d=e.data||{};
 return e.platform_task_id||d.platform_task_id||(d.after&&d.after.task_id)||null;
}
function resourceForm(d){
 const kind=d.resource_kind,op=String(d.op||'');
 if(kind==='file'||op.startsWith('file.'))return 'Controlled Files (file.*)';
 if(kind==='document'||op.startsWith('doc.'))return 'Documents (doc.*)';
 if(kind==='workspace'||op.startsWith('ws.'))return 'Controlled Workspaces (ws.*)';
 if(kind==='database'||op.startsWith('db.'))return 'Structured Database (db.*)';
 if(kind==='mount'||op.startsWith('mount.')||op.startsWith('mounts.'))return 'Read-Only External Mounts (mounts)';
 if(kind==='handler')return 'Domain handler (L2)';
 return 'Service resource';
}
async function load(p){
 const version=++loadVersion,normalized=normalize(p),graph=await MessageLinks.extractMessageLinks(normalized.events,normalized.recovery_receipts||[]);
 if(version!==loadVersion)return;
 trace=normalized;linkData=graph;expanded.clear();detailCards.clear();edgeSelection=null;selected=null;selectedFile='';edgeMode='both';$('all-links').checked=false;$('all-file-links').checked=false;agentNames={};channelNames={};updateDetailVisibility();
 for(const ch of trace.channels||[])channelDisplay(ch.channel_id,ch.channel_name,ch.channel_kind,ch.platform_task_id);
 for(const e of trace.events){
  if(e.agent_id&&(e.data?.agent_name||!agentNames[e.agent_id]))
   agentNames[e.agent_id]=M.agentLabel(e.scenario_id||trace.scenario_id,e.data?.agent_name||e.agent_id);
  const d=e.data||{},after=d.after||{};
  const name=e.channel_name||d.channel_name||after.name;
  const kind=e.channel_kind||d.channel_kind||after.kind;
  if(e.channel_id&&(name||kind))channelDisplay(e.channel_id,name,kind,e.platform_task_id||d.platform_task_id||after.task_id);
 }
 // Streaming deltas stay in the original trace. Their semantic events are already recorded separately.
 const events=trace.events.filter(e=>e.type!=='runtime.event');
 projection=M.decorate(M.project(events.length?events:trace.events),graph);
 projection.stats.raw=trace.events.length;
 const es=projection.events;if(!es.length)throw Error('Events have no valid timestamps');
 origin=M.time(es.find(e=>e.type==='run.started')||es[0]);last=projection.items.reduce((t,i)=>Math.max(t,i.stop??i.start),M.time(es[es.length-1]));if(last<=origin)last=origin+1000;
 option('agent',projection.items.map(i=>i.agentId||i.e.agent_id||'environment'),'All agents');
 option('channel',es.map(e=>e.channel_id||'unknown'),'All channels');option('run',es.map(e=>e.run_id||'unknown'),'All runs');
 option('task',es.map(e=>e.task_id||e.platform_task_id||'unknown'),'All tasks');option('experiment',es.map(e=>e.experiment_id||'unknown'),'All experiments');
 const s=projection.stats;
 $('view-title').textContent='Trace';document.title='Trace · TruLab';
 $('summary').textContent=(trace.synthetic?'Demo trace · ':'')+new Set(es.map(e=>e.agent_id).filter(Boolean)).size+' agents · '+s.invocations+' executions · '+s.actions+' tool calls · '+s.steps+' model steps';
 $('merge-note').textContent='Executions, message publication, and task state are shown separately. Select an execution to inspect its content, or a message to see its recorded recipients.';
 const uncertain=TraceIntegrity.audit(trace.events).filter(r=>r.status!=='closed');
 $('integrity-note').textContent=uncertain.length?uncertain.length+(uncertain.length===1?' controller session is':' controller sessions are')+' missing complete end records; this does not mean the task is unfinished.':'';
 $('extraction').textContent=s.raw+' raw events · '+s.deduplicatedReceipts+' duplicate message receipts merged · Purple: message context; blue: same-file operations.';
 $('warnings').replaceChildren();for(const w of [...(trace.warnings||[]),...graph.limitations,...(graph.stats.ambiguous_matches?['Message version or source conflicts exist; their links were not drawn.']:[]),...(graph.stats.body_mismatches?['Some message bodies do not match context digests; they were not linked.']:[])])$('warnings').append(node('li',w));
 $('detail-body').replaceChildren(node('p','Select a record to expand it here; switching records collapses the previous detail while nested items expand independently.','empty'));$('error').textContent='';
 renderFiles();render();
}
function matches(i){const e=i.e;return(!$('task').value||(e.task_id||e.platform_task_id||'unknown')===$('task').value)&&(!$('experiment').value||(e.experiment_id||'unknown')===$('experiment').value)&&(!$('agent').value||(i.agentId||e.agent_id||'environment')===$('agent').value)&&(!$('channel').value||(e.channel_id||'unknown')===$('channel').value)&&(!$('run').value||(e.run_id||'unknown')===$('run').value);}
function rowKey(i){return i.rowGroup||i.agentId||i.e.agent_id||(i.track==='message'?'human':'system');}
function render(){
 if(!projection)return;
 $('timeline-board').hidden=viewMode!=='timeline';$('metro-board').hidden=viewMode!=='metro';
 currentItems=projection.items.filter(i=>matches(i)&&(!$('category').value||i.cat===$('category').value)&&($('system-toggle').checked||rowKey(i)!=='system'));
 highlightMetro=null;
 if(viewMode==='timeline'){
 const timeline=$('timeline');
 timelineScene=MazeTimeline.render({container:timeline,items:currentItems,viewportWidth:$('board-scroll').clientWidth,zoom:Number($('zoom').value),links:linkData.links,timeItems:[...projection.items,...projection.events.map(e=>({start:M.time(e),stop:M.time(e)}))],compact:$('compact-time').checked,expanded,origin,end:last,names:agentNames,channelNames,showSystem:$('system-toggle').checked,
  revealed:(edgeSelection?.items||[]).filter(i=>i.track==='state'),files:projection.files.filter(f=>f.agents.length>1&&($('all-file-links').checked||f.key===selectedFile)),onFileSelect:(file,ops)=>showFileAssociation(file,ops,true),onSelect:i=>show(i,true),onMessage:showPublished,onGroup:items=>showGroup(items,true),onExpand:toggleInvocation});
 MazeTimeline.seek(last,false);updateTimelinePosition();
 }else{
  timelineScene=null;
  highlightMetro=TraceViews.renderMetro($('metro-board'),{items:currentItems,links:linkData.links,files:projection.files.filter(f=>$('all-file-links').checked||f.key===selectedFile),names:agentNames,origin,end:last,zoom:Number($('zoom').value)||1,presentation:trace.presentation,onSelect:i=>show(i,true),onGroupSelect:(items,label)=>showGroup(items,true,label),onLinkSelect:l=>showDependency(l),onFileSelect:(file,ops)=>showFileAssociation(file,ops,true)});
 }
 drawDependencies();renderOutcomes();
 for(const [mode,id]of [['timeline','view-timeline'],['metro','view-metro']])$(id).setAttribute('aria-pressed',String(viewMode===mode));
 $('time-note').textContent=viewMode==='timeline'?'Recorded event order and handoffs. Blue dashed lines link shared files; one violet pulse travels each recorded message path.':'Select a bar or marker to see details below.';
 for(const b of document.querySelectorAll('[data-invocation-toggle]')){const open=expanded.has(b.dataset.invocationToggle);b.textContent=open?'Collapse steps in timeline':'Expand steps in timeline';b.setAttribute('aria-expanded',String(open));}
}
for(const [mode,id]of [['timeline','view-timeline'],['metro','view-metro']])$(id).addEventListener('click',()=>{viewMode=mode;render();});
function fields(target,rows){
 const dl=node('dl',null,'record-fields');
 for(const [key,value]of rows){if(value===undefined||value===null||value==='')continue;dl.append(node('dt',key),node('dd',String(value)));}
 target.append(dl);
}
function block(target,title,text,folded=false){
 if(text===undefined||text===null||text==='')return;
 if(folded){const section=disclosure(title,body=>body.append(node('pre',fmt(text),'record-text')),'record-section record-fold');target.append(section);return section;}
 const section=node('section',null,'record-section');section.append(node('h3',title));
 section.append(node('pre',fmt(text),'record-text'));target.append(section);return section;
}
function badges(target,statuses){const box=node('div',null,'status-badges');for(const s of statuses||[])box.append(node('span',s.label,'status-badge '+s.tone));target.append(box);}
function recordLabel(i){
 if(i.track!=='execution'||i.terminal)return i.label;
 const calls=projection.items.filter(c=>c.track==='execution'&&!c.terminal&&(c.agentId||c.e.agent_id)===(i.agentId||i.e.agent_id)).sort((a,b)=>a.start-b.start);
 const index=calls.indexOf(i);return index<0?i.label:'Execution '+(index+1);
}
function actionList(target,items,title){
 if(!items?.length)return;const section=node('section',null,'record-section');section.append(node('h3',title));
 const list=node('div',null,'operation-list');for(const i of items){const panel=recordDisclosure(i,stamp(i.start)+' · '+recordAgent(i)+' · '+recordLabel(i));panel.querySelector('summary').append(node('span',(i.statuses||[]).map(s=>s.label).join(' / '),'operation-status'));list.append(panel);}
 section.append(list);target.append(section);
}
function messageDetail(target,m){

 fields(target,[['Sender',senderName(m)],['Channel',channelNames[m.channel_id]||m.channel_id],['Message ID',m.id],['Message sequence',m.seq],
  ['Send confirmed at',m.sent_at],['Server timestamp',m.server_created_at],['First observed at',m.event.occurred_at||m.event.observed_at]]);
 block(target,'Message body',m.body??'Multiple body versions exist; check the raw record.');
 const receivers=node('section',null,'record-section');receivers.append(node('h3','Recorded context recipients'));
 if(!m.consumers.length)receivers.append(node('p','No later context inclusion records; this does not mean Channel members did not see it.','note'));
 for(const l of m.consumers)receivers.append(recordDisclosure(dependencyRecord(l),agentName(l.target_agent_id)+' · '+stamp(Date.parse(l.context_prepared_at))+(l.partial?' · Partial message':'')));
 target.append(receivers);
 if(m.recovery){block(target,'Recovery evidence',m.recovery,true);target.append(node('p','The original execution\'s publication failure is retained; the later recovered delivery is shown separately here.','note'));}
}
function renderDetail(i,target){
 badges(target,i.statuses);
 if(!['file-association','dependency'].includes(i.track))fields(target,[['Agent',recordAgent(i)],['Type',(M.categories[i.cat]||M.categories.other).label],['Channel',channelNames[i.e.channel_id]||i.e.channel_id],['Channel kind',channelKindText(i.e)],['Bound task',boundTask(i.e)],['Experiment',i.e.experiment_id],['Timestamp',i.e.occurred_at||i.e.observed_at],['Relative time',stamp(i.start)],
  ['Duration',i.stop!==null&&i.stop!==undefined?((i.stop-i.start)/1000).toFixed(3)+' s':null],['Description',i.description]]);
 if(i.track==='execution'){
  const toggle=button(expanded.has(invocationKey(i))?'Collapse steps in timeline':'Expand steps in timeline',()=>toggleInvocation(i,toggle));toggle.dataset.invocationToggle=invocationKey(i);toggle.setAttribute('aria-expanded',String(expanded.has(invocationKey(i))));target.append(toggle);
  const context=i.events.find(e=>e.type==='context.prepared');
  fields(target,[['Tool operations',i.tools?.length||0],['Model steps',i.nativeSteps?.length||0],['Session resumed',context?.data.resumed?'Yes':'No'],['Historical outcome',i.outcome],['Linked Channel messages',i.messages?.length||0]]);
  const incoming=linkData.links.filter(l=>l.target_run_id===i.e.run_id&&l.target_invocation_id===i.e.invocation_id);
  const section=node('section',null,'record-section');section.append(node('h3','Messages entering this execution'));
  if(!incoming.length)section.append(node('p','No new messages to link; expand the full input for the task root message and retained session context.','note'));
  for(const l of incoming)section.append(recordDisclosure(dependencyRecord(l),sourceName(l)+' → '+agentName(l.target_agent_id)+' · Message #'+(l.evidence.included_record.seq??l.message_id.slice(0,8))));
  target.append(section);
  for(const m of i.messages||[]){const message=projection.items.find(item=>item.message?.key===m.key);if(message)target.append(recordDisclosure(message,'Message #'+(m.seq??m.id.slice(0,8))+' · '+m.status));}
  actionList(target,i.tools,'Tool operations (chronological)');actionList(target,i.nativeSteps,'Model calls');
  block(target,'Full execution input (including task root message)',context?.data.prompt,true);
 }else if(i.message){messageDetail(target,i.message);}
 else if(i.track==='dependency'){
  const l=i.link,m=linkData.messages.find(m=>m.key===l.message_key);
   const times=dependencyTimes(l,i.edgeLeg);
   fields(target,[['Relation',i.edgeLeg==='publication'?'Execution produced and published message':'Message entered context'],[times.leftLabel,formatEndpoint(times.left)],[times.rightLabel,formatEndpoint(times.right)],['Time between endpoints',formatDelta(times.delta)],['Send confirmation',m?.sent_at||'Not recorded separately'],['Context inclusion time',l.context_prepared_at],['Included scope',l.partial?'Partial message':'Full message']]);
   target.append(node('p','Endpoint times are the record times shown on the graph; the delta includes execution, waiting, or scheduling and is not network transfer latency.','note'));
  target.append(node('p',l.semantics,'note'));block(target,'Message body',m?.body);
  block(target,'Context inclusion record',l.evidence.included_record,true);
  const call=projection.items.find(c=>c.track==='execution'&&c.e.run_id===l.target_run_id&&c.e.invocation_id===l.target_invocation_id);
  if(call)target.append(recordDisclosure(call,'Receiving execution · '+agentName(call.agentId||call.e.agent_id)+' · '+stamp(call.start)));
 }else if(i.track==='file-association'){
   fields(target,[['Associated file',i.file.path],['Relation','Same-path operation association (version transfer not verified)']]);
   actionList(target,i.operations,'Read/write operations in this blue link');
   actionList(target,i.file.operations,'All recorded operations on this file');
  }else if(i.result){
  const a=i.input;
  if(i.filePath){fields(target,[['File path',i.filePath],['Version relation','Not captured in this batch; version transfer is not inferred']]);const file=projection.files.find(f=>f.key===i.fileKey);if(file)target.append(disclosure('Same-file operations',body=>fileOperations(file,body)));}
  if(a.command)block(target,'Executed command',a.command);
  const rest=Object.entries(a).filter(([k])=>!['command','content','description','path','file_path','filePath'].includes(k));
  if(rest.length)fields(target,rest.map(([k,v])=>[k,typeof v==='object'?fmt(v):v]));
  if(a.content!==undefined)block(target,'Written content',a.content);
  if(a.old_string!==undefined||a.new_string!==undefined){block(target,'Before replacement',a.old_string);block(target,'After replacement',a.new_string);}
  if(i.result.diffs.length)block(target,'Tool-recorded diffs',i.result.diffs);
  fields(target,[['Exit code',i.result.exitCode],['Tool operation',i.result.operation]]);
  const text=i.result.stdout;
  const body=i.cat==='file_read'?text.match(/<content>\n([\s\S]*?)\n<\/content>/)?.[1]||text:text;
  block(target,i.cat==='file_read'?'Read result':'Tool output',body);
  block(target,'Error output',i.result.stderr);
 }else if(i.track==='model'){
  const response=i.response?.data?.message;
  fields(target,[['Model',response?.source?.model],['Stop reason',i.stopReason],['Input tokens',i.usage?.inputTokens],['Output tokens',i.usage?.outputTokens],['Cache read tokens',i.usage?.cacheReadTokens]]);
  const text=M.messageText(response);block(target,'Model output',text||'No text reply; check tool requests or the raw record.');
  actionList(target,i.tools,'Tools requested by this model call');
  const extra=response?.content?.filter(c=>!['text','tool-call'].includes(c.type));
  if(extra?.length)block(target,'Other model content (raw record)',extra,true);
  for(const [n,m]of(i.context||[]).entries())block(target,'Recorded model input '+(n+1),M.messageText(m.data.message),true);
 }else if(i.e.type==='task.state_changed'){
  const d=i.e.data;fields(target,[['Task',d.task_id||i.e.platform_task_id],['Action',d.action],['From state',d.from_status],['To state',d.to_status]]);
 }else if(i.e.type==='resource.service_called'||i.e.type==='world.tool_called'){
  const d=i.e.data||{};
  fields(target,[['Resource type',resourceForm(d)],['Action',d.op],['Result',d.ok===false?'Failed':'Succeeded'],['State changed',d.mutated?'Yes':'No'],['Error code',d.error_code],['Target objects',Array.isArray(d.target_keys)&&d.target_keys.length?d.target_keys.join(', '):null]]);
  if(d.ok && Array.isArray(d.revisions))for(const r of d.revisions){
   if(!r?.resource_key)continue;
   if(Number.isSafeInteger(r.read_rev))fields(target,[['Read revision',r.resource_key+' · rev '+r.read_rev]]);
   else if(Number.isSafeInteger(r.before_rev)&&Number.isSafeInteger(r.after_rev))
    fields(target,[['Committed revision',r.resource_key+' · rev '+r.before_rev+' → '+r.after_rev]]);
  }
  if(d.error_code==='CONFLICT'&&d.details?.expected_rev!=null&&d.details.current_rev!=null)
   fields(target,[['Version conflict','Submitted against rev '+d.details.expected_rev+'; current rev is '+d.details.current_rev]]);
  if(d.error)block(target,'Error message',d.error);
  if(d.details)block(target,'Structured details',d.details,true);
  if(Array.isArray(d.concurrency_signals)&&d.concurrency_signals.length)block(target,'Concurrency signals',d.concurrency_signals,true);
 }else if(i.e.type==='workspace.fs_changed'){
  const d=i.e.data||{},signals=Array.isArray(d.concurrency_signals)?d.concurrency_signals:[];
  fields(target,[['Workspace',d.workspace],['Actor',d.actor],['Created',(d.created||[]).length],['Modified',(d.modified||[]).length],['Deleted',(d.deleted||[]).length]]);
  if((d.created||[]).length)block(target,'Created paths',d.created);
  if((d.modified||[]).length)block(target,'Modified paths',d.modified);
  if((d.deleted||[]).length)block(target,'Deleted paths',d.deleted);
  if((d.changes||[]).length)block(target,'Per-file changes',d.changes,true);
  if(signals.length)block(target,'Concurrency signals',signals,true);
 }else if(i.e.type==='scenario.event_fired'){
  const d=i.e.data||{},trigLabels={at:'Scheduled (at)',task:'Task state (task)',file:'File condition (file)',observer:'Event observer (observer)',world:'Service resource condition (world)'};
  fields(target,[['Event ID',d.event_id],['Trigger type',trigLabels[d.trigger]||d.trigger],['Fire count',d.fire_no],['Experiment active clock',d.fired_at_elapsed!==undefined?'T+'+d.fired_at_elapsed+'s':null]]);
  if(d.actions)block(target,'Executed actions',d.actions);
 }else{fields(target,Object.entries(i.e.data||{}).filter(([,v])=>v===null||typeof v!=='object'));for(const[k,v]of Object.entries(i.e.data||{}))if(v&&typeof v==='object')block(target,k,v,true);}
 for(const note of i.notes||[])target.append(node('p',note,'note'));
 block(target,'Raw JSON · original events and IDs preserved',i.events,true);
}
function updateDetailVisibility(){
 for(const id of ['selection-preview','record-detail','file-browser'])$(id).hidden=!selected;
}
function selectRecords(items){
 const previous=edgeSelection?.items||[];selected=items[0]||null;edgeSelection=items.length?{items}:null;edgeMode='both';updateDetailVisibility();
 if(viewMode==='timeline'&&[...previous,...items].some(i=>i.track==='state'))render();else drawDependencies();
 const i=selected;$('selection-preview').textContent=items.length>1?'Selected '+items.length+' records: '+items.map(item=>recordAgent(item)+' · '+recordLabel(item)).join('; '):i?(recordAgent(i)+' · '+i.label+': '+(i.message?(i.preview||M.preview(i.message.body)):i.description||(i.tools||[]).map(t=>t.label).join('; ')||(i.statuses||[]).map(s=>s.label).join(' / '))):'Select a node to preview its summary and links; full records expand in the detail panel below.';
}
function sameSelection(items){
 const current=edgeSelection?.items||[];return items.length===current.length&&items.every((i,n)=>recordKey(i)===recordKey(current[n]));
}
function show(i,toggle=false){
 preserveViewport(()=>{
  if(toggle&&sameSelection([i])){selectRecords([]);return;}
  selectRecords([i]);openCard(recordKey(i),()=>recordDisclosure(i,recordAgent(i)+(i.track==='file-association'?'':' · '+stamp(i.start))+' · '+i.label));
 },document.querySelector('.board'));
}
function showGroup(items,toggle=false,title=''){preserveViewport(()=>{
 if(toggle&&sameSelection(items)){selectRecords([]);return;}
 selectRecords(items);openCard('group:'+JSON.stringify([title,items.map(recordKey)]),()=>{
 const panel=disclosure(title||items.length+' records',target=>actionList(target,items,'Matching records · '+items.length));
 panel.querySelector('summary').addEventListener('click',()=>selectRecords(items));return panel;
});
},document.querySelector('.board'));}
function showMessage(m){const i=projection.items.find(i=>i.message?.key===m.key);if(i)show(i);}
function showPublished(call){if(call.messages?.length)showMessage(call.messages[0]);else show(call);}
function dependencyTimes(link,leg='context'){
 const message=linkData.messages.find(m=>m.key===link.message_key),item=projection.items.find(i=>i.message?.key===link.message_key);
 const source=projection.items.find(i=>i.track==='execution'&&i.e.run_id===link.source_run_id&&i.e.invocation_id===link.source_invocation_id);
 const target=projection.items.find(i=>i.track==='execution'&&i.e.run_id===link.target_run_id&&i.e.invocation_id===link.target_invocation_id);
 const messageTime=item?.start??message?.start??Date.parse(message?.event?.occurred_at||message?.event?.observed_at);
 const left=leg==='publication'?source?.start:messageTime,right=leg==='publication'?messageTime:target?.start??Date.parse(link.context_prepared_at);
 const messageLabel='Message #'+(message?.seq??link.message_id)+' · '+(message?.sent_at?'Send confirmed':'First observed');
 return{left,right,delta:Number.isFinite(left)&&Number.isFinite(right)?right-left:null,leftLabel:leg==='publication'?sourceName(link)+' · Sending execution start':messageLabel,rightLabel:leg==='publication'?messageLabel:agentName(link.target_agent_id)+(target?' · Receiving execution start':' · Context prepared')};
}
function formatEndpoint(time){return Number.isFinite(time)?stamp(time)+' · '+new Date(time).toISOString():'Not recorded';}
function formatDelta(delta){return delta===null?'Cannot compute (time not recorded)':(delta/1000).toFixed(3)+' s'+(delta<0?' (receipt recorded before message observation; shown as recorded)':'');}
function dependencyRecord(link,leg='context'){
 const m=linkData.messages.find(m=>m.key===link.message_key),context=trace.events.find(e=>e.event_id===link.context_event_id&&e.run_id===link.target_run_id),times=dependencyTimes(link,leg);
 const endpoint=projection.items.find(i=>i.track==='execution'&&i.e.run_id===(leg==='publication'?link.source_run_id:link.target_run_id)&&i.e.invocation_id===(leg==='publication'?link.source_invocation_id:link.target_invocation_id));
 const e=context||m?.event;
 return{e,track:'dependency',cat:'message_send',label:leg==='publication'?sourceName(link)+' · Execution produced message':sourceName(link)+' → '+agentName(link.target_agent_id)+' · Message entered context',
  description:times.leftLabel+' '+(Number.isFinite(times.left)?stamp(times.left):'Not recorded')+' → '+times.rightLabel+' '+(Number.isFinite(times.right)?stamp(times.right):'Not recorded')+'; delta '+formatDelta(times.delta),
  link,edgeLeg:leg,start:Number.isFinite(times.right)?times.right:Date.parse(link.context_prepared_at),stop:null,events:[endpoint?.e,...(m?.events||[]),context].filter(Boolean),notes:[],statuses:[]};
}
function showDependency(link,leg='context',toggle=false){show(dependencyRecord(link,leg),toggle);}
function showFileAssociation(file,operations,toggle=false){
 const first=operations[0];if(!first)return;
 const i={e:first.e,track:'file-association',cat:'file_read',file,operations,associationKey:JSON.stringify([file.key,operations.map(recordKey)]),label:'Associated file · '+file.path.split('/').pop(),start:first.start,stop:null,
  description:operations.map(op=>recordAgent(op)+' '+M.fileOperationLabel(op)+' '+stamp(op.start)).join('; ')+'; same-path association; version transfer not verified',
  events:operations.flatMap(op=>op.events||[op.e]),notes:[],statuses:[]};
 show(i,toggle);
}
function linksForSelection(items){
 return linkData.links.filter(l=>items.some(i=>{
  if(i.link)return i.edgeLeg==='publication'?l.message_key===i.link.message_key:l.link_id===i.link.link_id;
   if(i.track==='file-association')return false;
  if(i.message)return l.message_key===i.message.key;
  if(!i.e.invocation_id)return false;
  const incoming=l.target_run_id===i.e.run_id&&l.target_invocation_id===i.e.invocation_id;
  const outgoing=l.source_run_id===i.e.run_id&&l.source_invocation_id===i.e.invocation_id;
  return edgeMode==='incoming'?incoming:edgeMode==='outgoing'?outgoing:incoming||outgoing;
 }));
}
function selectedLinks(){return $('all-links').checked?linkData.links:linksForSelection(edgeSelection?.items||[]);}
function drawDependencies(){
 if(!projection)return;const links=selectedLinks(),all=$('all-links').checked,items=edgeSelection?.items||[];
 $('dependency-list').replaceChildren();$('dependency-controls').hidden=!edgeSelection&&!all;
 for(const [id,mode]of [['both-links','both'],['incoming','incoming'],['outgoing','outgoing']]){
  $(id).hidden=all||items.every(i=>i.message||i.link);$(id).setAttribute('aria-pressed',String(edgeMode===mode));
 }
 $('clear-links').textContent=all?'Hide message links':'Clear selection';
 $('dependency-selection').textContent=all?'All recorded message links':items.length>1?'Selected '+items.length+' records':items[0]?agentName(items[0].agentId||items[0].e.agent_id)+' · '+items[0].label:'';
 for(const l of links)$('dependency-list').append(button(sourceName(l)+' → '+agentName(l.target_agent_id)+' · #'+(l.evidence.included_record.seq??l.message_id.slice(0,8)),()=>showDependency(l),'link-choice'));
 const activeLinkIds=all?new Set(linksForSelection(items).map(l=>l.link_id)):null;
 const drawn=viewMode==='metro'?(highlightMetro?.(items,links,activeLinkIds)||{hidden:links.length}):MazeTimeline.drawLinks(links,(link,leg)=>showDependency(link,leg,true),activeLinkIds);
 selectionAnchors=viewMode==='metro'?[]:MazeTimeline.markSelection(items);
 const key=JSON.stringify(items.map(recordKey));for(const b of document.querySelectorAll('.outcome'))b.setAttribute('aria-pressed',String(b.dataset.selectionKey===key));
 $('dependency-count').textContent=links.length?links.length+(links.length===1?' context link':' context links')+(drawn.hidden?'; '+drawn.hidden+' hidden by endpoint filters':''):'No recorded context links';
}
function renderOutcomes(){
 const target=$('outcome-strip');target.replaceChildren();const states=new Map();
 function add(label,items,tone){
  const choice=button(label,()=>{
   if(items.length===1)show(items[0],true);else showGroup(items,true,label);
   if(selected&&selectionAnchors.length){const scroll=$('board-scroll');scroll.scrollLeft=Math.max(0,Math.min(...selectionAnchors.map(a=>a.rect.x))-130);scroll.scrollTop=Math.max(0,Math.min(...selectionAnchors.map(a=>a.rect.y))-82);updateTimelinePosition();}
  },'btn outcome '+tone);
  choice.dataset.selectionKey=JSON.stringify(items.map(recordKey));choice.setAttribute('aria-pressed',String(sameSelection(items)));target.append(choice);
 }
 for(const i of currentItems.filter(i=>i.e.type==='task.state_changed').sort((a,b)=>a.start-b.start))states.set(JSON.stringify([i.e.experiment_id||i.e.run_id,i.e.data.task_id||i.e.platform_task_id]),i);
 const failures=currentItems.filter(i=>i.track==='action'&&i.error);
 if(viewMode==='metro'){
  const groups=new Map();
  for(const i of states.values()){
   const status=i.e.data.to_status||'unknown';
   if(!groups.has(status))groups.set(status,[]);
   groups.get(status).push(i);
  }
  for(const [status,items] of groups)add(items.length+' '+(items.length===1?'task':'tasks')+' '+status,items,status==='done'?'ok':'');
  if(failures.length)add(failures.length+' unsuccessful '+(failures.length===1?'action':'actions'),failures,'error');
 }else{
  for(const i of states.values())add(i.label+' · '+(i.e.task_id||i.e.platform_task_id||'Task'),[i],i.e.data.to_status==='done'?'ok':'');
  if(failures.length)add(failures.length+(failures.length===1?' tool failure':' tool failures')+' · view commands and exit codes',failures,'error');
 }
 const clipped=currentItems.filter(i=>i.track==='execution'&&i.statuses?.some(s=>s.label==='Model output truncated'));
 if(clipped.length)add(clipped.length+(clipped.length===1?' execution':' executions')+' with model truncation',clipped,'warning');
 const restored=currentItems.filter(i=>i.message?.recovery);
 if(restored.length)add(restored.length+(restored.length===1?' recovered delivery':' recovered deliveries'),restored,'ok');
}

function renderFiles(){
 const select=$('file-object');select.replaceChildren(new Option('Select a file to view shared operations',''));
 for(const f of projection.files)select.add(new Option(f.path.split('/').pop()+' · '+f.agents.length+' agent'+(f.agents.length===1?'':'s')+' / '+f.operations.length+' operation'+(f.operations.length===1?'':'s'),f.key));
 if(projection.files.some(f=>f.key===selectedFile))select.value=selectedFile;
 const graphSelect=$('graph-file');graphSelect.replaceChildren(new Option('No file links',''));for(const f of projection.files)graphSelect.add(new Option(f.path.split('/').pop(),f.key));graphSelect.value=projection.files.some(f=>f.key===selectedFile&&f.agents.length>1)?selectedFile:'';graphSelect.disabled=$('all-file-links').checked;
 $('file-count').textContent=projection.files.length+' recorded path'+(projection.files.length===1?'':'s')+'; only explicit file tool operations are listed; reads and writes inside commands may not be captured.';
 renderFileOperations();
}
function renderFileOperations(){
 const target=$('file-operations');target.replaceChildren();
 const file=projection.files.find(f=>f.key===selectedFile);if(!file)return;
 fileOperations(file,target);
}
function fileOperations(file,target){target.append(node('p',file.path,'file-path'),node('p','Same-path operation list; does not imply verified version transfer; covers all recorded operations in this experiment.','note'));actionList(target,file.operations,'File operations');}
function setZoom(value,pointerX){
 if(viewMode==='metro'){
  const before=$('metro-board').querySelector('.metro-scroll');
  const position=before?(before.scrollLeft+before.clientWidth/2)/before.scrollWidth:0;
  $('zoom').value=CanvasNavigation.clampZoom(value);
  $('zoom-label').textContent=Math.round(Number($('zoom').value)*100)+'%';
  render();
  const after=$('metro-board').querySelector('.metro-scroll');
  if(after)after.scrollLeft=position*after.scrollWidth-after.clientWidth/2;
  return;
 }
 const scroll=$('board-scroll'),timeline=$('timeline'),oldWidth=timeline.getBoundingClientRect().width,oldScroll=scroll.scrollLeft;const pointer=pointerX??scroll.clientWidth/2;$('zoom').value=CanvasNavigation.clampZoom(value);$('zoom-label').textContent=Math.round(Number($('zoom').value)*100)+'%';render();const newWidth=timeline.getBoundingClientRect().width;scroll.scrollLeft=CanvasNavigation.anchoredScroll({oldWidth,newWidth,scrollLeft:oldScroll,pointerX:pointer,labelWidth:106,rightPadding:120});updateTimelinePosition();requestAnimationFrame(drawDependencies)}
$('zoom').addEventListener('input',()=>setZoom(Number($('zoom').value)));
$('zoom-in').addEventListener('click',()=>setZoom(Number($('zoom').value)*1.4));
$('zoom-out').addEventListener('click',()=>setZoom(Number($('zoom').value)/1.4));
function fitCanvas(){expanded.clear();setZoom(1);$('board-scroll').scrollLeft=0;$('board-scroll').scrollTop=0;updateTimelinePosition()}
$('overview-options').addEventListener('click',()=>{const shell=$('viewer-shell'),open=shell.getAttribute('data-options')!=='open';shell.setAttribute('data-options',open?'open':'closed');$('overview-options').setAttribute('aria-expanded',String(open));});
$('fit-canvas').addEventListener('click',fitCanvas);
function focusRecord(item){
 if(!timelineScene?.x)return;const scroll=$('board-scroll'),anchor=timelineScene.recordAnchors?.get(item);
 scroll.scrollLeft=Math.max(0,timelineScene.x(item.start)-130);
 if(anchor?.rect)scroll.scrollTop=Math.max(0,anchor.rect.y-82);updateTimelinePosition();
}
function updateTimelinePosition(){
 const scroll=$('board-scroll'),slider=$('time-pan');
 if(!timelineScene?.scale)return;
 const max=Math.max(0,scroll.scrollWidth-scroll.clientWidth);slider.max=String(max);slider.value=String(Math.min(max,scroll.scrollLeft));slider.disabled=!max;
 MazeTimeline.scroll?.(scroll.scrollLeft,scroll.scrollTop);
 const span=timelineScene.scale.span,from=timelineScene.scale.at(scroll.scrollLeft/span),to=timelineScene.scale.at((scroll.scrollLeft+scroll.clientWidth-106)/span);
 $('time-position').textContent='T+'+((from-origin)/1000).toFixed(1)+'s — '+((to-origin)/1000).toFixed(1)+'s';
 $('time-prev').disabled=scroll.scrollLeft<=0;$('time-next').disabled=scroll.scrollLeft>=max-1;
}
$('board-scroll').addEventListener('scroll',updateTimelinePosition);
$('time-pan').addEventListener('input',()=>{$('board-scroll').scrollLeft=Number($('time-pan').value);updateTimelinePosition();});
for(const [id,direction]of [['time-prev',-1],['time-next',1]])$(id).addEventListener('click',()=>{$('board-scroll').scrollLeft+=direction*$('board-scroll').clientWidth*.8;updateTimelinePosition();});
$('focus-call').addEventListener('click',()=>{const call=selected?.track==='execution'?selected:projection.items.find(i=>i.track==='execution'&&i.e.invocation_id===selected?.e.invocation_id&&i.e.run_id===selected?.e.run_id);if(!call)return;render();focusRecord(call);});

$('board-scroll').addEventListener('wheel',event=>{if(event.shiftKey&&!event.ctrlKey&&!event.metaKey){event.preventDefault();$('board-scroll').scrollLeft+=event.deltaY||event.deltaX;updateTimelinePosition();return;}if(!event.ctrlKey&&!event.metaKey)return;event.preventDefault();const r=$('board-scroll').getBoundingClientRect();setZoom(Number($('zoom').value)*Math.exp(-event.deltaY*.003),event.clientX-r.left)},{passive:false});
let pan=null;
$('board-scroll').addEventListener('pointerdown',e=>{if(e.button!==0||e.target.closest('[role=button],button,input,select'))return;pan={x:e.clientX,y:e.clientY,left:$('board-scroll').scrollLeft,top:$('board-scroll').scrollTop};$('board-scroll').setPointerCapture(e.pointerId);$('board-scroll').classList.add('panning')});
$('board-scroll').addEventListener('pointermove',e=>{if(pan){$('board-scroll').scrollLeft=pan.left-(e.clientX-pan.x);$('board-scroll').scrollTop=pan.top-(e.clientY-pan.y);updateTimelinePosition();}});
for(const event of ['pointerup','pointercancel','lostpointercapture'])$('board-scroll').addEventListener(event,()=>{pan=null;$('board-scroll').classList.remove('panning')});
$('board-scroll').addEventListener('dblclick',e=>{if(!e.target.closest('[role=button],button'))fitCanvas()});
$('fullscreen-canvas').addEventListener('click',async()=>{try{if(document.fullscreenElement)await document.exitFullscreen();else await document.querySelector('.board').requestFullscreen()}catch(e){$('error').textContent='Fullscreen could not be enabled; zooming and dragging the canvas still work.'}});
document.addEventListener('fullscreenchange',()=>{$('fullscreen-canvas').textContent=document.fullscreenElement?'Exit fullscreen':'Fullscreen canvas';requestAnimationFrame(render)});


$('both-links').addEventListener('click',()=>{edgeMode='both';drawDependencies()});
$('incoming').addEventListener('click',()=>{edgeMode='incoming';drawDependencies()});
$('outgoing').addEventListener('click',()=>{edgeMode='outgoing';drawDependencies()});
$('all-links').addEventListener('change',()=>preserveViewport(drawDependencies,document.querySelector('.board')));
$('clear-links').addEventListener('click',()=>preserveViewport(()=>{$('all-links').checked=false;selectRecords([]);},document.querySelector('.board')));
for(const [key,cat]of Object.entries(M.categories)){const span=node('span'),dot=node('i');dot.style.background=cat.color;span.append(dot,document.createTextNode(cat.label));$('legend').append(span);$('category').add(new Option(cat.label,key));}
$('legend').append(node('span','Purple arrows = message entered context; blue dashed lines = same-file operations, not verified version transfer'));
$('system-toggle').addEventListener('change',render);
$('compact-time').addEventListener('change',()=>{render();$('board-scroll').scrollLeft=0;});
for(const id of ['agent','channel','run','task','experiment'])$(id).addEventListener('change',render);
$('category').addEventListener('change',render);
window.addEventListener('resize',()=>{if(projection)render();});
function chooseFile(value){selectedFile=value;renderFiles();render();}
$('file-object').addEventListener('change',()=>chooseFile($('file-object').value));
$('graph-file').addEventListener('change',()=>chooseFile($('graph-file').value));
$('all-file-links').addEventListener('change',()=>preserveViewport(()=>{renderFiles();render();},document.querySelector('.board')));
$('clear-all-links').addEventListener('click',()=>preserveViewport(()=>{$('all-links').checked=false;$('all-file-links').checked=false;selectedFile='';selectRecords([]);if(projection){renderFiles();render();}},document.querySelector('.board')));
$('upload').addEventListener('click',()=>$('file').click());
$('file').addEventListener('change',async()=>{try{await load(TraceIntegrity.parse(await $('file').files[0].text()));}catch(e){$('error').textContent='Import failed: '+e.message;}finally{$('file').value='';}});
$('download').addEventListener('click',()=>{const u=URL.createObjectURL(new Blob([JSON.stringify(trace,null,2)],{type:'application/json'})),a=document.createElement('a');a.href=u;a.download='trace-events.json';a.click();setTimeout(()=>URL.revokeObjectURL(u),1000);});
(async()=>{try{
 const params=new URLSearchParams(location.search);
 const rid=params.get('run');
 const runId=location.pathname?.match(/^\/runs\/([A-Za-z0-9_-]{1,64})\/(?:trace\.html|view\/)$/)?.[1] || rid;
 if(runId && /^[A-Za-z0-9_-]{1,64}$/.test(runId) && location.protocol!=='file:'){
  $('run-back').href='/quick-start.html#run/'+runId;
  $('run-back').hidden=false;
 }
 let url=document.documentElement.dataset.traceUrl;
 if(params.get('demo')==='library')url='./examples/library.json';
 if(params.get('demo')==='1')url='./examples/demo.json';
 if(rid){
  if(!/^web_[a-f0-9]{16}$/.test(rid))throw new Error('Invalid run ID');
  url='/runs/'+rid+'/view/trace.json';
 }
 if(!url)return;
 const response=await fetch(url);
 if(!response.ok)throw new Error('Could not load Run trace');
 await load(await response.json());
}catch(e){$('error').textContent=e.message;}})();
