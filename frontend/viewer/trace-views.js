/* Optional views over the same evidence. Neither view infers an agent hierarchy. */
(function(root){
'use strict';
const el=(tag,text,cls)=>{const n=document.createElement(tag);if(text!=null)n.textContent=String(text);if(cls)n.className=cls;return n;};
const elapsed=(a,b)=>b==null?'End time unknown':((b-a)/1000).toFixed(2)+'s';
function renderTiming(container,{items,links,origin,end,names,onSelect,onLinkSelect}){
 container.replaceChildren();const calls=items.filter(i=>i.track==='execution'&&!i.terminal),agent=i=>i.agentId||i.e.agent_id,agents=[...new Set(calls.map(agent))];
 if(!calls.length){container.append(el('p','没有执行记录'));return;}
 const width=Math.max(1000,container.clientWidth||1000),left=150,span=Math.max(1,end-origin),x=t=>left+(t-origin)/span*(width-left-30),y=id=>65+agents.indexOf(id)*92;
 const ns='http://www.w3.org/2000/svg',s=(tag,attrs={},text)=>{const n=document.createElementNS(ns,tag);for(const[k,v]of Object.entries(attrs))n.setAttribute(k,v);if(text!==undefined)n.textContent=text;return n;};
 const svg=s('svg',{width,height:100+agents.length*92,viewBox:'0 0 '+width+' '+(100+agents.length*92),role:'group','aria-label':'按真实时间比例展示的 Agent 执行时段'}),colors=['#4778d8','#18a993','#a665df','#e18a45'];
 for(let n=0;n<=6;n++){const t=origin+span*n/6,px=x(t);svg.append(s('line',{x1:px,x2:px,y1:42,y2:80+agents.length*92,stroke:'#e8e8e5','stroke-dasharray':'3 5'}),s('text',{x:px,y:24,'text-anchor':'middle',fill:'#969994','font-size':12},span<120000?((t-origin)/1000).toFixed(1)+'s':((t-origin)/60000).toFixed(1)+'m'));}
 agents.forEach((id,n)=>svg.append(s('text',{x:18,y:y(id)+22,fill:'#353a35','font-size':14},names[id]||id)));
 for(const c of calls){const px=x(c.start),known=Number.isFinite(c.stop),w=known?Math.max(3,x(c.stop)-px):6,py=y(agent(c)),color=c.error?'#bd654f':colors[agents.indexOf(agent(c))%colors.length],label=(names[agent(c)]||agent(c))+' · '+elapsed(c.start,c.stop)+' · '+(c.tools?.length||0)+' 次工具';const g=s('g',{role:'button',tabindex:0,'aria-label':label,style:'cursor:pointer'});g.append(s('rect',{x:px,y:py,width:w,height:36,rx:Math.min(9,w/2),fill:color+'20',stroke:color,'stroke-width':1.4}),s('title',{},label));if(w>75)g.append(s('text',{x:px+10,y:py+23,fill:color,'font-size':12},elapsed(c.start,c.stop)));g.addEventListener('click',()=>onSelect(c));g.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();onSelect(c);}});svg.append(g);}
 const scroll=el('div',null,'metro-scroll');scroll.append(svg);container.append(scroll);
}

