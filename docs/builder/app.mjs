import {pageHelp} from './page-help.mjs';
import {runPanel, mountRun} from './run.mjs';
import {openLibraryDraft} from './openlibrary.mjs';
import {uid, emptyDraft, members, isAgentEvent, validate as baseValidate, serialize as baseSerialize, zip} from './model.mjs';
const $=s=>document.querySelector(s), esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let draft=emptyDraft(),files=new Map(),presetAssets=new Map(),catalog=true,step=0,checked=false,editing=null,pendingFile=null,toastTimer;
const labels=['场景','Agent Teams','数据','Channels 与 Tasks','Run'];
let sharedData=[],workspaceFiles=[];
const field=(key,label,value,options={})=>`<label class="field"><span>${label}${options.optional?'':'<b class="required">*</b>'}</span>${options.area?`<textarea name="${key}" ${options.root?'data-root="'+key+'"':''} ${options.required?'required':''}>${esc(value)}</textarea>`:`<input name="${key}" ${options.root?'data-root="'+key+'"':''} value="${esc(value)}" type="${options.type||'text'}" ${options.type==='number'?'min="0" step="any"':''} ${options.required?'required':''}>`}</label>`;
const action=(name,label,cls='')=>`<button type="button" data-action="${name}" class="${cls}">${label}</button>`;
const names=(kind,ids)=>ids.map(id=>draft[kind].find(x=>x.id===id)?.name||'已失效');
const chips=values=>`<div class="chips">${values.map(v=>`<span class="chip">${esc(v)}</span>`).join('')}</div>`;
function toast(message){if($('#editor').open){$('#editor-error').textContent=message;$('#editor-error').hidden=false;$('#editor-error').scrollIntoView({block:'nearest'});return;}$('#toast').textContent=message;$('#toast').hidden=false;clearTimeout(toastTimer);toastTimer=setTimeout(()=>$('#toast').hidden=true,5000);}
function title(name){return `<div class="section-head"><h2>${name}</h2></div>`;}
function editorButtons(kind,id){return `<div class="card-actions"><button data-edit="${kind}" data-id="${id}">编辑</button><button data-delete="${kind}" data-id="${id}" class="danger">删除</button></div>`;}
function block(kind,label,description,content){return `<div class="block" id="${kind}"><div class="block-head"><div><h3>${label} <span class="muted small">${draft[kind].length}</span></h3>${description?`<p class="hint">${description}</p>`:''}</div><button data-edit="${kind}">＋ 添加</button></div>${content||'<div class="empty">还没有配置，点击添加开始。</div>'}</div>`;}
function syncDefaultChannel(d){}
function render(){
 syncDefaultChannel(draft);
 $('#steps').hidden=catalog;$('.footer').hidden=catalog;
 if(catalog){$('#panel').innerHTML=`<div class="section-head"><h1>选择一个场景</h1></div><input id="scenario-search" type="search" placeholder="搜索场景" aria-label="搜索场景"><div class="scenario-catalog">${[{name:'Open Library',search:'open library 图书 书目',icon:'▤',tone:'library',description:'开放书目维护',ready:true},{name:'Retail',search:'retail 零售',icon:'▥',tone:'retail',description:'零售服务'},{name:'Warehouse',search:'warehouse 仓储 仓库',icon:'▦',tone:'warehouse',description:'仓储协作'},{name:'Administration',search:'administration adminitration 行政',icon:'▧',tone:'administration',description:'行政事务'}].map(s=>`<${s.ready?'button':'article'} class="catalog-card catalog-${s.tone}" data-search="${s.search}" ${s.ready?'data-action="open-library"':''}><span class="catalog-art" aria-hidden="true">${s.icon}</span><span class="catalog-card-top"><strong>${s.name}</strong>${s.ready?'<span aria-hidden="true">↗</span>':'<span class="catalog-soon">即将开放</span>'}</span><span class="catalog-description">${s.description}</span></${s.ready?'button':'article'}>`).join('')}</div><p id="no-match" class="muted" hidden>没有匹配的场景</p><div class="create-scenario"><div><span class="create-symbol" aria-hidden="true">＋</span><p>没有找到想要的场景？<strong>创建自己的场景。</strong></p></div><button class="primary" data-action="blank">创建场景 <span aria-hidden="true">↗</span></button></div>${draft.title?`<button class="text-button resume" data-action="resume">继续编辑 ${esc(draft.title)}</button>`:''}`;return;}
 $('#steps').innerHTML=labels.map((s,i)=>`<button data-step="${i}" ${i===step?'aria-current="step"':''}><span class="step-number">0${i+1}</span><span class="step-label">${s}</span><span class="step-art step-art-${i}" aria-hidden="true">${["▤","◉","▦","≡","↗"][i]}</span></button>`).join('');
 $('#panel').innerHTML=`<div class="page-tools"><button type="button" data-action="extensions">代码逃生舱</button><button type="button" class="help-trigger" data-action="help" aria-label="${labels[step]}字段帮助" aria-haspopup="dialog">?</button></div>`+(step===4?`<div class="page-back">${action('templates','返回任务模板')}</div>`:'')+[scene,team,dataPage,collaborationPage,review][step]();
 $('#navigation').innerHTML=(step? action('back',['','返回场景','返回团队','返回数据','返回协作配置'][step]):action('catalog','返回场景列表'))+(step<4?action('next',['配置团队','配置数据','配置协作与任务','检查并运行'][step],'primary'):action('check','重新检查'));
 $('#session-note').textContent='';if(step===4)mountRun(()=>{if(validate(draft,files).length){toast('请先完成场景配置');return null;}if(!draft.preset){toast('在线运行当前支持 Open Library 预设');return null;}const blockers=runtimeBlockers();if(blockers.length){toast(blockers.join('；'));return null;}return serialize(draft,files);},async()=>{if(!draft.databaseReplaced)return null;const bytes=new Uint8Array(await files.get('database').arrayBuffer());let raw='';for(let i=0;i<bytes.length;i+=8192)raw+=String.fromCharCode(...bytes.subarray(i,i+8192));return {base64:btoa(raw)};});if(step===4&&(!draft.preset||runtimeBlockers().length)){const start=$('[data-run-action="start"]');start.disabled=true;start.textContent='运行接入待完成';}
}
function renderOverview(){}
function scene(){
 const basics=field('title','场景标题',draft.title,{root:true})+field('briefing','全员背景',draft.briefing,{root:true,area:true});
 return title(draft.preset?'编辑场景':'创建场景')+basics;
}
function dataPage(){return title('共享数据')+`<div class="data-source"><div><strong>${esc(files.get('database')?.name||'未选择数据库')}</strong><span class="muted small">${draft.preset?'Open Library 数据源':'运行数据库'}</span></div><label class="upload-button">替换数据库<input id="database-file" type="file" accept=".sqlite,.sqlite3,.db,.sql"></label></div><div class="block"><div class="block-head"><h3>场景文件</h3><label class="upload-button">＋ 添加文件<input id="shared-data-input" type="file" multiple></label></div>${assetRows(sharedData,'data')}</div>${field('worldDescription','数据说明',draft.worldDescription,{root:true,area:true,optional:true})}${!draft.preset?field('tables','数据库表名（逗号分隔）',draft.tables,{root:true,optional:true}):''}<div class="block"><div class="block-head"><h3>结构说明</h3><label class="upload-button">导入 M-Schema / 文本<input id="schema-file" type="file" accept=".txt,.md,.json,.mschema"></label></div>${field('schemaText','Schema',draft.schemaText||'',{root:true,area:true,optional:true})}</div>`;}
function assetRows(items,kind){
 if(!items.length)return '<p class="empty">还没有添加文件</p>';
 return '<div class="asset-list">'+items.map(x=>{
   const access=kind==='data' ? `<fieldset class="asset-access" data-asset="${x.id}"><legend>谁可以使用</legend>
     <label><input type="checkbox" data-file-all ${!x.agentIds?.length?'checked':''}>所有成员</label>
     ${draft.agents.map(a=>`<label><input type="checkbox" data-file-agent="${a.id}" ${x.agentIds?.includes(a.id)?'checked':''}>${esc(a.name)}</label>`).join('')}
     <details><summary>高级设置 · 工作区</summary><label>文件使用方式 <select data-file-mode>
     <option value="readonly">只读参考</option><option value="isolated_copy" ${x.mode==='isolated_copy'?'selected':''}>每个成员独立修改副本</option></select></label></details></fieldset>`:'';
   return `<div class="asset-row"><div><strong>${esc(x.file.name)}</strong>${access}</div><button data-remove-asset="${x.id}" data-asset-kind="${kind}">移除</button></div>`;
 }).join('')+'</div>';
}
function collaborationPage(){return title('Channels 与 Tasks')+`<div class="block"><div class="block-head"><h3>协作文件</h3><label class="upload-button">＋ 上传文件<input id="workspace-files-input" type="file" multiple></label></div>${assetRows(workspaceFiles,'file')}</div>`+block('channels','Channels','',draft.channels.map(c=>`<div class="channel-card" id="${c.id}"><div class="block-head"><strong># ${esc(c.name)}</strong>${editorButtons('channels',c.id)}</div><div class="channel-meta"><div><span>访问团队</span>${chips(c.everyone?['所有成员']:[...names('groups',c.groups),...names('agents',c.agentIds||[])])}</div><div><span>关联文件</span>${chips((c.fileIds||[]).map(id=>workspaceFiles.find(f=>f.id===id)?.file.name||'文件已移除'))}${!(c.fileIds||[]).length?'<small class="muted">暂无文件</small>':''}</div></div></div>`).join(''))+tasks();}
function runtimeBlockers(){const reasons=[];if(draft.extension||files.has('handler'))reasons.push('代码扩展请导出场景包后在本地运行');if(sharedData.length||workspaceFiles.length||draft.events.some(e=>e.type==='file_write'))reasons.push('新增数据与协作文件当前支持配置和导出，尚未接入运行');if(draft.preset&&JSON.stringify(draft.channels.map(c=>c.name))!==JSON.stringify(draft.preset.config.channels.map(c=>c.name)))reasons.push('新增或移除 Channel 后需接入新版运行接口');return reasons;}
function validate(d,f){
 return baseValidate(d,f).filter(e=>!(sharedData.length&&!f.has('database')&&['database','tables'].includes(e.target)))
   .map(e=>({...e,step:e.step===2||d.channels.some(c=>c.id===e.target)?3:e.step===0&&['database','tables','worldDescription'].includes(e.target)?2:e.step}));
}

