'use strict';
const $=id=>document.getElementById(id),M=TraceModel;
let linkData={links:[],messages:[]},edgeSelection=null,edgeMode='both',expanded=new Set(),channelNames={},agentNames={};
let trace,projection,selected=null,origin=0,last=1,currentItems=[],loadVersion=0,selectedFile='',viewMode=['#metro','#timing'].includes(location.hash) || (!location.hash && location.pathname?.startsWith('/runs/')) ? 'metro' : 'timeline';
let highlightMetro=null;
const detailCards=new Map();let timelineScene=null,selectionAnchors=[];
const agentName=id=>agentNames[id]||id||'User / external';
const senderName=m=>m?.sender_type==='system'?'系统':agentName(m?.sender_agent_id);
const recordAgent=i=>i.track==='file-association'?'文件':i.track==='dependency'?'消息关联':i.message?senderName(i.message):agentName(i.agentId||i.e.agent_id);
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
  if(open&&!ready){populate(body);body.append(button('收起此块',()=>{panel.setOpen(false);summary.focus({preventScroll:true});},'btn close-record'));ready=true;}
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
  p={events,warnings:['旧日志没有控制器上下文与频道记录，关联保持未知。']};
 }
 if(!p.events?.length)throw Error('没有找到事件');
 const seen=new Set();for(const e of p.events){if(!e.event_id||!e.type)throw Error('事件缺少 event_id / type');const k=JSON.stringify([e.run_id,e.event_id]);if(seen.has(k))throw Error('重复 event_id');seen.add(k);for(const k of ['occurred_at','observed_at'])if(e[k]!=null&&(!/(Z|[+-]\d{2}:\d{2})$/.test(e[k])||!Number.isFinite(Date.parse(e[k]))))throw Error('时间必须为带时区的 ISO 格式');}
 return p;
}
function option(id,values,title){const e=$(id);e.replaceChildren(new Option(title,''));for(const v of [...new Set(values)].sort())e.add(new Option((id==='agent'?(v==='environment'?'Human / system':agentNames[v]):id==='channel'?channelNames[v]:null)||v,v));}
function channelDisplay(id,name,kind,task){
 if(!id)return;
 const base=name||channelNames[id]||id;
 let label=base;
 if(kind==='task')label=base+' · 任务频道'+(task?' '+task:'');
 else if(kind==='collab')label=base+' · 协作频道';
 else if(name)label=name;
 channelNames[id]=label;
}
function channelKindText(e){
 const d=e.data||{},kind=e.channel_kind||d.channel_kind||(d.after&&d.after.kind);
 if(kind==='task')return '任务频道';
 if(kind==='collab')return '协作频道';
 return null;
}
function boundTask(e){
 const d=e.data||{};
 return e.platform_task_id||d.platform_task_id||(d.after&&d.after.task_id)||null;
}
function resourceForm(d){
 const kind=d.resource_kind,op=String(d.op||'');
 if(kind==='file'||op.startsWith('file.'))return '受控文件 (file.*)';
 if(kind==='document'||op.startsWith('doc.'))return '文档 (doc.*)';
 if(kind==='workspace'||op.startsWith('ws.'))return '工作区 (ws.*)';
 if(kind==='database'||op.startsWith('db.'))return '数据库 (db.*)';
 if(kind==='mount'||op.startsWith('mount.')||op.startsWith('mounts.'))return '挂载 (mounts)';
 if(kind==='handler')return '领域处理器 (L2)';
 return '服务型资源 (Service Resource)';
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
 const es=projection.events;if(!es.length)throw Error('事件没有有效时间戳');
 origin=M.time(es.find(e=>e.type==='run.started')||es[0]);last=projection.items.reduce((t,i)=>Math.max(t,i.stop??i.start),M.time(es[es.length-1]));if(last<=origin)last=origin+1000;
 option('agent',projection.items.map(i=>i.agentId||i.e.agent_id||'environment'),'All agents');
 option('channel',es.map(e=>e.channel_id||'unknown'),'All channels');option('run',es.map(e=>e.run_id||'unknown'),'All runs');
 option('task',es.map(e=>e.task_id||e.platform_task_id||'unknown'),'All tasks');option('experiment',es.map(e=>e.experiment_id||'unknown'),'All experiments');
 const s=projection.stats;
 $('view-title').textContent='Trace';document.title='Trace · TruLab';
 $('summary').textContent=(trace.synthetic?'Demo trace · ':'')+new Set(es.map(e=>e.agent_id).filter(Boolean)).size+' agents · '+s.invocations+' executions · '+s.actions+' tool calls · '+s.steps+' model steps';
 $('merge-note').textContent='执行、消息发布和任务状态分别展示。点击执行查看内容，点击消息查看实际接收者。';
 const uncertain=TraceIntegrity.audit(trace.events).filter(r=>r.status!=='closed');
 $('integrity-note').textContent=uncertain.length?uncertain.length+' 个控制器会话缺少完整结束记录；这不等于业务任务未完成。':'';
 $('extraction').textContent=s.raw+' 条原始事件 · 已归并 '+s.deduplicatedReceipts+' 条重复消息记录 · 紫线：消息上下文；蓝线：同文件操作。';
 $('warnings').replaceChildren();for(const w of [...(trace.warnings||[]),...graph.limitations,...(graph.stats.ambiguous_matches?['存在消息版本或来源冲突，未绘制其传递关系。']:[]),...(graph.stats.body_mismatches?['部分消息正文与上下文摘要不匹配，未连接。']:[])])$('warnings').append(node('li',w));
 $('detail-body').replaceChildren(node('p','选择记录后在这里展开；切换记录会收起上一条详情，内部子项可独立展开。','empty'));$('error').textContent='';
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
 for(const b of document.querySelectorAll('[data-invocation-toggle]')){const open=expanded.has(b.dataset.invocationToggle);b.textContent=open?'收起时间轴内步骤':'展开时间轴内步骤';b.setAttribute('aria-expanded',String(open));}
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
 const index=calls.indexOf(i);return index<0?i.label:'执行 '+(index+1);
}
function actionList(target,items,title){
 if(!items?.length)return;const section=node('section',null,'record-section');section.append(node('h3',title));
 const list=node('div',null,'operation-list');for(const i of items){const panel=recordDisclosure(i,stamp(i.start)+' · '+recordAgent(i)+' · '+recordLabel(i));panel.querySelector('summary').append(node('span',(i.statuses||[]).map(s=>s.label).join(' / '),'operation-status'));list.append(panel);}
 section.append(list);target.append(section);
}
function messageDetail(target,m){

 fields(target,[['发送者',senderName(m)],['频道',channelNames[m.channel_id]||m.channel_id],['消息 ID',m.id],['消息序号',m.seq],
  ['发送确认时间',m.sent_at],['服务端时间',m.server_created_at],['首次展示记录时间',m.event.occurred_at||m.event.observed_at]]);
 block(target,'消息正文',m.body??'正文存在多个版本，请检查原始记录。');
 const receivers=node('section',null,'record-section');receivers.append(node('h3','已记录的上下文接收'));
 if(!m.consumers.length)receivers.append(node('p','没有后续上下文接收记录；不代表群成员一定没有看到。','note'));
 for(const l of m.consumers)receivers.append(recordDisclosure(dependencyRecord(l),agentName(l.target_agent_id)+' · '+stamp(Date.parse(l.context_prepared_at))+(l.partial?' · 部分消息':'')));
 target.append(receivers);
 if(m.recovery){block(target,'恢复送达依据',m.recovery,true);target.append(node('p','保留原执行的发布失败记录；此处单独展示后续恢复送达。','note'));}
}
function renderDetail(i,target){
 badges(target,i.statuses);
 if(!['file-association','dependency'].includes(i.track))fields(target,[['Agent',recordAgent(i)],['类型',(M.categories[i.cat]||M.categories.other).label],['频道',channelNames[i.e.channel_id]||i.e.channel_id],['频道形态',channelKindText(i.e)],['绑定任务',boundTask(i.e)],['实验',i.e.experiment_id],['发生时间',i.e.occurred_at||i.e.observed_at],['相对时间',stamp(i.start)],
  ['耗时',i.stop!==null&&i.stop!==undefined?((i.stop-i.start)/1000).toFixed(3)+' 秒':null],['操作说明',i.description]]);
 if(i.track==='execution'){
  const toggle=button(expanded.has(invocationKey(i))?'收起时间轴内步骤':'展开时间轴内步骤',()=>toggleInvocation(i,toggle));toggle.dataset.invocationToggle=invocationKey(i);toggle.setAttribute('aria-expanded',String(expanded.has(invocationKey(i))));target.append(toggle);
  const context=i.events.find(e=>e.type==='context.prepared');
  fields(target,[['工具操作',i.tools?.length||0],['模型步骤',i.nativeSteps?.length||0],['会话恢复',context?.data.resumed?'是':'否'],['历史执行结果',i.outcome],['关联频道消息',i.messages?.length||0]]);
  const incoming=linkData.links.filter(l=>l.target_run_id===i.e.run_id&&l.target_invocation_id===i.e.invocation_id);
  const section=node('section',null,'record-section');section.append(node('h3','进入本次执行的消息'));
  if(!incoming.length)section.append(node('p','没有可连接的新消息；任务根消息和保留会话上下文请展开完整输入。','note'));
  for(const l of incoming)section.append(recordDisclosure(dependencyRecord(l),sourceName(l)+' → '+agentName(l.target_agent_id)+' · 消息 #'+(l.evidence.included_record.seq??l.message_id.slice(0,8))));
  target.append(section);
  for(const m of i.messages||[]){const message=projection.items.find(item=>item.message?.key===m.key);if(message)target.append(recordDisclosure(message,'消息 #'+(m.seq??m.id.slice(0,8))+' · '+m.status));}
  actionList(target,i.tools,'工具操作（按发生时间）');actionList(target,i.nativeSteps,'模型调用');
  block(target,'完整执行输入（含任务根消息）',context?.data.prompt,true);
 }else if(i.message){messageDetail(target,i.message);}
 else if(i.track==='dependency'){
  const l=i.link,m=linkData.messages.find(m=>m.key===l.message_key);
   const times=dependencyTimes(l,i.edgeLeg);
   fields(target,[['关系',i.edgeLeg==='publication'?'执行产生并发布消息':'消息进入上下文'],[times.leftLabel,formatEndpoint(times.left)],[times.rightLabel,formatEndpoint(times.right)],['两端时间差',formatDelta(times.delta)],['消息发送确认',m?.sent_at||'未单独记录'],['进入上下文时间',l.context_prepared_at],['注入范围',l.partial?'部分消息':'完整消息']]);
   target.append(node('p','两端时间取图中块的记录时间；差值包含执行、等待或调度过程，不等同于网络传输耗时。','note'));
  target.append(node('p',l.semantics,'note'));block(target,'消息正文',m?.body);
  block(target,'上下文包含记录',l.evidence.included_record,true);
  const call=projection.items.find(c=>c.track==='execution'&&c.e.run_id===l.target_run_id&&c.e.invocation_id===l.target_invocation_id);
  if(call)target.append(recordDisclosure(call,'接收执行 · '+agentName(call.agentId||call.e.agent_id)+' · '+stamp(call.start)));
 }else if(i.track==='file-association'){
   fields(target,[['关联文件',i.file.path],['关系','同一路径的操作关联（未验证版本传递）']]);
   actionList(target,i.operations,'这条蓝线包含的读写操作');
   actionList(target,i.file.operations,'该文件的全部已记录操作');
  }else if(i.result){
  const a=i.input;
  if(i.filePath){fields(target,[['文件路径',i.filePath],['版本关系','本批次未采集，不推断版本传递']]);const file=projection.files.find(f=>f.key===i.fileKey);if(file)target.append(disclosure('同文件操作',body=>fileOperations(file,body)));}
  if(a.command)block(target,'执行命令',a.command);
  const rest=Object.entries(a).filter(([k])=>!['command','content','description','path','file_path','filePath'].includes(k));
  if(rest.length)fields(target,rest.map(([k,v])=>[k,typeof v==='object'?fmt(v):v]));
  if(a.content!==undefined)block(target,'写入内容',a.content);
  if(a.old_string!==undefined||a.new_string!==undefined){block(target,'替换前',a.old_string);block(target,'替换后',a.new_string);}
  if(i.result.diffs.length)block(target,'工具记录的修改差异',i.result.diffs);
  fields(target,[['退出码',i.result.exitCode],['工具操作',i.result.operation]]);
  const text=i.result.stdout;
  const body=i.cat==='file_read'?text.match(/<content>\n([\s\S]*?)\n<\/content>/)?.[1]||text:text;
  block(target,i.cat==='file_read'?'读取结果':'工具输出',body);
  block(target,'错误输出',i.result.stderr);
 }else if(i.track==='model'){
  const response=i.response?.data?.message;
  fields(target,[['模型',response?.source?.model],['结束原因',i.stopReason],['输入 token',i.usage?.inputTokens],['输出 token',i.usage?.outputTokens],['缓存读取 token',i.usage?.cacheReadTokens]]);
  const text=M.messageText(response);block(target,'模型输出',text||'没有文本回复；查看工具请求或原始记录。');
  actionList(target,i.tools,'本次模型请求的工具');
  const extra=response?.content?.filter(c=>!['text','tool-call'].includes(c.type));
  if(extra?.length)block(target,'其他模型内容（原记录）',extra,true);
  for(const [n,m]of(i.context||[]).entries())block(target,'已记录的模型输入 '+(n+1),M.messageText(m.data.message),true);
 }else if(i.e.type==='task.state_changed'){
  const d=i.e.data;fields(target,[['任务',d.task_id||i.e.platform_task_id],['操作',d.action],['原状态',d.from_status],['新状态',d.to_status]]);
 }else if(i.e.type==='resource.service_called'||i.e.type==='world.tool_called'){
  const d=i.e.data||{};
  fields(target,[['资源形态',resourceForm(d)],['操作',d.op],['结果',d.ok===false?'失败':'成功'],['是否变更状态',d.mutated?'是':'否'],['错误码',d.error_code],['目标对象',Array.isArray(d.target_keys)&&d.target_keys.length?d.target_keys.join(', '):null]]);
  if(d.ok && Array.isArray(d.revisions))for(const r of d.revisions){
   if(!r?.resource_key)continue;
   if(Number.isSafeInteger(r.read_rev))fields(target,[['读取版本',r.resource_key+' · rev '+r.read_rev]]);
   else if(Number.isSafeInteger(r.before_rev)&&Number.isSafeInteger(r.after_rev))
    fields(target,[['提交版本',r.resource_key+' · rev '+r.before_rev+' → '+r.after_rev]]);
  }
  if(d.error_code==='CONFLICT'&&d.details?.expected_rev!=null&&d.details.current_rev!=null)
   fields(target,[['版本冲突','提交基于第 '+d.details.expected_rev+' 版，当前为第 '+d.details.current_rev+' 版']]);
  if(d.error)block(target,'错误信息',d.error);
  if(d.details)block(target,'结构化详情',d.details,true);
  if(Array.isArray(d.concurrency_signals)&&d.concurrency_signals.length)block(target,'并发信号',d.concurrency_signals,true);
 }else if(i.e.type==='workspace.fs_changed'){
  const d=i.e.data||{},signals=Array.isArray(d.concurrency_signals)?d.concurrency_signals:[];
  fields(target,[['工作区',d.workspace],['Actor',d.actor],['新建',(d.created||[]).length],['修改',(d.modified||[]).length],['删除',(d.deleted||[]).length]]);
  if((d.created||[]).length)block(target,'新建路径',d.created);
  if((d.modified||[]).length)block(target,'修改路径',d.modified);
  if((d.deleted||[]).length)block(target,'删除路径',d.deleted);
  if((d.changes||[]).length)block(target,'逐文件变化',d.changes,true);
  if(signals.length)block(target,'并发信号',signals,true);
 }else if(i.e.type==='scenario.event_fired'){
  const d=i.e.data||{},trigLabels={at:'定时 (at)',task:'任务状态 (task)',file:'文件条件 (file)',observer:'事件观测器 (observer)',world:'服务资源条件 (world)'};
  fields(target,[['事件 ID',d.event_id],['触发类型',trigLabels[d.trigger]||d.trigger],['触发次数',d.fire_no],['实验活跃时钟',d.fired_at_elapsed!==undefined?'T+'+d.fired_at_elapsed+'s':null]]);
  if(d.actions)block(target,'执行动作',d.actions);
 }else{fields(target,Object.entries(i.e.data||{}).filter(([,v])=>v===null||typeof v!=='object'));for(const[k,v]of Object.entries(i.e.data||{}))if(v&&typeof v==='object')block(target,k,v,true);}
 for(const note of i.notes||[])target.append(node('p',note,'note'));
 block(target,'原始 JSON · 保留原事件与 ID',i.events,true);
}
function updateDetailVisibility(){
 for(const id of ['selection-preview','record-detail','file-browser'])$(id).hidden=!selected;
}
function selectRecords(items){
 const previous=edgeSelection?.items||[];selected=items[0]||null;edgeSelection=items.length?{items}:null;edgeMode='both';updateDetailVisibility();
 if(viewMode==='timeline'&&[...previous,...items].some(i=>i.track==='state'))render();else drawDependencies();
 const i=selected;$('selection-preview').textContent=items.length>1?'已选 '+items.length+' 条记录：'+items.map(item=>recordAgent(item)+' · '+recordLabel(item)).join('；'):i?(recordAgent(i)+' · '+i.label+'：'+(i.message?(i.preview||M.preview(i.message.body)):i.description||(i.tools||[]).map(t=>t.label).join('；')||(i.statuses||[]).map(s=>s.label).join(' / '))):'点击节点查看摘要与关联；完整记录在下方详情中展开。';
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
 const panel=disclosure(title||items.length+' 条记录',target=>actionList(target,items,'对应记录 · '+items.length+' 条'));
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
 const messageLabel='消息 #'+(message?.seq??link.message_id)+' · '+(message?.sent_at?'发送确认':'首次观测');
 return{left,right,delta:Number.isFinite(left)&&Number.isFinite(right)?right-left:null,leftLabel:leg==='publication'?sourceName(link)+' · 发送执行开始':messageLabel,rightLabel:leg==='publication'?messageLabel:agentName(link.target_agent_id)+(target?' · 接收执行开始':' · 上下文准备')};
}
function formatEndpoint(time){return Number.isFinite(time)?stamp(time)+' · '+new Date(time).toISOString():'未记录';}
function formatDelta(delta){return delta===null?'无法计算（时间未记录）':(delta/1000).toFixed(3)+' 秒'+(delta<0?'（接收记录早于消息观测，按原记录展示）':'');}
function dependencyRecord(link,leg='context'){
 const m=linkData.messages.find(m=>m.key===link.message_key),context=trace.events.find(e=>e.event_id===link.context_event_id&&e.run_id===link.target_run_id),times=dependencyTimes(link,leg);
 const endpoint=projection.items.find(i=>i.track==='execution'&&i.e.run_id===(leg==='publication'?link.source_run_id:link.target_run_id)&&i.e.invocation_id===(leg==='publication'?link.source_invocation_id:link.target_invocation_id));
 const e=context||m?.event;
 return{e,track:'dependency',cat:'message_send',label:leg==='publication'?sourceName(link)+' · 执行产生消息':sourceName(link)+' → '+agentName(link.target_agent_id)+' · 消息进入上下文',
  description:times.leftLabel+' '+(Number.isFinite(times.left)?stamp(times.left):'未记录')+' → '+times.rightLabel+' '+(Number.isFinite(times.right)?stamp(times.right):'未记录')+'；相差 '+formatDelta(times.delta),
  link,edgeLeg:leg,start:Number.isFinite(times.right)?times.right:Date.parse(link.context_prepared_at),stop:null,events:[endpoint?.e,...(m?.events||[]),context].filter(Boolean),notes:[],statuses:[]};
}
function showDependency(link,leg='context',toggle=false){show(dependencyRecord(link,leg),toggle);}
function showFileAssociation(file,operations,toggle=false){
 const first=operations[0];if(!first)return;
 const i={e:first.e,track:'file-association',cat:'file_read',file,operations,associationKey:JSON.stringify([file.key,operations.map(recordKey)]),label:'关联文件 · '+file.path.split('/').pop(),start:first.start,stop:null,
  description:operations.map(op=>recordAgent(op)+' '+M.fileOperationLabel(op)+' '+stamp(op.start)).join('；')+'；同路径关联，未验证版本传递',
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
 $('clear-links').textContent=all?'隐藏消息连线':'清除选择';
 $('dependency-selection').textContent=all?'全部已记录的消息关联':items.length>1?'所选 '+items.length+' 条记录':items[0]?agentName(items[0].agentId||items[0].e.agent_id)+' · '+items[0].label:'';
 for(const l of links)$('dependency-list').append(button(sourceName(l)+' → '+agentName(l.target_agent_id)+' · #'+(l.evidence.included_record.seq??l.message_id.slice(0,8)),()=>showDependency(l),'link-choice'));
 const activeLinkIds=all?new Set(linksForSelection(items).map(l=>l.link_id)):null;
 const drawn=viewMode==='metro'?(highlightMetro?.(items,links,activeLinkIds)||{hidden:links.length}):MazeTimeline.drawLinks(links,(link,leg)=>showDependency(link,leg,true),activeLinkIds);
 selectionAnchors=viewMode==='metro'?[]:MazeTimeline.markSelection(items);
 const key=JSON.stringify(items.map(recordKey));for(const b of document.querySelectorAll('.outcome'))b.setAttribute('aria-pressed',String(b.dataset.selectionKey===key));
 $('dependency-count').textContent=links.length?links.length+' 条上下文关联'+(drawn.hidden?'；'+drawn.hidden+' 条因筛选隐藏端点':''):'没有已记录的上下文关联';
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
  for(const i of states.values())add(i.label+' · '+(i.e.task_id||i.e.platform_task_id||'任务'),[i],i.e.data.to_status==='done'?'ok':'');
  if(failures.length)add(failures.length+' 次工具失败 · 查看命令与退出码',failures,'error');
 }
 const clipped=currentItems.filter(i=>i.track==='execution'&&i.statuses?.some(s=>s.label==='模型输出截断'));
 if(clipped.length)add(clipped.length+' 次执行出现模型截断',clipped,'warning');
 const restored=currentItems.filter(i=>i.message?.recovery);
 if(restored.length)add(restored.length+' 条消息恢复送达',restored,'ok');
}