function metroMeaning(item){
 if(item.track==='execution')return item.terminal?null:'Run start';
 if(item.message)return'Send message';
 if(item.track!=='action')return null;
 if(item.e.type==='resource.service_called')return String(item.e.data?.action||item.e.data?.operation||item.e.data?.name||'World query');
 const input=item.input||{},command=String(input.command||''),rawPath=input.path||input.file_path||input.filePath||input.target||'',name=String(rawPath).split('/').pop();
 if(item.cat==='file_read'){
  if(/^\s*sqlite3\b/i.test(command))return'Query data';
  const simple=command.match(/^\s*(?:cat|head|tail|stat)\s+(?:-[\w]+\s+)?([^\s;&|<>]+)\s*$/);
  return'Read '+(name||simple?.[1]?.split('/').pop()||'file');
 }
 if(item.cat==='file_write')return'Write '+(name||'file');
 if(item.cat==='file_delete')return'Delete '+(name||'file');
 if(item.cat==='file_list')return/^\s*(rg|grep)\b/.test(command)?'Search files':'List files';
 if(item.cat==='agent_delegate')return'Delegate task';
 if(item.cat==='wait')return'Wait';
 const purpose=input.description||input.title||input.objective;
 return typeof purpose==='string'&&purpose.trim()?purpose.trim():null;
}
function renderMetro(container,{items,links,files,names,origin,selectedItems=[],onSelect,onGroupSelect,onLinkSelect,onFileSelect}){
 container.replaceChildren();const header=el('div',null,'alternate-head');header.append(el('strong','Agent metro map'),el('span','Stations follow recorded actions; repeated names within one invocation are grouped. Select a station for its calls.'));container.append(header);
 const activeAgents=new Set(items.filter(i=>i.track==='execution'&&!i.terminal).map(i=>i.agentId||i.e.agent_id));
 const meanings=new Map(),members=new Map(),groups=new Map(),records=[];
 const groupLabels={file_read:'Read/query',file_list:'List/search',file_write:'Write/edit',file_delete:'Delete',agent_delegate:'Delegate',wait:'Wait'};
 for(const i of items.slice().sort((a,b)=>a.start-b.start)){
  if(!activeAgents.has(i.agentId||i.e.agent_id))continue;
  if(i.track==='action'){
   if(!groupLabels[i.cat])continue;
   const key=JSON.stringify([i.e.run_id,i.e.invocation_id||i.e.event_id,i.agentId||i.e.agent_id,i.cat,metroMeaning(i)]);
   const first=groups.get(key);if(first){members.get(first).push(i);continue;}
   groups.set(key,i);members.set(i,[i]);records.push(i);
  }else if(i.track==='execution'&&!i.terminal||i.message){members.set(i,[i]);records.push(i);}
 }
 for(const i of records){const stationItems=members.get(i),count=stationItems.length,specific=stationItems.map(metroMeaning),shared=specific[0]&&specific.every(label=>label===specific[0]);meanings.set(i,count>1?(shared?specific[0]:groupLabels[i.cat])+' ×'+count:metroMeaning(i));}
 if(!records.length){container.append(el('p','No meaningful stations match the current filters.','alternate-empty'));return;}
 const key=i=>i.agentId||i.e.agent_id||(i.message?'human':'system');
 const rows=[...new Set(records.map(key))],colors=['#4778d8','#a665df','#18a993','#e18a45','#d959a0','#6969ce','#2e9ac8'];
 const byRow=new Map(rows.map((id,n)=>[id,{y:95+n*104,color:colors[n%colors.length],items:[]}])) ,anchors=new Map(),messageAnchors=new Map(),entryAnchors=new Map(),stationIds=new Map();
 const spacing=135;records.forEach((item,n)=>{const x=188+n*spacing,row=byRow.get(key(item)),point={x,y:row.y,item};stationIds.set(item,n);row.items.push(point);for(const member of members.get(item))anchors.set(member,point);if(item.message)messageAnchors.set(item.message.key,point);if(item.track==='execution')entryAnchors.set(JSON.stringify([item.e.run_id,item.e.invocation_id]),point);});
 const fileEntries=(files||[]).filter(f=>f.operations?.some(op=>anchors.has(op)));
 const width=Math.max(900,260+records.length*spacing),height=155+rows.length*104+(fileEntries.length?fileEntries.length*62+30:0),ns='http://www.w3.org/2000/svg';
 const svg=document.createElementNS(ns,'svg');for(const [k,v]of Object.entries({width,height,viewBox:`0 0 ${width} ${height}`,role:'group','aria-label':'Agent tool and message metro map','class':'metro-svg'}))svg.setAttribute(k,v);
 const s=(tag,attrs={},text)=>{const n=document.createElementNS(ns,tag);for(const [k,v]of Object.entries(attrs))n.setAttribute(k,v);if(text!=null)n.textContent=String(text);return n;};
 function activate(node,label,callback){node.setAttribute('role','button');node.setAttribute('tabindex','0');node.setAttribute('aria-label',label);node.addEventListener('click',callback);node.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();callback();}});}
 const grid=s('g',{'class':'metro-grid'}),routes=s('g',{'class':'metro-routes'}),bridges=s('g',{'class':'metro-bridges'}),stations=s('g',{'class':'metro-stations'}),labels=s('g',{'class':'metro-labels'});svg.append(grid,routes,bridges,stations,labels);
 let selectedStationId=null;
 function syncHighlights(ids){const selected=new Set((ids||[]).map(String));for(const line of svg.querySelectorAll('[data-from-station],[data-to-station],[data-station-id]')){const active=[line.getAttribute('data-from-station'),line.getAttribute('data-to-station'),line.getAttribute('data-station-id')].some(id=>id!==null&&selected.has(id));line.setAttribute('data-active',String(active));}}
 for(const [n,id]of rows.entries()){const row=byRow.get(id),{y,color}=row;grid.append(s('line',{x1:162,x2:width-28,y1:y,y2:y,'class':'metro-gridline'}));
  const toolCount=items.filter(i=>i.track==='action'&&(i.agentId||i.e.agent_id)===id).length;
  labels.append(s('rect',{x:18,y:y-24,width:130,height:48,rx:11,'class':'metro-agent-tile'}),s('rect',{x:18,y:y-24,width:5,height:48,rx:2,fill:color}),s('text',{x:36,y:y-2,'class':'metro-agent-name'},names[id]||id),s('text',{x:36,y:y+15,'class':'metro-agent-count'},toolCount+' tool calls'));
  for(let j=1;j<row.items.length;j++){const before=row.items[j-1],after=row.items[j];routes.append(s('path',{d:`M ${before.x} ${y} L ${after.x} ${y}`,stroke:color,'class':'metro-route','data-from-station':stationIds.get(before.item),'data-to-station':stationIds.get(after.item),style:'color:'+color}));}
  for(const {item,x}of row.items){const isTool=item.track==='action',isMessage=!!item.message,label=meanings.get(item),examples=members.get(item).map(metroMeaning).filter(Boolean),summary=(names[id]||id)+' · '+label+' · T+'+((item.start-origin)/1000).toFixed(3)+'s'+(examples.length>1?' · '+examples.join('; '):'');
   const stationItems=members.get(item),isSelected=stationItems.length===selectedItems.length&&stationItems.every(record=>selectedItems.includes(record));
   const stationId=stationIds.get(item);if(isSelected)selectedStationId=stationId;
   const g=s('g',{'class':'metro-station','data-station-id':stationId,'data-selected':String(isSelected),'aria-pressed':String(isSelected),style:'color:'+color});g.append(s('circle',{cx:x,cy:y,r:isTool?8:10,stroke:color,fill:isMessage?color:'#fff','stroke-width':3}),s('circle',{cx:x,cy:y,r:3,'class':'metro-station-core'}),s('text',{x,y:y-18,'text-anchor':'middle','class':'metro-station-label'},[...label].slice(0,17).join('')));g.append(s('title',{},summary));activate(g,summary,()=>{const select=g.getAttribute('data-selected')!=='true';for(const station of stations.querySelectorAll('.metro-station')){station.setAttribute('data-selected','false');station.setAttribute('aria-pressed','false');}g.setAttribute('data-selected',String(select));g.setAttribute('aria-pressed',String(select));syncHighlights(select?[stationId]:[]);stationItems.length>1?onGroupSelect(stationItems,label):onSelect(item);});g.addEventListener('pointerenter',()=>syncHighlights([stationId]));g.addEventListener('pointerleave',()=>syncHighlights(selectedStationId===null?[]:[selectedStationId]));stations.append(g);
  }
 }
 const xAt=t=>{if(!Number.isFinite(t))return null;let lo=0,hi=records.length-1;if(t<=records[0].start)return 188;if(t>=records[hi].start)return 188+hi*spacing;while(hi-lo>1){const mid=(lo+hi)>>1;if(records[mid].start<=t)lo=mid;else hi=mid;}return 188+(lo+(t-records[lo].start)/(records[hi].start-records[lo].start||1))*spacing;};
 const seen=new Set();for(const link of links||[]){if(!link.source_agent_id||!link.target_agent_id||link.source_agent_id===link.target_agent_id)continue;const a=messageAnchors.get(link.message_key),entry=entryAnchors.get(JSON.stringify([link.target_run_id,link.target_invocation_id]));if(!a||!entry||seen.has(link.link_id))continue;seen.add(link.link_id);
  const b={x:entry.x,y:entry.y};
  const mid=(a.x+b.x)/2,d=`M ${a.x} ${a.y} C ${mid} ${a.y}, ${mid} ${b.y}, ${b.x} ${b.y}`,label='Message entered '+(names[link.target_agent_id]||link.target_agent_id||'recipient agent')+' run context';
  const fromId=stationIds.get(a.item),toId=stationIds.get(entry.item),relation={'data-from-station':fromId,'data-to-station':toId};
  const selectLink=()=>{for(const station of stations.querySelectorAll('.metro-station')){const selected=[fromId,toId].includes(Number(station.getAttribute('data-station-id')));station.setAttribute('data-selected',String(selected));station.setAttribute('aria-pressed',String(selected));}syncHighlights([fromId,toId]);onLinkSelect(link);};
  const pulse=s('circle',{cx:0,cy:0,r:3.5,'class':'metro-context-current',...relation});pulse.append(s('animateMotion',{path:d,dur:'5s',repeatCount:'indefinite'}));activate(pulse,label,selectLink);
  bridges.append(s('path',{d,'class':'metro-context-base',...relation}),s('circle',{cx:b.x,cy:b.y,r:6,'class':'metro-interchange',...relation}));const hit=s('path',{d,'class':'metro-link-hit'});activate(hit,label,selectLink);bridges.append(hit,pulse);
 }
 for(const [index,file]of fileEntries.entries()){const y=120+rows.length*104+index*62,points=file.operations.map(op=>anchors.get(op)).filter(Boolean),x=points.reduce((sum,p)=>sum+p.x,0)/points.length,title=file.path.split('/').pop();
  for(const op of file.operations){const p=anchors.get(op);if(!p)continue;const read=op.cat==='file_read',d=read?`M ${x} ${y} C ${x} ${y-24}, ${p.x} ${y-24}, ${p.x} ${p.y}`:`M ${p.x} ${p.y} C ${p.x} ${y-24}, ${x} ${y-24}, ${x} ${y}`,relation={'data-station-id':stationIds.get(p.item)},label=TraceModel.fileOperationLabel(op)+' · '+file.path;
const line=s('path',{d,'class':'metro-file-link',...relation}),hit=s('path',{d,'class':'metro-link-hit'});activate(hit,label,()=>{syncHighlights([stationIds.get(p.item)]);onFileSelect(file,[op]);});bridges.append(line,hit);
if(!op.error&&op.end){const pulse=s('circle',{r:3,'class':'file-current',...relation});pulse.append(s('animateMotion',{path:d,dur:'4s',repeatCount:'indefinite'}));bridges.append(pulse);}
const tag=s('text',{x:p.x+10,y:p.y+32,'class':'file-op-label',...relation},TraceModel.fileOperationLabel(op));bridges.append(tag);
}
  const hub=s('g',{'class':'metro-file-hub'});hub.append(s('rect',{x:x-70,y:y-18,width:140,height:36,rx:9}),s('text',{x,y:y+5,'text-anchor':'middle'},title));activate(hub,'File '+file.path,()=>{syncHighlights(points.map(p=>stationIds.get(p.item)));onFileSelect(file,file.operations);});stations.append(hub);
 }
 syncHighlights(selectedStationId===null?[]:[selectedStationId]);
 const scroll=el('div',null,'metro-scroll');scroll.append(svg);container.append(scroll);
}
root.TraceViews={renderTiming,renderMetro};if(typeof module!=='undefined')module.exports=root.TraceViews;
})(typeof globalThis!=='undefined'?globalThis:this);