function serialize(d,f){return baseSerialize(d,f,sharedData);}
function projectConfig(){
 const scenario=structuredClone(draft);
 delete scenario.preset;
 delete scenario.libraryTasks;
 return {version:2,scenario,
   sharedData:sharedData.map(x=>({id:x.id,name:x.file.name,path:'../world/workspaces/'+x.id+'/'+x.file.name,mode:x.mode||'readonly',agentIds:x.agentIds||[]})),
   files:workspaceFiles.map(x=>({id:x.id,name:x.file.name,path:'files/'+x.id+'/'+x.file.name}))};
}
function team(){
 const agents=draft.agents.map(a=>`<div class="space-row"><div><strong>${esc(a.name)}</strong><p>${esc(a.role)}</p>${a.enabled===false?'<small>等待事件启用</small>':''}</div>${editorButtons('agents',a.id)}</div>`).join('');
 const groups=draft.groups.map(g=>`<div class="space-row"><strong>${esc(g.name)}</strong>${editorButtons('groups',g.id)}</div>`).join('');
 return title('团队')+block('agents','Agent','',agents)+'<details><summary>高级设置 · 分组</summary>'+block('groups','分组','',groups)+'</details>';
}
function assignmentLabel(t){
 if(draft.agents.length===1)return draft.agents[0].name+' 执行';
 if(t.assignment==='direct')return names('agents',[t.assigneeId])[0]+' 执行';
 return !t.agents.length||t.allAgents?'所有 Agent 可领取':names('agents',t.agents).join('、')+' 可领取';
}
const eventLabels = {file_write:'写入文件', task_create:'创建任务', world_call:'调用环境工具',
 agent_wake:'启用 Agent', agent_suspend:'暂停 Agent'};
