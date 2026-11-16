'use strict';
const $=id=>document.getElementById(id),M=TraceModel;
let linkData={links:[],messages:[]},edgeSelection=null,edgeMode='incoming',expanded=new Set(),channelNames={},agentNames={};
let trace,projection,selected=null,origin=0,last=1,currentItems=[],loadVersion=0,selectedFile='';
const detailCards=new Map();
const agentName=id=>agentNames[id]||id||'用户 / 外部';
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
const recordKey=i=>JSON.stringify([i.track,i.message?.key||i.link?.link_id||[i.e.run_id,i.e.event_id],i.label]);
function recordDisclosure(i,label=i.label){
 const panel=disclosure(label,target=>renderDetail(i,target));panel.dataset.recordKey=recordKey(i);return panel;
}
function openCard(key,create){
 let panel=detailCards.get(key);
 if(!panel){panel=create();detailCards.set(key,panel);$('detail-body').querySelector('.empty')?.remove();$('detail-body').append(panel);}
 // A new timeline selection folds other top-level cards, retaining every child state.
 for(const other of detailCards.values())if(other!==panel)other.open=false;
 panel.setOpen(true);
}
function toggleInvocation(call,anchor=document.querySelector('.board')){
 preserveViewport(()=>{const id=invocationKey(call),opening=!expanded.has(id);if(opening)expanded.add(id);else expanded.delete(id);if(opening)show(call);render();},anchor);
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
function option(id,values,title){const e=$(id);e.replaceChildren(new Option(title,''));for(const v of [...new Set(values)].sort())e.add(new Option((id==='agent'?(v==='environment'?'人 / 系统事件':agentNames[v]):id==='channel'?channelNames[v]:null)||v,v));}
async function load(p){
 const version=++loadVersion,normalized=normalize(p),graph=await MessageLinks.extractMessageLinks(normalized.events,normalized.recovery_receipts||[]);
 if(version!==loadVersion)return;
 trace=normalized;linkData=graph;expanded.clear();detailCards.clear();edgeSelection=null;selected=null;selectedFile='';agentNames={};channelNames={};
 for(const e of trace.events){
  if(e.agent_id&&e.data?.agent_name)agentNames[e.agent_id]=e.data.agent_name;
  if(e.channel_id&&e.data?.channel_name)channelNames[e.channel_id]=e.data.channel_name;
  if(e.type==='channel.observed'&&e.data?.after?.name)channelNames[e.channel_id]=e.data.after.name;
 }
 projection=M.decorate(M.project(trace.events),graph);
 const es=projection.events;if(!es.length)throw Error('事件没有有效时间戳');
 origin=M.time(es.find(e=>e.type==='run.started')||es[0]);last=Math.max(...es.map(M.time),...projection.items.map(i=>i.stop??i.start));if(last<=origin)last=origin+1000;
 option('agent',projection.items.map(i=>i.agentId||i.e.agent_id||'environment'),'全部 Agent');
 option('channel',es.map(e=>e.channel_id||'unknown'),'全部 Channel');option('run',es.map(e=>e.run_id||'unknown'),'全部控制器会话');
 option('task',es.map(e=>e.task_id||e.platform_task_id||'unknown'),'全部任务');option('experiment',es.map(e=>e.experiment_id||'unknown'),'全部实验');
 const s=projection.stats;
 $('summary').textContent=(trace.synthetic?'虚构演示 · ':'')+new Set(es.map(e=>e.agent_id).filter(Boolean)).size+' 个 Agent · '+s.invocations+' 次执行 · '+s.actions+' 次工具操作 · '+s.steps+' 个模型步骤';
 $('merge-note').textContent='执行、消息发布和任务状态分别展示。点击执行查看内容，点击消息查看实际接收者。';
 const uncertain=TraceIntegrity.audit(trace.events).filter(r=>r.status!=='closed');
 $('integrity-note').textContent=uncertain.length?uncertain.length+' 个控制器会话缺少完整结束记录；这不等于业务任务未完成。':'';
 $('extraction').textContent=s.raw+' 条原始事件 · 已归并 '+s.deduplicatedReceipts+' 条重复消息记录 · 连线只表示已记录的上下文输入。';
 $('warnings').replaceChildren();for(const w of [...(trace.warnings||[]),...graph.limitations,...(graph.stats.ambiguous_matches?['存在消息版本或来源冲突，未绘制其传递关系。']:[]),...(graph.stats.body_mismatches?['部分消息正文与上下文摘要不匹配，未连接。']:[])])$('warnings').append(node('li',w));
 $('detail-body').replaceChildren(node('p','选择记录后在这里展开；切换记录会收起上一条详情，内部子项可独立展开。','empty'));$('error').textContent='';
 render();renderFiles();
}
function matches(i){const e=i.e;return(!$('task').value||(e.task_id||e.platform_task_id||'unknown')===$('task').value)&&(!$('experiment').value||(e.experiment_id||'unknown')===$('experiment').value)&&(!$('agent').value||(i.agentId||e.agent_id||'environment')===$('agent').value)&&(!$('channel').value||(e.channel_id||'unknown')===$('channel').value)&&(!$('run').value||(e.run_id||'unknown')===$('run').value);}
function rowKey(i){return i.rowGroup||i.agentId||i.e.agent_id||(i.track==='message'?'human':'system');}
function render(){
 if(!projection)return;
 currentItems=projection.items.filter(i=>matches(i)&&(!$('category').value||i.cat===$('category').value)&&($('system-toggle').checked||rowKey(i)!=='system'));
 const timeline=$('timeline');timeline.style.width=Math.max($('board-scroll').clientWidth,480)*Number($('zoom').value)+'px';
 MazeTimeline.render({container:timeline,items:currentItems,expanded,origin,end:last,names:agentNames,channelNames,showSystem:$('system-toggle').checked,
  onSelect:show,onMessage:showPublished,onGroup:showGroup,onExpand:toggleInvocation});
 MazeTimeline.seek(last,false);drawDependencies();
 for(const b of document.querySelectorAll('[data-invocation-toggle]')){const open=expanded.has(b.dataset.invocationToggle);b.textContent=open?'收起时间轴内步骤':'展开时间轴内步骤';b.setAttribute('aria-expanded',String(open));}
}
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
function actionList(target,items,title){
 if(!items?.length)return;const section=node('section',null,'record-section');section.append(node('h3',title));
 const list=node('div',null,'operation-list');for(const i of items){const panel=recordDisclosure(i,stamp(i.start)+' · '+agentName(i.agentId||i.e.agent_id)+' · '+i.label);panel.querySelector('summary').append(node('span',(i.statuses||[]).map(s=>s.label).join(' / '),'operation-status'));list.append(panel);}
 section.append(list);target.append(section);
}
function messageDetail(target,m){

 fields(target,[['发送者',agentName(m.sender_agent_id)],['频道',channelNames[m.channel_id]||m.channel_id],['消息 ID',m.id],['消息序号',m.seq],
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
 fields(target,[['Agent',agentName(i.agentId||i.e.agent_id)],['类型',(M.categories[i.cat]||M.categories.other).label],['频道',channelNames[i.e.channel_id]||i.e.channel_id],['实验',i.e.experiment_id],['发生时间',i.e.occurred_at||i.e.observed_at],['相对时间',stamp(i.start)],
  ['耗时',i.stop!==null&&i.stop!==undefined?((i.stop-i.start)/1000).toFixed(3)+' 秒':null],['操作说明',i.description]]);
 if(i.track==='execution'){
  const toggle=button(expanded.has(invocationKey(i))?'收起时间轴内步骤':'展开时间轴内步骤',()=>toggleInvocation(i,toggle));toggle.dataset.invocationToggle=invocationKey(i);toggle.setAttribute('aria-expanded',String(expanded.has(invocationKey(i))));target.append(toggle);
  const context=i.events.find(e=>e.type==='context.prepared');
  fields(target,[['工具操作',i.tools?.length||0],['模型步骤',i.nativeSteps?.length||0],['会话恢复',context?.data.resumed?'是':'否'],['历史执行结果',i.outcome],['关联频道消息',i.messages?.length||0]]);
  const incoming=linkData.links.filter(l=>l.target_run_id===i.e.run_id&&l.target_invocation_id===i.e.invocation_id);
  const section=node('section',null,'record-section');section.append(node('h3','进入本次执行的消息'));
  if(!incoming.length)section.append(node('p','没有可连接的新消息；任务根消息和保留会话上下文请展开完整输入。','note'));
  for(const l of incoming)section.append(recordDisclosure(dependencyRecord(l),agentName(l.source_agent_id)+' → '+agentName(l.target_agent_id)+' · 消息 #'+(l.evidence.included_record.seq??l.message_id.slice(0,8))));
  target.append(section);
  for(const m of i.messages||[]){const message=projection.items.find(item=>item.message?.key===m.key);if(message)target.append(recordDisclosure(message,'消息 #'+(m.seq??m.id.slice(0,8))+' · '+m.status));}
  actionList(target,i.tools,'工具操作（按发生时间）');actionList(target,i.nativeSteps,'模型调用');
  block(target,'完整执行输入（含任务根消息）',context?.data.prompt,true);
 }else if(i.message){messageDetail(target,i.message);}
 else if(i.track==='dependency'){
  const l=i.link,m=linkData.messages.find(m=>m.key===l.message_key);
  fields(target,[['发送者',agentName(l.source_agent_id)],['接收者',agentName(l.target_agent_id)],['关系','消息进入上下文'],['注入范围',l.partial?'部分消息':'完整消息'],['接收时间',l.context_prepared_at]]);
  target.append(node('p',l.semantics,'note'));block(target,'消息正文',m?.body);
  block(target,'上下文包含记录',l.evidence.included_record,true);
  const call=projection.items.find(c=>c.track==='execution'&&c.e.run_id===l.target_run_id&&c.e.invocation_id===l.target_invocation_id);
  if(call)target.append(recordDisclosure(call,'接收执行 · '+agentName(call.agentId||call.e.agent_id)+' · '+stamp(call.start)));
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
 }else{fields(target,Object.entries(i.e.data||{}).filter(([,v])=>v===null||typeof v!=='object'));for(const[k,v]of Object.entries(i.e.data||{}))if(v&&typeof v==='object')block(target,k,v,true);}
 for(const note of i.notes||[])target.append(node('p',note,'note'));
 block(target,'原始 JSON · 保留原事件与 ID',i.events,true);
}
function show(i){
 preserveViewport(()=>{
 selected=i;
 if(i.message)edgeSelection={message:i.message.key};
 else if(i.e.invocation_id)edgeSelection={run:i.e.run_id,invocation:i.e.invocation_id,agent:i.agentId||i.e.agent_id};
 else edgeSelection=null;
 openCard(recordKey(i),()=>recordDisclosure(i,agentName(i.agentId||i.e.agent_id)+' · '+stamp(i.start)+' · '+i.label));drawDependencies();
 },document.querySelector('.board'));
}
function showGroup(items){preserveViewport(()=>openCard('group:'+JSON.stringify(items.map(recordKey)),()=>disclosure(items.length+' 条相邻记录 · '+stamp(items[0].start),target=>actionList(target,items,'分别展开查看'))),document.querySelector('.board'));}
function showMessage(m){const i=projection.items.find(i=>i.message?.key===m.key);if(i)show(i);}
function showPublished(call){if(call.messages?.length)showMessage(call.messages[0]);else show(call);}
function dependencyRecord(link){
 const m=linkData.messages.find(m=>m.key===link.message_key),context=trace.events.find(e=>e.event_id===link.context_event_id&&e.run_id===link.target_run_id);
 return {e:context,track:'dependency',cat:'message_send',label:agentName(link.source_agent_id)+' → '+agentName(link.target_agent_id)+' · 消息进入上下文',
  link,start:Date.parse(link.context_prepared_at),stop:null,events:[...(m?.events||[]),context],notes:[],statuses:[]};
}
function showDependency(link){show(dependencyRecord(link));}
function selectedLinks(){
 if($('all-links').checked)return linkData.links;
 if(!edgeSelection)return[];
 if(edgeSelection.message)return linkData.links.filter(l=>l.message_key===edgeSelection.message);
 return linkData.links.filter(l=>edgeMode==='incoming'?l.target_run_id===edgeSelection.run&&l.target_invocation_id===edgeSelection.invocation:l.source_run_id===edgeSelection.run&&l.source_invocation_id===edgeSelection.invocation);
}
function drawDependencies(){
 if(!projection)return;const links=selectedLinks(),all=$('all-links').checked;
 $('dependency-list').replaceChildren();$('dependency-controls').hidden=!edgeSelection&&!all;
 $('incoming').hidden=all;$('outgoing').hidden=all;
 $('clear-links').textContent=all?'隐藏连线':'清除选择';
 $('incoming').setAttribute('aria-pressed',String(edgeMode==='incoming'));$('outgoing').setAttribute('aria-pressed',String(edgeMode==='outgoing'));
 $('dependency-selection').textContent=all?'全部已记录的消息关联':edgeSelection?.message?'所选消息':edgeSelection?agentName(edgeSelection.agent)+' · 所选执行':'';
 for(const l of links)$('dependency-list').append(button(agentName(l.source_agent_id)+' → '+agentName(l.target_agent_id)+' · #'+(l.evidence.included_record.seq??l.message_id.slice(0,8)),()=>showDependency(l),'link-choice'));
 const drawn=MazeTimeline.drawLinks(links,showDependency);
 $('dependency-count').textContent=links.length?links.length+' 条上下文关联'+(drawn.hidden?'；'+drawn.hidden+' 条因筛选隐藏端点':''):'没有已记录的上下文关联';
}
function renderFiles(){
 const select=$('file-object');select.replaceChildren(new Option('选择文件，查看共同操作',''));
 for(const f of projection.files)select.add(new Option(f.path.split('/').pop()+' · '+f.agents.length+' 个 Agent / '+f.operations.length+' 次操作',f.key));
 if(projection.files.some(f=>f.key===selectedFile))select.value=selectedFile;
 $('file-count').textContent=projection.files.length+' 个已记录路径；只列明确的文件工具操作，命令内部读写可能未采集。';
 renderFileOperations();
}
function renderFileOperations(){
 const target=$('file-operations');target.replaceChildren();
 const file=projection.files.find(f=>f.key===selectedFile);if(!file)return;
 fileOperations(file,target);
}
function fileOperations(file,target){target.append(node('p',file.path,'file-path'),node('p','同路径操作列表，不表示已验证的版本传递；范围为该实验中的全部已记录操作。','note'));actionList(target,file.operations,'文件操作');}
function setZoom(value,pointerX){const scroll=$('board-scroll'),timeline=$('timeline'),oldWidth=timeline.getBoundingClientRect().width,oldScroll=scroll.scrollLeft;const pointer=pointerX??scroll.clientWidth/2;$('zoom').value=CanvasNavigation.clampZoom(value);$('zoom-label').textContent=Math.round(Number($('zoom').value)*100)+'%';render();const newWidth=timeline.getBoundingClientRect().width;scroll.scrollLeft=CanvasNavigation.anchoredScroll({oldWidth,newWidth,scrollLeft:oldScroll,pointerX:pointer});requestAnimationFrame(drawDependencies)}
$('zoom').addEventListener('input',()=>setZoom(Number($('zoom').value)));
$('zoom-in').addEventListener('click',()=>setZoom(Number($('zoom').value)*1.4));
$('zoom-out').addEventListener('click',()=>setZoom(Number($('zoom').value)/1.4));
function fitCanvas(){setZoom(1);$('board-scroll').scrollLeft=0}
$('fit-canvas').addEventListener('click',fitCanvas);
$('focus-call').addEventListener('click',()=>{const call=selected?.track==='execution'?selected:projection.items.find(i=>i.track==='execution'&&i.e.invocation_id===selected?.e.invocation_id&&i.e.run_id===selected?.e.run_id);if(!call)return;const viewport=$('board-scroll'),duration=Math.max(1000,(call.stop??last)-call.start);const zoom=CanvasNavigation.clampZoom((last-origin)/duration*.65);setZoom(zoom);const width=$('timeline').getBoundingClientRect().width;viewport.scrollLeft=Math.max(0,156+(call.start-origin)/(last-origin)*(width-176)-viewport.clientWidth*.15)});
$('board-scroll').addEventListener('wheel',event=>{if(!event.ctrlKey&&!event.metaKey)return;event.preventDefault();const r=$('board-scroll').getBoundingClientRect();setZoom(Number($('zoom').value)*Math.exp(-event.deltaY*.003),event.clientX-r.left)},{passive:false});
let pan=null;
$('board-scroll').addEventListener('pointerdown',e=>{if(e.button!==0||e.target.closest('[role=button],button,input,select'))return;pan={x:e.clientX,left:$('board-scroll').scrollLeft};$('board-scroll').setPointerCapture(e.pointerId);$('board-scroll').classList.add('panning')});
$('board-scroll').addEventListener('pointermove',e=>{if(pan)$('board-scroll').scrollLeft=pan.left-(e.clientX-pan.x)});
for(const event of ['pointerup','pointercancel','lostpointercapture'])$('board-scroll').addEventListener(event,()=>{pan=null;$('board-scroll').classList.remove('panning')});
$('board-scroll').addEventListener('dblclick',e=>{if(!e.target.closest('[role=button],button'))fitCanvas()});
$('fullscreen-canvas').addEventListener('click',async()=>{try{if(document.fullscreenElement)await document.exitFullscreen();else await document.querySelector('.board').requestFullscreen()}catch(e){$('error').textContent='全屏未开启，可继续使用缩放与拖动画布。'}});
document.addEventListener('fullscreenchange',()=>{$('fullscreen-canvas').textContent=document.fullscreenElement?'退出全屏':'全屏画布';requestAnimationFrame(render)});


$('incoming').addEventListener('click',()=>{edgeMode='incoming';drawDependencies()});
$('outgoing').addEventListener('click',()=>{edgeMode='outgoing';drawDependencies()});
$('all-links').addEventListener('change',()=>preserveViewport(drawDependencies,document.querySelector('.board')));
$('clear-links').addEventListener('click',()=>preserveViewport(()=>{edgeSelection=null;$('all-links').checked=false;drawDependencies();},document.querySelector('.board')));
for(const [key,cat]of Object.entries(M.categories)){const span=node('span'),dot=node('i');dot.style.background=cat.color;span.append(dot,document.createTextNode(cat.label));$('legend').append(span);$('category').add(new Option(cat.label,key));}
$('legend').append(node('span','箭头 = 消息进入上下文；不代表采用或责任'));
$('system-toggle').addEventListener('change',render);
for(const id of ['agent','channel','run','task','experiment','category'])$(id).addEventListener('change',render);
window.addEventListener('resize',()=>{if(projection)render();});
$('file-object').addEventListener('change',()=>{selectedFile=$('file-object').value;renderFileOperations();});
$('upload').addEventListener('click',()=>$('file').click());
$('file').addEventListener('change',async()=>{try{await load(TraceIntegrity.parse(await $('file').files[0].text()));}catch(e){$('error').textContent='导入失败：'+e.message;}finally{$('file').value='';}});
$('download').addEventListener('click',()=>{const u=URL.createObjectURL(new Blob([JSON.stringify(trace,null,2)],{type:'application/json'})),a=document.createElement('a');a.href=u;a.download='trace-events.json';a.click();setTimeout(()=>URL.revokeObjectURL(u),1000);});
fetch('/trace.json').then(r=>{if(!r.ok)throw Error('无法读取本地记录');return r.json();}).then(load).catch(e=>$('error').textContent=e.message);
