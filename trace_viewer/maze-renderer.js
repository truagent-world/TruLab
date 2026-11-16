/* Unified SVG rendering. Detour geometry and progressive path reveal adapted from
 * dsh-maze maze-upload.html (MIT; vendor/DSH-MAZE-LICENSE). */
(function(root){
'use strict';const ns='http://www.w3.org/2000/svg';let scene=null;
function el(tag,attrs={},text){const n=document.createElementNS(ns,tag);for(const[k,v]of Object.entries(attrs))n.setAttribute(k,v);if(text!=null)n.textContent=text;return n}
function failureChains(items){const sorted=items.slice().sort((a,b)=>a.start-b.start);const records=sorted.map(i=>({name:i.e.data?.name||'tool',args:JSON.stringify(i.input||{}),v:i.error?'error':i.stop!==null?'ok':'unknown',s:i.start/1000,e:(i.stop??i.start)/1000}));return MazeCore.analyzeFailureChains(records).map(c=>({...c,item:sorted[c.i],next:sorted[c.i+1]||null,successful:sorted.slice(c.i+1).find(i=>!i.error&&i.stop!==null)||null}))}
function render(o){const {container,items,expanded,origin,end,names,channelNames,onSelect,onMessage,onExpand,onGroup,showSystem}=o;const width=Math.max(container.clientWidth,480),left=156,right=width-20,span=end-origin||1;const x=t=>left+Math.max(0,Math.min(1,(t-origin)/span))*(right-left);const anchors=new Map(),hitTargets=[];const svg=el('svg',{width,role:'group','aria-label':'多 Agent 执行路径与失败分支'});svg.classList.add('maze-svg');const grid=el('g'),paths=el('g'),nodes=el('g');svg.append(grid,paths,nodes);let y=44;const animation=[],cursor=el('line',{x1:left,x2:left,y1:44,y2:44,stroke:'#d56f66','stroke-width':1});
 const rowKey=i=>i.rowGroup||i.agentId||i.e.agent_id||(i.track==='message'?'human':'system');const keys=[...new Set(items.map(rowKey))].filter(k=>k!=='system'||showSystem).sort((a,b)=>({human:0,external:1,system:3}[a]??2)-({human:0,external:1,system:3}[b]??2));
 function path(d,opts,start,stop){const p=el('path',{d,fill:'none',...opts});paths.append(p);animation.push({node:p,start,stop,kind:'path',dash:opts['stroke-dasharray']||''});return p}
 function activate(node,label,callback){node.setAttribute('role','button');node.setAttribute('tabindex','0');node.setAttribute('aria-label',label);node.style.cursor='pointer';node.addEventListener('click',callback);node.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();callback()}})}
 function capsule(item,cy,h=18,forcedColor){const cat=TraceModel.categories[item.cat]||TraceModel.categories.other;const start=x(item.start),stop=x(item.stop??end);const w=Math.max(stop-start,14);const r=el('rect',{x:start,y:cy-h/2,width:w,height:h,rx:h/2,fill:forcedColor||cat.color,opacity:.8});r.classList.add('maze-node');if(item.statuses?.some(s=>s.tone==='warning'||s.tone==='error')){r.setAttribute('stroke',item.error?'#b95b56':'#c38a23');r.setAttribute('stroke-width','1.5');}const label=item.label+' · '+((item.stop??end)-item.start)/1000+'s'+(item.statuses?.length?' · '+item.statuses.map(s=>s.label).join(' / '):item.error?' · 失败':'');const hitWidth=Math.max(w,28),hitX=start-(hitWidth-w)/2,hitHeight=Math.max(26,h+14);
 const hit=el('rect',{x:hitX,y:cy-hitHeight/2,width:hitWidth,height:hitHeight,fill:'transparent','class':'timeline-hit'});
 hitTargets.push({item,x:hitX,width:hitWidth,cy});
 activate(hit,label,()=>{const nearby=hitTargets.filter(t=>t.cy===cy&&t.x<hitX+hitWidth&&t.x+t.width>hitX).map(t=>t.item).sort((a,b)=>a.start-b.start);if(nearby.length>1)onGroup(nearby);else onSelect(item)});
 nodes.append(hit);r.append(el('title',{},label));nodes.append(r,hit);animation.push({node:r,start:item.start,stop:item.stop??end,kind:'bar',full:w});return r}
 function pointGroup(list,cy){const groups=[];for(const i of list.slice().sort((a,b)=>a.start-b.start)){const last=groups.at(-1);if(last&&x(i.start)-x(last[0].start)<20)last.push(i);else groups.push([i])}for(const group of groups){const first=group[0],r=el('rect',{x:x(first.start)-6,y:cy-11,width:group.length>1?28:14,height:22,rx:5,fill:first.cat==='message_send'?'#439e84':'#b3aa99'});r.dataset.eventIds=JSON.stringify(group.map(i=>i.e.event_id));for(const i of group)if(i.message)anchors.set('msg:'+i.message.key,{x:x(first.start)+(group.length>1?6:0),y:cy,label:i.label+' · '+i.message.status});const hit=el('rect',{x:x(first.start)-12,y:cy-19,width:group.length>1?40:30,height:38,fill:'transparent','class':'timeline-hit'});
 activate(hit,group.length>1?group.length+' 次交互':first.label,()=>group.length>1?onGroup(group):onSelect(first));nodes.append(hit);nodes.append(r,hit);if(group.length>1)nodes.append(el('text',{x:x(first.start)+6,y:cy+4,'text-anchor':'middle',fill:'#37352f','font-size':14},group.length));animation.push({node:r,start:first.start,stop:first.start,kind:'point'})}}
 for(const key of keys){const group=items.filter(i=>rowKey(i)===key),calls=group.filter(i=>i.track==='execution'&&!i.terminal),opened=calls.filter(i=>expanded.has(JSON.stringify([i.e.run_id,i.e.invocation_id])));const top=y;const mainY=y+46;const baseHeight=Math.max(138,82+Math.ceil(calls.length/3)*44);const height=key==='human'||key==='external'||key==='system'?78:baseHeight+opened.length*160;y+=height;grid.append(el('line',{x1:0,x2:width,y1:y,y2:y,stroke:'#eae9e5'}));nodes.append(el('text',{x:18,y:top+31,fill:'#37352f','font-size':13,'font-weight':600},({human:'用户交互',external:'外部消息',system:'系统变更'}[key]||names[key]||key)));
 if(!calls.length){pointGroup(group,mainY);continue}nodes.append(el('text',{x:18,y:top+49,fill:'#57534e','font-size':11},calls.length+' 次执行'));
 calls.forEach((call,index)=>{const isOpen=expanded.has(JSON.stringify([call.e.run_id,call.e.invocation_id])),cx=12+(index%3)*46,cy=top+62+Math.floor(index/3)*44;
 const control=el('g',{'class':'round-selector','aria-expanded':String(isOpen)});
 control.append(el('rect',{x:cx,y:cy,width:42,height:38,rx:6,fill:isOpen?'#eee8f5':'#fff',stroke:isOpen?'#a391b7':'#dedbd5','stroke-width':1}));
 control.append(el('text',{x:cx+21,y:cy+25,'text-anchor':'middle',fill:isOpen?'#73518e':'#716e67','font-size':11,'font-weight':isOpen?600:500},(index+1)+(isOpen?' ▾':' ▸')));
 activate(control,(isOpen?'收起':'展开')+(names[key]||key)+' 第'+(index+1)+'次执行内步骤',()=>onExpand(call));nodes.append(control);const r=capsule(call,mainY,28,'#a9a296');anchors.set('inv:'+JSON.stringify([call.e.run_id,call.e.invocation_id]),{start:{x:x(call.start),y:mainY},end:{x:x(call.stop??call.start),y:mainY},label:(names[key]||key)+' · 执行 '+(index+1)});r.dataset.invocation=call.e.invocation_id;r.dataset.run=call.e.run_id;if(x(call.stop??end)-x(call.start)>55)nodes.append(el('text',{x:x(call.start)+7,y:mainY+4,fill:'#37352f','font-size':14},'第 '+(index+1)+' 次'));
 const failures=(call.tools||[]).filter(t=>t.error);if(failures.length){const badge=el('text',{x:x(call.start)+5,y:mainY-15,fill:'#c16660','font-size':10},'✗ '+failures.length);activate(badge,(names[key]||key)+' 本次执行 '+failures.length+' 次工具失败，展开查看',()=>{if(!expanded.has(JSON.stringify([call.e.run_id,call.e.invocation_id])))onExpand(call);onSelect(failures[0])});nodes.append(badge);animation.push({node:badge,start:failures[0].start,stop:failures[0].start,kind:'point'})}
 if(call.running){const dot=el('circle',{cx:x(call.start)+6,cy:mainY,r:3,fill:'#f04444'});nodes.append(dot)}});
 for(const [index,call]of opened.entries()){const cy=top+baseHeight+23+index*160;const modelY=cy-15,actionY=cy+24,detourY=cy+64;const tools=call.tools||[],models=call.nativeSteps||[];nodes.append(el('text',{x:18,y:cy,fill:'#57534e','font-size':10},'第 '+(calls.indexOf(call)+1)+' 次执行细节'));nodes.append(el('text',{x:left+6,y:modelY-9,fill:'#57534e','font-size':9},'模型响应'));for(const m of models)capsule(m,modelY,9,'#b6a6d0');const successful=tools.filter(t=>!t.error);let previous=null;for(const tool of successful){if(previous&&previous.stop!==null&&previous.stop<=tool.start)path(`M ${x(previous.stop)} ${actionY} L ${x(tool.start)} ${actionY}`,{stroke:'#82939f','stroke-width':2.3,'stroke-linecap':'round'},previous.stop,tool.start);capsule(tool,actionY,17);previous=tool}
 const failures=failureChains(tools);for(const failure of failures){const f=failure.item;const prev=tools.filter(t=>!t.error&&(t.stop??t.start)<=f.start).at(-1);const attach=prev?.stop??f.start;const ax=x(attach),ex=x(f.start),bx=x(f.stop??f.start);const bend=Math.max(8,Math.min(36,Math.abs(ex-ax)/2+10));const out=path(`M ${ax} ${actionY} C ${ax+bend} ${actionY}, ${ex-bend} ${detourY}, ${ex} ${detourY}`,{stroke:'#cb6964','stroke-width':1.5,'stroke-dasharray':'5 4'},attach,f.start);activate(out,'查看失败分支：'+f.label,()=>onSelect(f));capsule(f,detourY,17,'#cb6964');nodes.append(el('text',{x:ex,y:detourY+20,fill:'#bb625c','font-size':10},'✗ '+f.label.slice(0,22)));
 if(failure.successful){const target=failure.successful,tx=x(target.start),bend2=Math.max(8,Math.min(30,Math.abs(tx-bx)/2+6));const back=path(`M ${bx} ${detourY} C ${bx+bend2} ${detourY}, ${tx-bend2} ${actionY}, ${tx} ${actionY}`,{stroke:'#9ca8ae','stroke-width':1.2,'stroke-dasharray':'2 4'},f.stop??f.start,target.start);const modes={identical:'同工具，相似参数',strategy:'同工具，参数变化',switch:'切换工具',none:'没有后续调用'};activate(back,'后续执行恢复成功：'+modes[failure.mode]+'；不代表原问题已解决',()=>onSelect({...f,label:'失败后的推进',notes:[modes[failure.mode],'后续首次成功调用：'+target.label,'回线只表示执行回到成功路径，不证明失败任务得到解决。'],output:{failure:f.output,next_success:target.output},events:[...f.events,...target.events]}))}}
 }
 pointGroup(group.filter(i=>i.terminal||i.track==='message'||i.track==='state'),mainY+29);
 }
 svg.setAttribute('height',y);const tickCount=Math.max(8,Math.floor((right-left)/100));for(let i=0;i<=tickCount;i++){const xx=left+(right-left)*i/tickCount;grid.append(el('line',{x1:xx,x2:xx,y1:0,y2:y,stroke:'#f0efec'}));nodes.append(el('text',{x:xx,y:21,fill:'#57534e','font-size':10,'text-anchor':i===tickCount?'end':'start'},((end-origin)/1000*i/tickCount).toFixed(tickCount>100?1:0)+'s'))}grid.append(el('line',{x1:left,x2:left,y1:0,y2:y,stroke:'#e9e8e4'}));cursor.setAttribute('y2',y);svg.append(cursor);container.replaceChildren(svg);scene={svg,x,origin,end,cursor,animation,anchors};return scene;
}
function seek(t,replay){if(!scene)return;scene.cursor.style.display=replay?'':'none';scene.cursor.setAttribute('x1',scene.x(t));scene.cursor.setAttribute('x2',scene.x(t));for(const a of scene.animation){const p=Math.max(0,Math.min(1,MazeCore.progress(t,a.start,a.stop)));if(!replay){a.node.style.opacity='';if(a.kind==='path'){a.node.setAttribute('stroke-dasharray',a.dash);a.node.setAttribute('stroke-dashoffset','0')}else if(a.kind==='bar')a.node.setAttribute('width',a.full);continue}a.node.style.opacity=t<a.start?'0.12':'1';if(a.kind==='bar')a.node.setAttribute('width',t<a.start?a.full:Math.max(2,a.full*p));if(a.kind==='path'){const len=a.node.getTotalLength();a.node.setAttribute('stroke-dasharray',p>=1?a.dash:String(len));a.node.setAttribute('stroke-dashoffset',p>=1?'0':String(len*(1-p)))}}}