function eventLabel(e) {
 const name = isAgentEvent(e.type) && draft.agents.find(a => a.id === e.agentId)?.name;
 return name ? eventLabels[e.type] + ' · ' + name : eventLabels[e.type];
}
function tasks(){const library=draft.libraryTasks||[];return '<div class="section-head task-section"><h2>Tasks</h2></div>'+`<div id="task-templates" class="block-head"><h3>任务模板</h3></div><div class="task-gallery">${library.map(t=>{const selected=draft.tasks.find(x=>x.id===t.id);return `<button class="task-tile ${selected?'selected':''}" data-edit="tasks" data-id="${t.id}"><span class="task-category">${esc(t.label)}</span><strong>${esc(selected?.title||t.title)}</strong><small>${esc(assignmentLabel(selected||t))}</small><span class="task-state">${selected?'✓ 已选择':'查看详情'}</span></button>`;}).join('')}</div>`+`<div class="template-return">${action('templates','返回任务模板')}</div>`+block('tasks',`本次任务`,'',draft.tasks.map(t=>`<div class="space-row" id="${t.id}"><div><strong>${esc(t.title)}</strong><p>${esc(assignmentLabel(t))}</p></div>${editorButtons('tasks',t.id)}</div>`).join(''))+`<div class="task-settings"><div class="block-head"><h3>任务设置</h3></div>${block('events','附加定时事件',draft.preset?'预设事件保留原有触发时间，定时任务可在任务模板中选择。':'',draft.events.map(e=>`<div class="space-row" id="${e.id}"><strong>T + ${esc(e.seconds)}s · ${esc(eventLabel(e))}</strong>${editorButtons('events',e.id)}</div>`).join(''))}</div>`;}
function review(){const errors=validate(draft,files);checked=true;return title('Run',draft.title)+`<div class="v2-run-context">${draft.groups.length} Groups · ${draft.agents.length} Agents · ${draft.channels.length} Channels · ${sharedData.length} 数据文件 · ${workspaceFiles.length} 协作文件</div>${runtimeBlockers().length?`<p class="notice">${esc(runtimeBlockers().join('；'))}。可下载场景包。</p>`:''}`+`<div class="run-summary">${draft.tasks.map(t=>`<div class="space-row"><div><strong>${esc(t.title)}</strong><p>${esc(assignmentLabel(t))}</p></div><span class="ready">待运行</span></div>`).join('')}</div>`+(errors.length?`<div class="error-list"><strong>${errors.length} 项待完善</strong>${errors.map((e,i)=>`<button data-error="${i}">${esc(e.message)} · 修改</button>`).join('')}</div>`:'<p class="check-result">✓ 表单检查通过</p>')+`${runPanel()}<section class="block" aria-label="导出配置"><h3>导出配置</h3><div class="export-actions"><button data-action="export" ${errors.length?'disabled':''}>下载场景包</button>${action('preview','预览 JSON')}</div></section>`;}
function selection(name,label,items,selected){return `<div class="field-title">${label} <b class="required">*</b></div><div class="checks">${items.length?items.map(x=>`<label class="check"><input type="checkbox" name="${name}" value="${x.id}" ${selected.includes(x.id)?'checked':''}>${esc(x.name)}</label>`).join(''):'<p class="hint">暂无可选项，请先配置相应的 Group 或空间成员。</p>'}</div>`;}
function channelSelect(value){return `<label class="field"><span>协作空间 <b class="required">*</b></span><select name="channel"><option value="">选择协作空间</option>${draft.channels.map(c=>`<option value="${c.id}" ${c.id===value?'selected':''}># ${esc(c.name)}</option>`).join('')}</select></label>`;}
function assignmentFields(t){
 if(draft.agents.length<2)return '';
 const direct=t.assignment==='direct';
 const all=t.allAgents ?? (!t.agents.length || t.eligible?.includes('*'));
 const members=draft.agents.map(a=>direct
   ? `<option value="${a.id}" ${a.id===t.assigneeId?'selected':''}>${esc(a.name)}</option>`
   : `<label><input name="agents" type="checkbox" value="${a.id}" ${!all&&t.agents.includes(a.id)?'checked':''}>${esc(a.name)}</label>`).join('');
 return `<label class="field">任务分派<select name="assignment"><option value="eligible">限制可领取人员</option><option value="direct" ${direct?'selected':''}>指定执行者</option></select></label>`+
   (direct?`<label class="field">执行者<select name="assigneeId" required><option value="">请选择</option>${members}</select></label>`:
   `<fieldset><legend>可领取人员</legend><label><input type="checkbox" name="allAgents" ${all?'checked':''}>All（所有 Agent）</label>${members}</fieldset>`);
}
function taskFields(t){
 return field('title','任务名',t.title,{required:true})+field('instruction','任务描述',t.instruction,{area:true,required:true})+
   '<div id="assignment-fields">'+assignmentFields(t)+'</div><h3>交付要求</h3>'+
   field('acceptance','验收标准',t.acceptance||'',{area:true,optional:true})+
   `<label><input name="collectFile" type="checkbox" ${t.collectFile?'checked':''}>添加交付文件</label><div id="delivery-fields" ${t.collectFile?'':'hidden'}>${field('deliveryName','交付文件名',t.deliveryName||'')}</div>`;
}
function eventFields(e){
 if(isAgentEvent(e.type))return `<label class="field"><span>目标 Agent *</span><select name="agentId" required><option value="">选择 Agent</option>${draft.agents.map(a=>`<option value="${a.id}" ${a.id===e.agentId?'selected':''}>${esc(a.name)}</option>`).join('')}</select></label>`;
 return e.type==='file_write'?`<label class="field"><span>源文件 *</span><input type="file" name="payload" aria-label="事件源文件"><div class="hint">${esc(pendingFile?.name||files.get(e.id)?.name||'尚未选择文件')} · UTF-8 文本，上限 128 KiB</div></label>`+channelSelect(e.channel)+field('filename','目标文件名',e.filename,{required:true,hint:'使用英文文件名，例如 notice.md。通过 doc.write 更新受控文档。'}):e.type==='task_create'?taskFields(e):field('op','操作名',e.op,{required:true,hint:'例如 db.query。平台尚未提供操作目录，请填写已知操作。'})+field('params','操作参数（JSON）',e.params,{area:true,required:true,hint:'参数必须是对象；操作是否存在及参数语义由平台校验。'});}
function openEditor(kind,id){$('#editor-error').hidden=true;const original=draft[kind].find(x=>x.id===id)||(kind==='tasks'?draft.libraryTasks?.find(x=>x.id===id):null);const fresh={id:uid(),name:'',role:'',groups:[],wake_mode:'all',title:'',instruction:'',channel:draft.channels[0]?.id||'',agents:[],type:'file_write',seconds:60,fileIds:[],format:'Markdown',filename:'notice.md',op:'db.query',params:'{"table":"tickets","limit":10}',description:''};editing={kind,item:structuredClone(original||fresh),isNew:!original};pendingFile=null;$('#editor-title').textContent=(original?'编辑':'添加')+({groups:'Group',agents:'Agent',channels:'协作空间',tasks:'任务',events:'定时事件'}[kind]);const e=editing.item;
 $('#editor-body').innerHTML=(['groups','agents','channels'].includes(kind)?field('name','名称',e.name,{required:true,hint:'以字母开头，最多 32 位，支持字母、数字、下划线和短横线。'}):'')+(kind==='agents'?field('role','职责说明',e.role,{area:true,optional:true}):'')+(['agents','channels'].includes(kind)?('<details><summary>高级设置</summary>'+(kind==='agents'?`<label><input type="checkbox" name="enabled" ${e.enabled===false?'':'checked'}>场景开始时启用</label>`:'')+selection('groups',kind==='agents'?'所属 Groups':'允许访问的 Groups',draft.groups,e.groups).replace(' <b class="required">*</b>','')+'</details>'):'')+(kind==='channels'?`<label><input type="checkbox" name="everyone" ${e.everyone?'checked':''}>所有成员</label>`+selection('agentIds','直接加入的成员',draft.agents,e.agentIds||[]).replace(' <b class="required">*</b>','')+selection('fileIds','关联文件',workspaceFiles.map(f=>({id:f.id,name:f.file.name})),e.fileIds||[]).replace(' <b class="required">*</b>','')+`<div id="member-preview" class="notice">可访问成员：${esc(members(draft,e).map(a=>a.name).join('、')||'暂无')}</div><details><summary>高级设置</summary><label class="field"><span>消息唤醒方式</span><select name="wake_mode">${[['all','所有成员'],['mention_only','仅被 @ 时'],['none','消息不触发唤醒']].map(([v,l])=>`<option value="${v}" ${e.wake_mode===v?'selected':''}>${l}</option>`).join('')}</select></label></details>`:'')+(kind==='tasks'?taskFields(e):'')+(kind==='events'?field('seconds','运行开始后多少秒触发',e.seconds,{type:'number',required:true})+`<label class="field"><span>事件行为 *</span><select name="type">${Object.entries(eventLabels).map(([v,l])=>`<option value="${v}" ${e.type===v?'selected':''}>${l}</option>`).join('')}</select></label><div id="event-fields">${eventFields(e)}</div>`:'');if(draft.preset&&['groups','agents','channels'].includes(kind)&&original){$('#editor-body input[name="name"]').readOnly=true;}$('#editor-form button[type="submit"]').textContent=kind==='tasks'&&!draft.tasks.some(t=>t.id===id)?'加入本次运行':'保存';$('#editor-form [data-close]').textContent=kind==='tasks'?'返回任务模板':'取消';$('#editor-form [data-close]').dataset.taskReturn=kind==='tasks'?'true':'';$('#editor').showModal();}
function collect(){const form=new FormData($('#editor-form'));const item={...editing.item};for(const [k,v] of form)if(!['groups','agents','fileIds','payload'].includes(k))item[k]=k==='seconds'?Number(v):v;if(editing.kind==='agents')item.enabled=form.has('enabled');if(editing.kind==='channels'){item.everyone=form.has('everyone');item.agentIds=form.getAll('agentIds');}if(['agents','channels'].includes(editing.kind))item.groups=form.getAll('groups');if(editing.kind==='tasks'||(editing.kind==='events'&&item.type==='task_create')){item.agents=form.getAll('agents');item.allAgents=draft.agents.length===1||form.has('allAgents');item.collectFile=form.has('collectFile');}if(['channels','tasks'].includes(editing.kind))item.fileIds=form.getAll('fileIds');return item;}
$('#editor-form').addEventListener('change',e=>{if(e.target.name==='agents'&&e.target.checked)$('#editor-form [name="allAgents"]').checked=false;
 if(e.target.name==='allAgents'&&e.target.checked)$('#editor-form').querySelectorAll('[name="agents"]').forEach(input=>input.checked=false);
 const item=collect();
 if(e.target.name==='assignment'){
   if(item.assignment==='eligible'&&!item.agents.length)item.allAgents=true;
   $('#assignment-fields').innerHTML=assignmentFields(item);
 }
 if(e.target.name==='collectFile')$('#delivery-fields').hidden=!item.collectFile;
 if(e.target.name==='type') {editing.item=item;$('#event-fields').innerHTML=eventFields(item);}if(['groups','everyone','agentIds'].includes(e.target.name)&&$('#member-preview'))$('#member-preview').textContent='可访问成员：'+(members(draft,item).map(a=>a.name).join('、')||'暂无');if(e.target.name==='payload'){const f=e.target.files[0];if(f?.size>128*1024){e.target.value='';toast('事件文本不能超过 128 KiB');}else pendingFile=f||null;}});
$('#editor-form').addEventListener('submit',e=>{e.preventDefault();const item=collect();const {kind}=editing;const candidate=structuredClone(draft);const index=candidate[kind].findIndex(x=>x.id===item.id);if(index<0)candidate[kind].push(item);else candidate[kind][index]=item;syncDefaultChannel(candidate);const trialFiles=new Map(files);if(pendingFile)trialFiles.set(item.id,pendingFile);const errors=validate(candidate,trialFiles).filter(e=>e.target===item.id);if(errors.length){toast(errors[0].message);return;}draft=candidate;if(pendingFile)files.set(item.id,pendingFile);if(kind==='events'&&item.type!=='file_write')files.delete(item.id);$('#editor').close();render();toast('配置已保存');});
function remove(kind,id){if(draft.preset&&['groups','agents','channels'].includes(kind)){const item=draft[kind].find(x=>x.id===id);const original=kind==='groups'?draft.preset.config.agents.some(a=>a.groups.includes(item?.name)):draft.preset.config[kind].some(x=>x.name===item?.name);if(original){toast('这是预设环境的固定成员。可以编辑职责与权限；自由搭建请创建新场景。');return;}}let refs=[];if(kind==='groups')refs=[...draft.agents,...draft.channels].filter(x=>x.groups.includes(id)).map(x=>x.name);if(kind==='agents')refs=[...draft.events.filter(e=>isAgentEvent(e.type)&&e.agentId===id).map(eventLabel),...sharedData.filter(f=>f.agentIds?.includes(id)).map(f=>f.file.name),...draft.channels.filter(c=>c.agentIds?.includes(id)).map(c=>c.name), ...[...draft.tasks,...draft.events.filter(e=>e.type==='task_create')].filter(x=>x.assignment==='direct'?x.assigneeId===id:x.agents.includes(id)).map(x=>x.title)];if(kind==='channels')refs=draft.events.filter(e=>e.type==='file_write'&&e.channel===id).map(x=>x.title||x.description||'文件写入事件');if(refs.length){toast('仍被引用：'+refs.join('、')+'。请先调整这些配置。');return;}draft[kind]=draft[kind].filter(x=>x.id!==id);files.delete(id);render();}
function download(blob,name){const url=URL.createObjectURL(blob),link=document.createElement('a');link.href=url;link.download=name;link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);}
async function exportPackage(){
 if(validate(draft,files).length){step=4;render();return;}
 const encoder=new TextEncoder();
 const encode=value=>encoder.encode(JSON.stringify(value,null,2));
 const entries=[
   ['scenario.json',encode(serialize(draft,files))],
   ['examples/project-v2.json',encode(projectConfig())]
 ];
 const database=files.get('database');
 if(draft.preset){
   for(const [path,bytes] of presetAssets){
     if(path==='world/handler.py'&&files.has('handler'))continue;
     const replaced=path==='world/openlibrary.sqlite' && draft.databaseReplaced;
     entries.push([path,replaced?new Uint8Array(await database.arrayBuffer()):bytes]);
   }
 }else if(database){
   const path=database.name.toLowerCase().endsWith('.sql')?'world/seed.sql':'world/data.sqlite';
   entries.push([path,new Uint8Array(await database.arrayBuffer())]);
 }
 if(files.has('handler'))entries.push(['world/handler.py',new Uint8Array(await files.get('handler').arrayBuffer())]);
 if(draft.schemaText?.trim())entries.push(['world/schema.txt',encoder.encode(draft.schemaText.trim())]);
 for(const x of sharedData){
   entries.push(['world/workspaces/'+x.id+'/'+x.file.name,new Uint8Array(await x.file.arrayBuffer())]);
 }
 for(const x of workspaceFiles){
   const bytes=new Uint8Array(await x.file.arrayBuffer());
   entries.push(['examples/files/'+x.id+'/'+x.file.name,bytes]);
   for(const c of draft.channels.filter(c=>c.fileIds?.includes(x.id))){
     entries.push(['world/workspaces/ch_'+c.name+'/'+x.id+'/'+x.file.name,bytes]);
   }
 }
 for(const e of draft.events.filter(e=>e.type==='file_write')){
   entries.push(['events/'+e.id+'.bin',new Uint8Array(await files.get(e.id).arrayBuffer())]);
 }
 download(zip(entries),'scenario-v3-package.zip');
 toast('场景包已导出');
}