function renderFiles(){
 const select=$('file-object');select.replaceChildren(new Option('选择文件，查看共同操作',''));
 for(const f of projection.files)select.add(new Option(f.path.split('/').pop()+' · '+f.agents.length+' 个 Agent / '+f.operations.length+' 次操作',f.key));
 if(projection.files.some(f=>f.key===selectedFile))select.value=selectedFile;
 const graphSelect=$('graph-file');graphSelect.replaceChildren(new Option('不显示文件连线',''));for(const f of projection.files)graphSelect.add(new Option(f.path.split('/').pop(),f.key));graphSelect.value=projection.files.some(f=>f.key===selectedFile&&f.agents.length>1)?selectedFile:'';graphSelect.disabled=$('all-file-links').checked;
 $('file-count').textContent=projection.files.length+' 个已记录路径；只列明确的文件工具操作，命令内部读写可能未采集。';
 renderFileOperations();
}
function renderFileOperations(){
 const target=$('file-operations');target.replaceChildren();
 const file=projection.files.find(f=>f.key===selectedFile);if(!file)return;
 fileOperations(file,target);
}
function fileOperations(file,target){target.append(node('p',file.path,'file-path'),node('p','同路径操作列表，不表示已验证的版本传递；范围为该实验中的全部已记录操作。','note'));actionList(target,file.operations,'文件操作');}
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
$('fullscreen-canvas').addEventListener('click',async()=>{try{if(document.fullscreenElement)await document.exitFullscreen();else await document.querySelector('.board').requestFullscreen()}catch(e){$('error').textContent='全屏未开启，可继续使用缩放与拖动画布。'}});
document.addEventListener('fullscreenchange',()=>{$('fullscreen-canvas').textContent=document.fullscreenElement?'退出全屏':'全屏画布';requestAnimationFrame(render)});


