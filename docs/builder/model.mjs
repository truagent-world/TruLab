export const uid = () => 'x' + globalThis.crypto.randomUUID().replaceAll('-', '').slice(0, 12);
export const seedSQL = "CREATE TABLE tickets (id INTEGER PRIMARY KEY, title TEXT NOT NULL, status TEXT NOT NULL);\nINSERT INTO tickets VALUES (1, '核验资料并提交修订建议', 'open');\n";
export function emptyDraft() { return {title:'',description:'',briefing:'',worldDescription:'',groups:[],agents:[],channels:[],tasks:[],events:[],outputs:[],maxClaims:1,tables:''}; }
export function exampleDraft() { return {title:'资料修订工作室', description:'让编辑与审核人员协作核验资料，形成可追溯的修订建议。',briefing:'请先阅读 tickets 表中的任务资料。Editor 整理证据并在 general 空间提交修订建议，Reviewer 核验来源并给出最终结论。通过任务频道提交审核结论。',worldDescription:'示例 SQLite 数据库包含 tickets 表，记录待核验事项。团队拥有只读权限。',groups:[{id:'g1',name:'editors'},{id:'g2',name:'reviewers'}],agents:[{id:'a1',name:'Editor',role:'整理资料、核验来源，提交修订建议。',groups:['g1']},{id:'a2',name:'Reviewer',role:'独立审核证据，给出最终结论。',groups:['g2']}],channels:[{id:'c1',name:'general',groups:['g1','g2'],wake_mode:'all'}],tasks:[{id:'t1',title:'核验并整理修订建议',instruction:'读取 tickets 表中的事项，核验相关资料，在 general 空间协作，在任务频道提交修订建议与审核结论。',channel:'c1',agents:['a1','a2']}],events:[],outputs:[{id:'o1',channel:'c1',description:'包含证据来源、修订建议与审核结论的 Markdown 报告。'}],maxClaims:1,tables:'tickets'}; }
export const members = (draft, channel) => draft.agents.filter(a => channel?.everyone || channel?.agentIds?.includes(a.id) || a.groups.some(g => channel?.groups.includes(g)));
export const isAgentEvent = type => type === 'agent_wake' || type === 'agent_suspend';
const namePattern = /^[A-Za-z][A-Za-z0-9_-]{0,31}$/;
export function validate(d, files) {
 const errors=[]; const add=(step,message,target)=>errors.push({step,message,target}); const required=(v,step,label,target)=>{if(!String(v??'').trim())add(step,`${label}不能为空`,target);};
 for(const [key,label] of [['title','场景标题'],['briefing','Agent 共享说明']])required(d[key],0,label,key);
 if(files.has('database')&&!d.preset&&!d.tables.split(',').every(t=>/^[A-Za-z_][A-Za-z0-9_]*$/.test(t.trim())))add(0,'填写要开放的数据库表名','tables');
 for(const [key,label,max] of [['groups','Group',32],['agents','Agent',50],['channels','协作空间',64]]) {
  if(key==='agents'&&!d[key].length)add(1,`请至少添加一个${label}`,key);
  if(d[key].length>max)add(1,`${label}数量不能超过 ${max}`,key);
  const seen=new Set();for(const item of d[key]){if(!namePattern.test(item.name))add(1,`${label}「${item.name || '未命名'}」名称应以字母开头，限 32 位字母、数字、_ 或 -`,item.id);if(seen.has(item.name))add(1,`${label}名称「${item.name}」重复`,item.id);seen.add(item.name);if(item.groups && item.groups.some(id=>!d.groups.some(g=>g.id===id)))add(1,`「${item.name}」请选择有效 Group`,item.id);}
 }
 for(const a of d.agents){if(new TextEncoder().encode(a.role).length>4096)add(1,`${a.name} 的职责超过 4 KiB`,a.id);}
 for(const c of d.channels)if(!members(d,c).length)add(1,`空间「${c.name}」没有可访问的 Agent`,c.id);
 if(!Number.isInteger(d.maxClaims)||d.maxClaims<1)add(2,'每轮领取数量必须为正整数','maxClaims');
 if(!d.tasks.length&&!d.extension?.tasks?.length&&!d.extension?.events?.length&&!d.events.some(e=>e.type==='task_create'))add(2,'请至少添加一项任务','tasks');
 if(d.tasks.length>256)add(2,'初始任务不能超过 256 项','tasks');
 const checkTask=(t,label,target)=>{required(t.title,2,`${label}标题`,target);required(t.instruction,2,`${label}描述`,target);if(d.agents.length>1){
   if(t.assignment==='direct'&&!d.agents.some(a=>a.id===t.assigneeId))add(2,label+'请选择执行者',target);
   if(t.assignment!=='direct'&&t.allAgents===false&&!t.agents.length)add(2,label+'请选择可领取人员或 All',target);
   if(t.assignment!=='direct'&&t.agents.some(id=>!d.agents.some(a=>a.id===id)))add(2,label+'包含无效成员',target);
 }if(t.collectFile&&!/^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$/u.test(t.deliveryName||''))add(2,label+'交付文件名须以字母或数字开头，可含点、下划线和短横线',target);
 for(const [key,max] of [['title',256],['instruction',65536]])if(new TextEncoder().encode(t[key]).length>max)add(2,`${label}${key==='title'?'标题':'描述'}超过 ${max} 字节`,target);};
 d.tasks.forEach((t,i)=>checkTask(t,`任务 ${i+1}：`,t.id));
 for(const [i,e] of d.events.entries()) { const label=`事件 ${i+1}：`;if(!Number.isFinite(e.seconds)||e.seconds<0)add(2,label+'触发时间必须为非负数',e.id);
 if(isAgentEvent(e.type)&&!d.agents.some(a=>a.id===e.agentId))add(2,label+'请选择有效的目标 Agent',e.id);
 if(e.type==='task_create')checkTask(e,label,e.id);
 if(e.type==='file_write'){if(!files.has(e.id))add(2,label+'请选择源文件',e.id);if(!d.channels.some(c=>c.id===e.channel))add(2,label+'请选择目标空间',e.id);if(!/^[A-Za-z0-9_-][A-Za-z0-9_.-]*$/.test(e.filename)||e.filename.includes('..')||['credentials.json','state.json','agent-keys.json','tools.sock'].includes(e.filename))add(2,label+'目标文件名不合法',e.id);}
 if(e.type==='world_call'){required(e.op,2,label+'操作名',e.id);try{const p=JSON.parse(e.params);if(!p||Array.isArray(p)||typeof p!=='object')throw Error();}catch{add(2,label+'参数必须是有效 JSON 对象',e.id);}}
 }
 return errors;
}
export function serialize(d, files, sharedData=[]) {
 const groupNames = ids => ids.map(id => d.groups.find(g => g.id === id).name);
 const preset = d.preset?.config;
 const template = t => d.libraryTasks?.find(original => original.id === t.id);
 function task(t) {
   const original = template(t);
   const agentName=id=>d.agents.find(a=>a.id===id)?.name;
   const direct=d.agents.length===1 ? d.agents[0].name : t.assignment==='direct' ? agentName(t.assigneeId) : null;
   let eligible=['*'];
   if(!direct && !t.allAgents && t.agents.length){
     eligible=original && JSON.stringify(original.agents)===JSON.stringify(t.agents)
       ? original.eligible : t.agents.map(agentName);
   }
   const parts=[t.instruction];
   if(t.acceptance?.trim())parts.push('验收标准：'+t.acceptance.trim());
   if(t.collectFile){
     const workspace='delivery_'+t.id;
     const writers=direct?[direct]:eligible;
     config.world.workspaces ??= {};
     config.world.workspaces[workspace]={mode:'isolated_copy',access_by:writers,
       artifacts:{submit_by:writers,read_by:writers}};
     parts.push('交付文件：使用 world ws.submit 将 '+t.deliveryName+' 提交到工作区 '+workspace+'，artifact_id 使用文件名。');
   }
   return {title:t.title,instruction:parts.join('\n\n'),...(direct?{assignee:direct}:{eligible})};
 }
 const result = d.preset ? structuredClone(d.preset) : {schema_version:'3.0', id:'custom_scenario',
   version:'1.0.0', license:'LicenseRef-User-Provided', config:{}};
 result.title = d.title;
 result.description = d.briefing;
 const config = result.config;
 config.briefing = d.briefing;
 config.agents = d.agents.map(a => ({name:a.name, role:a.role, groups:groupNames(a.groups), ...(a.enabled === false ? {enabled:false} : {})}));
 config.channels = d.channels.map(c => {
   const names = groupNames(c.groups);
   const agents = d.agents.filter(a => c.agentIds?.includes(a.id)).map(a => a.name);
   return {name:c.name, wake_mode:c.wake_mode, members:c.everyone ? ['*'] : [...names, ...agents]};
 });
 const sql = files.get('database')?.name.toLowerCase().endsWith('.sql');
 config.world ??= {database:{[sql?'seed_sql':'db']:sql?'world/seed.sql':'world/data.sqlite',
   tables:Object.fromEntries(d.tables.split(',').map(t=>[t.trim(), {read_by:['*']}]))}};
 if (!files.has('database')) delete config.world.database;
 config.world.description = d.worldDescription + (d.schemaText?.trim() ? '\n\n数据结构说明：\n' + d.schemaText.trim() : '');
 config.task_machine = {...config.task_machine, max_claims_per_turn:d.maxClaims};
 const scheduled = new Set();
 config.events = (preset?.events || []).flatMap(event => {
   const actions = event.actions.flatMap((action, i) => {
     if (action.type !== 'task_create') return [structuredClone(action)];
     const id = event.id + '-' + i;
     scheduled.add(id);
     const selected = d.tasks.find(t => t.id === id);
     return selected ? [{type:'task_create', ...task(selected)}] : [];
   });
   return actions.length ? [{...event, actions}] : [];
 });
 config.tasks = d.tasks.filter(t => !scheduled.has(t.id)).map(task);
 for (const e of d.events) {
   let action;
   if (e.type === 'file_write') {
     const docId = 'event/' + e.id + '/' + e.filename;
     const channel = config.channels.find(c => c.name === d.channels.find(ch => ch.id === e.channel).name);
     config.world.documents ??= {};
     config.world.documents.items ??= {};
     config.world.documents.items[docId] = {format:'text', read_by:channel.members, initial_content:''};
     action = {type:'world_call', op:'doc.write', params:{doc_id:docId},
       payload_src:'events/' + e.id + '.bin', payload_format:'text', payload_param:'content'};
   } else if (isAgentEvent(e.type)) {
     action = {type:e.type, agent:d.agents.find(a => a.id === e.agentId).name};
   } else if (e.type === 'task_create') {
     action = {type:e.type, ...task(e)};
   } else {
     action = {type:'world_call', op:e.op, params:JSON.parse(e.params)};
   }
   config.events.push({id:e.id, trigger:{type:'at', seconds:e.seconds}, actions:[action]});
 }
 for(const channel of d.channels.filter(c=>c.fileIds?.length)){
   config.world.workspaces ??= {};
   const access=config.channels.find(c=>c.name===channel.name).members;
   config.world.workspaces['ch_'+channel.name]={mode:'readonly',src:'ch_'+channel.name,access_by:access};
 }
 for(const asset of sharedData){
   config.world.workspaces ??= {};
   const access=asset.agentIds?.length ? asset.agentIds.map(id=>d.agents.find(a=>a.id===id).name) : ['*'];
   config.world.workspaces[asset.id]={mode:asset.mode||'readonly',src:asset.id,access_by:access};
 }
 if(files.has('handler'))config.world.handler='world/handler.py';
 if(!['handler','database','documents','workspaces','mounts'].some(key=>config.world[key]))delete config.world;
 if(d.extension){
   const extra=d.extension;
   if(extra.task_templates)config.task_templates={...config.task_templates,...extra.task_templates};
   if(extra.task_machine)config.task_machine=structuredClone(extra.task_machine);
   config.tasks.push(...structuredClone(extra.tasks||[]));
   config.events.push(...structuredClone(extra.events||[]));
 }
 return result;
}
// ZIP STORE: UTF-8 names, CRC-32, no dependency or network request.
export function zip(entries) {
 const encoder=new TextEncoder(), chunks=[],central=[];let offset=0;
 const crc=bytes=>{let c=0xffffffff;for(const byte of bytes){c^=byte;for(let i=0;i<8;i++)c=(c>>>1)^((c&1)?0xedb88320:0);}return(c^0xffffffff)>>>0;};
 for(const [path,bytes] of entries){const name=encoder.encode(path),checksum=crc(bytes),h=new Uint8Array(30+name.length),v=new DataView(h.buffer);v.setUint32(0,0x04034b50,true);v.setUint16(4,20,true);v.setUint16(6,0x800,true);v.setUint32(14,checksum,true);v.setUint32(18,bytes.length,true);v.setUint32(22,bytes.length,true);v.setUint16(26,name.length,true);h.set(name,30);chunks.push(h,bytes);const ch=new Uint8Array(46+name.length),cv=new DataView(ch.buffer);cv.setUint32(0,0x02014b50,true);cv.setUint16(4,20,true);cv.setUint16(6,20,true);cv.setUint16(8,0x800,true);cv.setUint32(16,checksum,true);cv.setUint32(20,bytes.length,true);cv.setUint32(24,bytes.length,true);cv.setUint16(28,name.length,true);cv.setUint32(42,offset,true);ch.set(name,46);central.push(ch);offset+=h.length+bytes.length;}
 const end=new Uint8Array(22),ev=new DataView(end.buffer);ev.setUint32(0,0x06054b50,true);ev.setUint16(8,entries.length,true);ev.setUint16(10,entries.length,true);ev.setUint32(12,central.reduce((n,c)=>n+c.length,0),true);ev.setUint32(16,offset,true);return new Blob([...chunks,...central,end],{type:'application/zip'});
}