document.addEventListener('click',async e=>{const b=e.target.closest('button');if(!b)return;if(b.hasAttribute('data-close')){b.closest('dialog').close();if(b.dataset.taskReturn==='true'){step=3;render();$('#task-templates')?.scrollIntoView({block:'start'});}return;}if(b.dataset.step!==undefined){step=Number(b.dataset.step);render();return;}if(b.dataset.edit){openEditor(b.dataset.edit,b.dataset.id);return;}if(b.dataset.delete){remove(b.dataset.delete,b.dataset.id);return;}if(b.dataset.error!==undefined){const issue=validate(draft,files)[Number(b.dataset.error)];step=issue.step;render();const kind=['groups','agents','channels','tasks','events'].find(k=>draft[k].some(x=>x.id===issue.target));if(kind)openEditor(kind,issue.target);else {const target=document.querySelector(`[data-root="${issue.target}"]`)||document.getElementById(issue.target);const details=target?.closest('details');if(details)details.open=true;target?.scrollIntoView({block:'center'});target?.focus();}return;}
 const act=b.dataset.action;if(!act)return;try{
 if(act==='help'){
   $('#help-title').textContent=labels[step]+' · 字段说明';
   $('#help-options').innerHTML=pageHelp[step].map(([name,description])=>`<dt>${esc(name)}</dt><dd>${esc(description)}</dd>`).join('');
   $('#page-help').showModal();
 }
 if(act==='extensions'){
   const form=$('#extensions-form');form.reset();
   form.elements.config.value=draft.extension?JSON.stringify(draft.extension,null,2):'';
   $('#handler-name').textContent=files.get('handler')?.name || (draft.preset?.config.world.handler?'沿用预设处理器':'');
   $('#extension-error').textContent='';$('#extensions').showModal();
 }
 if(act==='templates'){catalog=false;step=3;render();$('#task-templates')?.scrollIntoView({block:'start',behavior:'smooth'});}if(act==='catalog'){catalog=true;render();}if(act==='resume'){catalog=false;render();}if(act==='open-library'){await loadLibrary(b);}if(act==='back'||act==='next'){step+=act==='next'?1:-1;render();window.scrollTo({top:0,behavior:'smooth'});}if(act==='check'){checked=true;render();toast(validate(draft,files).length?'请修改标出的配置项':'表单检查通过，仍需平台环境校验');}if(act==='blank'){if(draft.title&&!confirm('创建新场景会替换当前草稿，是否继续？'))return;draft=emptyDraft();files=new Map();presetAssets=new Map();sharedData=[];workspaceFiles=[];catalog=false;step=0;checked=false;render();}if(act==='preview'||act==='download-json'){let manifest;try{manifest=serialize(draft,files);}catch{toast('事件参数不是有效 JSON，请先在任务与事件中修改。');return;}if(act==='preview'){$('#json-code').textContent=JSON.stringify(manifest,null,2);$('#json-dialog').showModal();}else download(new Blob([JSON.stringify(manifest,null,2)],{type:'application/json'}),'scenario.json');}if(act==='export'){b.disabled=true;try{await exportPackage();}finally{b.disabled=false;}}}catch(err){toast('操作未完成：'+err.message);b.disabled=false;}});