$('both-links').addEventListener('click',()=>{edgeMode='both';drawDependencies()});
$('incoming').addEventListener('click',()=>{edgeMode='incoming';drawDependencies()});
$('outgoing').addEventListener('click',()=>{edgeMode='outgoing';drawDependencies()});
$('all-links').addEventListener('change',()=>preserveViewport(drawDependencies,document.querySelector('.board')));
$('clear-links').addEventListener('click',()=>preserveViewport(()=>{$('all-links').checked=false;selectRecords([]);},document.querySelector('.board')));
for(const [key,cat]of Object.entries(M.categories)){const span=node('span'),dot=node('i');dot.style.background=cat.color;span.append(dot,document.createTextNode(cat.label));$('legend').append(span);$('category').add(new Option(cat.label,key));}
$('legend').append(node('span','紫色箭头 = 消息进入上下文；蓝色虚线 = 同文件操作，不证明版本传递'));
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
$('file').addEventListener('change',async()=>{try{await load(TraceIntegrity.parse(await $('file').files[0].text()));}catch(e){$('error').textContent='导入失败：'+e.message;}finally{$('file').value='';}});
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
  if(!/^web_[a-f0-9]{16}$/.test(rid))throw new Error('无效的运行编号');
  url='/runs/'+rid+'/view/trace.json';
 }
 if(!url)return;
 const response=await fetch(url);
 if(!response.ok)throw new Error('无法读取运行轨迹');
 await load(await response.json());
}catch(e){$('error').textContent=e.message;}})();
