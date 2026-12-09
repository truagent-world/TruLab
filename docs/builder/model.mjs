export const uid = () => 'x' + globalThis.crypto.randomUUID().replaceAll('-', '').slice(0, 12);
export const seedSQL = "CREATE TABLE tickets (id INTEGER PRIMARY KEY, title TEXT NOT NULL, status TEXT NOT NULL);\nINSERT INTO tickets VALUES (1, '核验资料并提交修订建议', 'open');\n";
export function emptyDraft() { return {title:'',description:'',briefing:'',worldDescription:'',groups:[],agents:[],channels:[],tasks:[],events:[],outputs:[],maxClaims:1,tables:''}; }
export function exampleDraft() { return {title:'资料修订工作室', description:'让编辑与审核人员协作核验资料，形成可追溯的修订建议。',briefing:'请先阅读 tickets 表中的任务资料。Editor 整理证据并在 general 空间提交修订建议，Reviewer 核验来源并给出最终结论。将交付文件保存到协作空间的 output 目录。',worldDescription:'示例 SQLite 数据库包含 tickets 表，记录待核验事项。团队拥有只读权限。',groups:[{id:'g1',name:'editors'},{id:'g2',name:'reviewers'}],agents:[{id:'a1',name:'Editor',role:'整理资料、核验来源，提交修订建议。',groups:['g1']},{id:'a2',name:'Reviewer',role:'独立审核证据，给出最终结论。',groups:['g2']}],channels:[{id:'c1',name:'general',groups:['g1','g2'],wake_mode:'all'}],tasks:[{id:'t1',title:'核验并整理修订建议',instruction:'读取 tickets 表中的事项，核验相关资料，在 general 空间协作，将建议与审核结论写入 output/report.md。',channel:'c1',agents:['a1','a2']}],events:[],outputs:[{id:'o1',channel:'c1',description:'包含证据来源、修订建议与审核结论的 Markdown 报告。'}],maxClaims:1,tables:'tickets'}; }
export const members = (draft, channel) => draft.agents.filter(a => a.groups.some(g => channel?.groups.includes(g)));
const namePattern = /^[A-Za-z][A-Za-z0-9_-]{0,31}$/;
export function validate(d, files) {
 const errors=[]; const add=(step,message,target)=>errors.push({step,message,target}); const required=(v,step,label,target)=>{if(!String(v??'').trim())add(step,`${label}不能为空`,target);};
 for(const [key,label] of [['title','场景标题'],['description','场景描述'],['briefing','Agent 共享说明'],['worldDescription','环境数据说明']])required(d[key],0,label,key);
 if(!files.has('database'))add(0,'请选择环境数据文件','database');
 if(!d.preset&&!d.tables.trim())add(0,'自定义数据待平台识别表结构，暂不能生成可运行场景包','database');
 else if(!d.tables.split(',').every(t=>/^[A-Za-z_][A-Za-z0-9_]*$/.test(t.trim())))add(0,'请填写有效表名，多个表名用英文逗号分隔','tables');
 for(const [key,label,max] of [['groups','Group',32],['agents','Agent',50],['channels','协作空间',64]]) {
  if(!d[key].length)add(1,`请至少添加一个${label}`,key);
  if(d[key].length>max)add(1,`${label}数量不能超过 ${max}`,key);
  const seen=new Set();for(const item of d[key]){if(!namePattern.test(item.name))add(1,`${label}「${item.name || '未命名'}」名称应以字母开头，限 32 位字母、数字、_ 或 -`,item.id);if(seen.has(item.name))add(1,`${label}名称「${item.name}」重复`,item.id);seen.add(item.name);if(item.groups && (!item.groups.length || item.groups.some(id=>!d.groups.some(g=>g.id===id))))add(1,`「${item.name}」请选择有效 Group`,item.id);}
 }
 for(const a of d.agents){required(a.role,1,`${a.name} 的职责`,a.id);if(new TextEncoder().encode(a.role).length>4096)add(1,`${a.name} 的职责超过 4 KiB`,a.id);}
 for(const c of d.channels)if(!members(d,c).length)add(1,`空间「${c.name}」没有可访问的 Agent`,c.id);
 if(!Number.isInteger(d.maxClaims)||d.maxClaims<1)add(2,'每轮领取数量必须为正整数','maxClaims');
 if(!d.tasks.length)add(2,'请至少添加一项初始任务','tasks');
 if(d.tasks.length>256)add(2,'初始任务不能超过 256 项','tasks');
 const checkTask=(t,label,target)=>{required(t.title,2,`${label}标题`,target);required(t.instruction,2,`${label}描述`,target);const c=d.channels.find(c=>c.id===t.channel);if(!c)add(2,`${label}请选择协作空间`,target);if(!t.agents.length||t.agents.some(id=>!members(d,c).some(a=>a.id===id)))add(2,`${label}请选择有空间权限的可领取人员`,target);for(const [key,max] of [['title',256],['instruction',65536]])if(new TextEncoder().encode(t[key]).length>max)add(2,`${label}${key==='title'?'标题':'描述'}超过 ${max} 字节`,target);};
 d.tasks.forEach((t,i)=>checkTask(t,`任务 ${i+1}：`,t.id));
 for(const [i,e] of d.events.entries()) { const label=`事件 ${i+1}：`;if(!Number.isFinite(e.seconds)||e.seconds<0)add(2,label+'触发时间必须为非负数',e.id);
 if(e.type==='task_create')checkTask(e,label,e.id);
 if(e.type==='file_write'){if(!files.has(e.id))add(2,label+'请选择源文件',e.id);if(!d.channels.some(c=>c.id===e.channel))add(2,label+'请选择目标空间',e.id);if(!/^[A-Za-z0-9_-][A-Za-z0-9_.-]*$/.test(e.filename)||e.filename.includes('..')||['credentials.json','state.json','agent-keys.json','tools.sock'].includes(e.filename))add(2,label+'目标文件名不合法',e.id);}
 if(e.type==='world_call'){required(e.op,2,label+'操作名',e.id);try{const p=JSON.parse(e.params);if(!p||Array.isArray(p)||typeof p!=='object')throw Error();}catch{add(2,label+'参数必须是有效 JSON 对象',e.id);}}
 }
 for(const o of d.outputs){required(o.description,2,'交付要求',o.id);if(!d.channels.some(c=>c.id===o.channel))add(2,'交付要求请选择协作空间',o.id);}
 return errors;
}
export function serialize(d, files) {
 const names=(kind,ids)=>ids.map(id=>d[kind].find(x=>x.id===id)?.name??''); const channel=id=>d.channels.find(c=>c.id===id)?.name??'';
 const task=t=>({title:t.title,instruction:t.instruction,channel:channel(t.channel),eligible:names('agents',t.agents).map(n=>'agent:'+n)});
 const database=files.get('database');const sql=database?.name.toLowerCase().endsWith('.sql');
 const tables=Object.fromEntries(d.tables.split(',').map(t=>t.trim()).filter(Boolean).map(t=>[t,{read_by:d.groups.map(g=>'group:'+g.name)}]));
 const result = {schema_version:'2.0',id:'custom_scenario',version:'1.0.0',title:d.title,description:d.description,license:'LicenseRef-User-Provided',config:{briefing:d.briefing,groups:d.groups.map(g=>g.name),agents:d.agents.map(a=>({name:a.name,role:a.role,groups:names('groups',a.groups)})),channels:d.channels.map(c=>({name:c.name,groups:names('groups',c.groups),wake_mode:c.wake_mode})),world:{description:d.worldDescription,database:{[sql?'seed_sql':'db']:sql?'world/seed.sql':'world/data.sqlite',tables}},task_machine:{max_claims_per_turn:d.maxClaims},tasks:d.tasks.map(task),events:d.events.map(e=>({id:e.id,trigger:{type:'at',seconds:e.seconds},blocking:true,actions:[e.type==='file_write'?{type:e.type,src:`events/${e.id}.bin`,dst:`channels/${channel(e.channel)}/${e.filename}`}:e.type==='task_create'?{type:e.type,...task(e)}:{type:e.type,op:e.op,params:JSON.parse(e.params)}]}))},outputs:d.outputs.map(o=>({path:`channels/${channel(o.channel)}/output`,description:o.description}))};
 if(d.preset){result.id='openlibrary_custom';result.license=d.preset.license;result.config.world=structuredClone(d.preset.config.world);result.config.world.description=d.worldDescription;result.config.task_machine={...structuredClone(d.preset.config.task_machine),max_claims_per_turn:d.maxClaims};}
 if(d.schemaText?.trim())result.config.world.description += "\n\n数据结构说明：\n"+d.schemaText.trim();
 return result;
}
// ZIP STORE: UTF-8 names, CRC-32, no dependency or network request.
export function zip(entries) {
 const encoder=new TextEncoder(), chunks=[],central=[];let offset=0;
 const crc=bytes=>{let c=0xffffffff;for(const byte of bytes){c^=byte;for(let i=0;i<8;i++)c=(c>>>1)^((c&1)?0xedb88320:0);}return(c^0xffffffff)>>>0;};
 for(const [path,bytes] of entries){const name=encoder.encode(path),checksum=crc(bytes),h=new Uint8Array(30+name.length),v=new DataView(h.buffer);v.setUint32(0,0x04034b50,true);v.setUint16(4,20,true);v.setUint16(6,0x800,true);v.setUint32(14,checksum,true);v.setUint32(18,bytes.length,true);v.setUint32(22,bytes.length,true);v.setUint16(26,name.length,true);h.set(name,30);chunks.push(h,bytes);const ch=new Uint8Array(46+name.length),cv=new DataView(ch.buffer);cv.setUint32(0,0x02014b50,true);cv.setUint16(4,20,true);cv.setUint16(6,20,true);cv.setUint16(8,0x800,true);cv.setUint32(16,checksum,true);cv.setUint32(20,bytes.length,true);cv.setUint32(24,bytes.length,true);cv.setUint16(28,name.length,true);cv.setUint32(42,offset,true);ch.set(name,46);central.push(ch);offset+=h.length+bytes.length;}
 const end=new Uint8Array(22),ev=new DataView(end.buffer);ev.setUint32(0,0x06054b50,true);ev.setUint16(8,entries.length,true);ev.setUint16(10,entries.length,true);ev.setUint32(12,central.reduce((n,c)=>n+c.length,0),true);ev.setUint32(16,offset,true);return new Blob([...chunks,...central,end],{type:'application/zip'});
}