document.addEventListener('input',e=>{if(e.target.id==='scenario-search'){const query=e.target.value.toLowerCase().trim();let matches=0;document.querySelectorAll('.catalog-card').forEach(card=>{card.hidden=!card.dataset.search.includes(query);if(!card.hidden)matches++;});$('#no-match').hidden=matches>0;return;}const key=e.target.dataset.root;if(key){draft[key]=key==='maxClaims'?Number(e.target.value):e.target.value;renderOverview();}});
document.addEventListener('change',async e=>{if(e.target.id!=='database-file')return;const file=e.target.files[0];if(!file)return;if(file.size>20*1024*1024||!file.size||! /\.(sql|db|sqlite|sqlite3)$/i.test(file.name)){toast('请选择非空 SQL 或 SQLite 文件，大小不超过 20 MiB。');e.target.value='';return;}if(draft.preset&&file.name.toLowerCase().endsWith('.sql')){toast('Open Library 请上传 SQLite 数据库。');return;}if(!file.name.toLowerCase().endsWith('.sql')){const header=new TextDecoder().decode(await file.slice(0,16).arrayBuffer());if(header!=='SQLite format 3\0'){toast('该文件缺少有效的 SQLite 文件头。');e.target.value='';return;}}files.set('database',file);draft.databaseReplaced=true;render();toast('已选择数据库，启动时检查表结构。');});
async function loadLibrary(button){
 if(draft.title&&!confirm('打开预设将替换当前草稿，是否继续？'))return;
 button.disabled=true;
 try{const response=await fetch('builder/presets/openlibrary/manifest.json');if(!response.ok)throw Error('预设加载失败');const {manifest,files:paths}=await response.json();const loaded=await Promise.all(paths.map(async path=>{const r=await fetch('builder/presets/openlibrary/'+path);if(!r.ok)throw Error('无法读取场景文件');return [path,new Uint8Array(await r.arrayBuffer())];}));presetAssets=new Map(loaded);draft=openLibraryDraft(manifest);sharedData=[];workspaceFiles=[];files=new Map([['database',new File([presetAssets.get('world/openlibrary.sqlite')],'openlibrary.sqlite')]]);catalog=false;step=0;checked=false;render();}catch(error){button.disabled=false;toast(error.message);}
}
render();