function drawLinks(links,onSelect){
 if(!scene)return{hidden:links.length};
 const {svg,anchors}=scene;svg.querySelector('.message-connections')?.remove();
 for(const n of svg.querySelectorAll('.maze-node'))n.style.opacity='';
 if(!links.length)return{hidden:0};
 const layer=el('g',{'class':'message-connections'}),defs=el('defs');
 const marker=el('marker',{id:'message-arrow',viewBox:'0 0 10 10',refX:9,refY:5,markerWidth:6,markerHeight:6,orient:'auto-start-reverse'});
 marker.append(el('path',{d:'M 0 0 L 10 5 L 0 10 z',fill:'#75609f'}));defs.append(marker);layer.append(defs);
 const seen=new Set(),labeled=new Set();let hidden=0;
 function labelAt(a,key,below=false){if(!a||labeled.has(key)||!a.label)return;labeled.add(key);const at=a.end||a;const text=el('text',{x:Math.max(160,Math.min(Number(svg.getAttribute('width'))-12,at.x)),y:at.y+(below?18:-15),'text-anchor':at.x>Number(svg.getAttribute('width'))*.7?'end':'start',fill:'#5e477e','font-size':11,'font-weight':600,'paint-order':'stroke',stroke:'white','stroke-width':4},a.label);layer.append(text);}

 function connect(a,b,key,label,link){
  if(!a||!b||seen.has(key))return;seen.add(key);
  const x1=a.x,y1=a.y,x2=b.x,y2=b.y,bend=Math.max(18,Math.min(100,Math.abs(x2-x1)*.4));
  const d='M '+x1+' '+y1+' C '+(x1+bend)+' '+y1+', '+(x2-bend)+' '+y2+', '+x2+' '+y2;
  const p=el('path',{d,fill:'none',stroke:'#75609f','stroke-width':1.7,'marker-end':'url(#message-arrow)','class':'message-link','data-message-id':link.message_id});
  p.append(el('title',{},label));layer.append(p);
  const hit=el('path',{d,fill:'none',stroke:'transparent','stroke-width':12,role:'button',tabindex:0,'aria-label':label,'class':'message-link-hit'});
  hit.addEventListener('click',()=>onSelect(link));hit.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();onSelect(link);}});
  layer.append(hit);
 }
 for(const l of links){
  const source=anchors.get('inv:'+JSON.stringify([l.source_run_id,l.source_invocation_id]));
  const message=anchors.get('msg:'+l.message_key);
  const target=anchors.get('inv:'+JSON.stringify([l.target_run_id,l.target_invocation_id]));
  if(!message||!target||l.source_invocation_id&&!source)hidden++;
  labelAt(source,'inv:'+l.source_run_id+':'+l.source_invocation_id);labelAt(message,'msg:'+l.message_key,true);labelAt(target,'inv:'+l.target_run_id+':'+l.target_invocation_id);
  if(source&&message)connect(source.end,message,'source:'+l.message_key,'产生此消息（送达时间见消息节点）',l);
  if(message&&target)connect(message,target.start,l.link_id,'消息进入接收执行的上下文'+(l.partial?'（部分内容）':''),l);
 }
 svg.append(layer);return{hidden};
}

root.MazeTimeline={render,seek,failureChains,drawLinks};if(typeof module!=='undefined')module.exports=root.MazeTimeline;
})(typeof globalThis!=='undefined'?globalThis:this);