document.addEventListener('change',async e=>{if(e.target.id!=='schema-file')return;const f=e.target.files[0];if(!f)return;if(!f.size||f.size>256*1024){toast('结构说明须为非空文本，最大 256 KiB。');return;}const text=await f.text();if(text.includes('\0')){toast('请选择文本格式的结构说明。');return;}draft.schemaText=text;render();});
document.addEventListener('click',e=>{if(!e.target.closest('[data-action="reset-database"]'))return;files.set('database',new File([presetAssets.get('world/openlibrary.sqlite')],'openlibrary.sqlite'));draft.databaseReplaced=false;draft.schemaText='';render();});

document.addEventListener('change',e=>{if(!['shared-data-input','workspace-files-input'].includes(e.target.id))return;const list=e.target.id==='shared-data-input'?sharedData:workspaceFiles;const incoming=[...e.target.files];if(incoming.some(f=>f.size>20*1024*1024)||[...sharedData,...workspaceFiles].reduce((n,x)=>n+x.file.size,0)+incoming.reduce((n,f)=>n+f.size,0)>100*1024*1024){toast('单文件最多 20 MiB，总计最多 100 MiB。');return;}for(const file of incoming)list.push({id:uid(),file});render();toast('文件已加入草稿');});
document.addEventListener('click',e=>{const b=e.target.closest('[data-remove-asset]');if(!b)return;const id=b.dataset.removeAsset;if(b.dataset.assetKind==='data')sharedData=sharedData.filter(f=>f.id!==id);else{if(draft.channels.some(c=>(c.fileIds||[]).includes(id))){toast('请先取消 Channel 对此文件的关联');return;}workspaceFiles=workspaceFiles.filter(f=>f.id!==id);}render();});

document.addEventListener('change',event=>{
 const control=event.target;
 const area=control.closest('[data-asset]');
 if(!area)return;
 const file=sharedData.find(x=>x.id===area.dataset.asset);
 if(control.matches('[data-file-mode]')){file.mode=control.value;return;}
 if(control.matches('[data-file-all]'))file.agentIds=[];
 if(control.matches('[data-file-agent]'))file.agentIds=[...area.querySelectorAll('[data-file-agent]:checked')].map(el=>el.dataset.fileAgent);
 render();
});

$('#extensions-form').addEventListener('submit',e=>{
 e.preventDefault();
 const form=e.currentTarget, value=form.elements.config.value.trim();
 try{
   const extension=value?JSON.parse(value):{};
   if(!extension||Array.isArray(extension)||typeof extension!=='object')throw Error('请填写 JSON 对象');
   for(const [key,item] of Object.entries(extension)){
     if(!['tasks','events','task_templates','task_machine'].includes(key))throw Error('不支持的扩展字段：'+key);
     if(['tasks','events'].includes(key)?!Array.isArray(item):!item||typeof item!=='object'||Array.isArray(item))throw Error(key+' 格式错误');
   }
   const handler=form.elements.handler.files[0];
   if(handler&&!handler.name.endsWith('.py'))throw Error('请选择 Python 文件');
   draft.extension=Object.keys(extension).length?extension:null;
   if(form.elements.removeHandler.checked)files.delete('handler');
   else if(handler)files.set('handler',handler);
   $('#extensions').close();render();
 }catch(error){$('#extension-error').textContent=error.message;}
});
