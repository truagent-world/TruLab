/* Time-aligned, readable record cards. Failure grouping uses the MIT-licensed dsh-maze core. */
(function(root){
'use strict';const ns='http://www.w3.org/2000/svg';let scene=null;
function el(tag,attrs={},text){const n=document.createElementNS(ns,tag);for(const[k,v]of Object.entries(attrs))n.setAttribute(k,v);if(text!=null)n.textContent=text;return n;}
function failureChains(items){const sorted=items.slice().sort((a,b)=>a.start-b.start);const records=sorted.map(i=>({name:i.e.data?.name||'tool',args:JSON.stringify(i.input||{}),v:i.error?'error':i.stop!==null?'ok':'unknown',s:i.start/1000,e:(i.stop??i.start)/1000}));return MazeCore.analyzeFailureChains(records).map(c=>({...c,item:sorted[c.i],next:sorted[c.i+1]||null,successful:sorted.slice(c.i+1).find(i=>!i.error&&i.stop!==null)||null}));}
// Compress only intervals without any recorded event or active execution. Raw times stay intact.
function timeScale(items,origin,end,compact){
 const intervals=items.map(i=>[Math.max(origin,i.start),Math.min(end,i.stop??(i.track==='execution'?end:i.start))]).filter(([a,b])=>Number.isFinite(a)&&b>=a).sort((a,b)=>a[0]-b[0]);
 const gaps=[];let cursor=origin;
 for(const [a,b]of [...intervals,[end,end]]){if(compact&&a-cursor>90000)gaps.push({start:cursor,end:a,duration:a-cursor,shown:45000});cursor=Math.max(cursor,b);}
 const project=t=>t-origin-gaps.reduce((n,g)=>n+Math.max(0,Math.min(t,g.end)-g.start)*(1-g.shown/g.duration),0);
 const span=Math.max(1,project(end));
 function at(fraction){const goal=span*fraction;let lo=origin,hi=end;for(let n=0;n<48;n++){const mid=(lo+hi)/2;if(project(mid)<goal)lo=mid;else hi=mid;}return(lo+hi)/2;}
 return{gaps,span,fraction:t=>Math.max(0,Math.min(1,project(t)/span)),at};
}

// Preserve chronological alignment while reserving readable space in each visible lane.
function timelineAxis(items,timeItems,expanded,origin,end,compact,viewport,zoom=1,revealed=[]){
 const row=i=>i.rowGroup||i.agentId||i.e.agent_id||(i.message?'human':'system');
 const key=i=>JSON.stringify([i.e.run_id,i.e.invocation_id]);
 const calls=items.filter(i=>i.track==='execution'&&!i.terminal),callKeys=new Set(calls.map(key));
 const callRows=new Set(calls.map(row));
 const visible=items.filter(i=>['action','model'].includes(i.track)?expanded.has(key(i))||!callKeys.has(key(i)):i.message||i.track==='execution'&&!i.terminal||i.track==='state'&&!callRows.has(row(i))||row(i)==='system'||revealed.includes(i));
 const lane=i=>JSON.stringify([row(i),['action','model'].includes(i.track)?'steps:'+key(i):'main']);
 const base=timeScale(timeItems,origin,end,compact),baseWidth=Math.max(viewport-226,base.span/1000*.4);
 const atTime=new Map();for(const i of visible){if(!atTime.has(i.start))atTime.set(i.start,[]);atTime.get(i.start).push(i);}
 const times=[...new Set([origin,end,...visible.flatMap(i=>[i.start,i.stop??i.start]),...base.gaps.flatMap(g=>[g.start,g.end])])].filter(t=>Number.isFinite(t)&&t>=origin&&t<=end).sort((a,b)=>a-b);
 const positions=[],lastLane=new Map();let previous=origin,position=0;
 for(const t of times){
  position+=(base.fraction(t)-base.fraction(previous))*baseWidth;
  const records=atTime.get(t)||[],lanes=new Set(records.map(lane));
  for(const l of lanes)if(lastLane.has(l))position=Math.max(position,lastLane.get(l)+144);
  positions.push(position*zoom);for(const l of lanes)lastLane.set(l,position);previous=t;
 }
 const span=Math.max(1,positions.at(-1));
 function interpolate(value,from,to){let lo=0,hi=from.length-1;if(value<=from[0])return to[0];if(value>=from[hi])return to[hi];while(hi-lo>1){const mid=(lo+hi)>>1;if(from[mid]<=value)lo=mid;else hi=mid;}return to[lo]+(value-from[lo])/(from[hi]-from[lo])*(to[hi]-to[lo]);}
 return{width:Math.ceil(106+span+120),span,gaps:base.gaps,visible,fraction:t=>interpolate(t,times,positions)/span,at:f=>interpolate(Math.max(0,Math.min(1,f))*span,positions,times)};
}

function lines(text,width,count=2){
 const chars=[...String(text||'')],out=[];let line='',used=0;
 for(let n=0;n<chars.length;n++){const c=chars[n],size=/[^\x00-\xff]/.test(c)?14:7.5;
  if(used+size>width){out.push(line.trim());line='';used=0;if(out.length===count){out[count-1]=out[count-1].slice(0,-1)+'…';return out;}}
  line+=c;used+=size;
 }if(line)out.push(line.trim());return out;
}

// One compact timeline: keep overview-sized nodes and grow spacing, never shrink text.
function render(o){
 const {container,items,origin,end,names,onSelect,onGroup}=o,expanded=o.expanded||new Set();
 const scale=timelineAxis(items,o.timeItems||items,expanded,origin,end,o.compact,o.viewportWidth||container.clientWidth,o.zoom||1,o.revealed||[]),left=106,width=scale.width;
 container.style.width=width+'px';const x=t=>left+scale.fraction(t)*scale.span;
 const row=i=>i.rowGroup||i.agentId||i.e.agent_id||(i.message?'human':'system'),inv=i=>JSON.stringify([i.e.run_id,i.e.invocation_id]);
 const rows=[...new Set(scale.visible.map(row))].sort((a,b)=>({human:0,external:1,'system-message':3,system:4}[a]??2)-({human:0,external:1,'system-message':3,system:4}[b]??2));
 const files=(o.files||[]).map(file=>({file,operations:file.operations.filter(i=>items.includes(i))})).filter(entry=>entry.operations.length);
 if(files.length){const n=rows.findIndex(k=>k==='system-message'||k==='system');rows.splice(n<0?rows.length:n,0,'file-object');}
 const svg=el('svg',{width,role:'group','aria-label':'Compact agent timeline; dense events are spaced for readability'});svg.classList.add('maze-svg');
 const grid=el('g'),paths=el('g'),fileLayer=el('g',{'class':'file-connections'}),linkLayer=el('g',{'class':'message-connections'}),nodes=el('g'),labels=el('g',{'class':'fixed-agent-labels'}),ruler=el('g',{'class':'fixed-time-ruler'});
 ruler.append(el('rect',{x:0,y:0,width,height:42,fill:'white',stroke:'#eeeae4'}));svg.append(grid,paths,fileLayer,linkLayer,nodes,labels,ruler);
 const anchors=new Map(),cardAnchors=new Map(),rowHeadings=[],fileEntries=[];let y=42;
 function activate(node,label,callback){node.setAttribute('role','button');node.setAttribute('tabindex','0');node.setAttribute('aria-label',label);node.addEventListener('click',callback);node.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();callback();}});}
 function pack(list,top){
  const lanes=[],placed=[];
  for(const i of list.slice().sort((a,b)=>a.start-b.start)){
   const cx=x(i.start);let lane=lanes.findIndex(end=>end+44-.01<=cx);if(lane<0)lane=lanes.length;lanes[lane]=cx+100;
   placed.push({i,cx,cy:top+9+lane*78});
  }
  return{placed,bottom:top+Math.max(1,lanes.length)*78};
 }
 function card(p,calls,name){
  const {i,cx,cy}=p,w=100,h=60,isCall=i.track==='execution'&&!i.terminal;
  const statuses=(i.statuses||[]).map(s=>s.label),failed=isCall?(i.tools||[]).filter(t=>t.error).length:0;
  const warning=failed||i.error||i.statuses?.some(s=>s.tone==='warning'||s.tone==='error');
  const parts=String(i.label||'Record').split(' · '),kinds={model:'Model',file_read:'Read',file_list:'Search',file_write:'Write',file_delete:'Delete',execute:'Command',message_send:'Message',agent_delegate:'Delegate',wait:'Wait'};
  const title=i.cardTitle||(i.message?'Message '+(i.message.seq??i.message.id?.slice(0,4)??''):isCall?'Run '+(calls.indexOf(i)+1):kinds[i.cat]||parts[0]);
  const middle=i.message?(i.message.status||'Unknown'):isCall?(i.tools?.length||0)+(i.tools?.length===1?' tool':' tools'):parts.slice(1).join(' · ')||kinds[i.cat]||'Record';
  const status=i.message?((i.message.consumers?.length||0)+(i.message.consumers?.length===1?' recipient':' recipients')):failed?failed+(failed===1?' failure':' failures'):i.error?'Tool failed':statuses.includes('Model output truncated')?'Truncated':statuses.includes('Execution interrupted')?'Interrupted':statuses.includes('Message delivered after recovery')?'Recovered':statuses.includes('Completed')?'Completed':statuses[0]||'Unknown';
  const g=el('g',{'class':'record-node overview-node','data-event-id':i.e.event_id||'','aria-pressed':'false'});
  g.append(el('rect',{x:cx,y:cy,width:w,height:h,rx:6,fill:failed||i.error?'#fff0ee':warning?'#fff8e9':i.message?'#edf8f3':'white',stroke:failed||i.error?'#c5716b':warning?'#c79740':'#c9c4bb','stroke-width':1.2}));
  for(const [line,text]of [title,middle,status].entries())g.append(el('text',{x:cx+w/2,y:cy+16+line*18,'text-anchor':'middle','class':line===0?'overview-title':'overview-label',fill:line===2&&warning?'#a04a35':'#37352f'},lines(text,w-6,1)[0]||''));
  const objects=(i.tools||[]).map(t=>t.label).join(', ');
  const full=[name,title,i.message?String(i.preview||TraceModel.preview(i.message.body)).slice(0,180):isCall?objects.slice(0,180):i.label,statuses.join(' / '),'T+'+((i.start-origin)/1000).toFixed(3)+'s'].filter(Boolean).join(' · ');
  const mark=el('g',{'class':'selection-marker','aria-hidden':'true'});mark.append(el('circle',{cx:cx+w-3,cy:cy+3,r:8,fill:'#17685d'}),el('text',{x:cx+w-3,y:cy+7,'text-anchor':'middle',fill:'white'},'✓'));g.append(mark,el('title',{},full));activate(g,full,()=>onSelect(i));nodes.append(g);
  const anchor={start:{x:cx,y:cy+h/2},end:{x:cx+w,y:cy+h/2},node:g,label:name+' · '+title,rect:{x:cx,y:cy,width:w,height:h}};cardAnchors.set(i,anchor);
  if(i.message)anchors.set('msg:'+i.message.key,anchor);
  else if(isCall){anchors.set('inv:'+inv(i),anchor);g.dataset.invocation=i.e.invocation_id;g.dataset.run=i.e.run_id;}
 }
 for(const [index,key]of rows.entries()){
  if(key==='file-object'){
   const top=y,columns=Math.max(1,Math.floor((width-left-24)/188)),height=Math.ceil(files.length/columns)*78;
   for(const [n,{file,operations}]of files.entries()){
    const grouped=new Map();
    for(const op of operations){const anchor=cardAnchors.get(op)||anchors.get('inv:'+inv(op));if(!anchor)continue;if(!grouped.has(anchor))grouped.set(anchor,[]);grouped.get(anchor).push(op);}
    const groups=[...grouped].map(([anchor,operations])=>({anchor,operations}));
    const centers=groups.map(g=>g.anchor.rect.x+g.anchor.rect.width/2).sort((a,b)=>a-b),center=centers.length?centers[Math.floor(centers.length/2)]:left+100;
    const cx=files.length===1?Math.max(left+12,Math.min(center-78,width-176)):left+12+(n%columns)*188,cy=top+9+Math.floor(n/columns)*78,w=156,h=60,g=el('g',{'class':'file-object-node'});
    g.append(el('rect',{x:cx,y:cy,width:w,height:h,rx:6,fill:'#edf5fc',stroke:'#287cb9','stroke-width':1.5}));
    for(const [line,text]of [file.path.split('/').pop(),file.agents.length+' agents','Same path · no version'].entries())g.append(el('text',{x:cx+w/2,y:cy+16+line*18,'text-anchor':'middle','class':line?'overview-label':'overview-title',fill:'#215e8c'},lines(text,w-12,1)[0]));
    const title='File · '+file.path+'; grouped operations without an event time';g.append(el('title',{},title));activate(g,title,()=>o.onFileSelect(file,operations));nodes.append(g);
    fileEntries.push({file,groups,anchor:{node:g,rect:{x:cx,y:cy,width:w,height:h}}});
   }
   const heading=el('g');heading.append(el('text',{x:12,y:top+27,fill:'#215e8c','font-weight':700},'Files'),el('text',{x:12,y:top+48,fill:'#68625b','class':'overview-count'},files.length+' files'),el('text',{x:12,y:top+67,fill:'#68625b','class':'overview-count'},'Operations'));
   labels.append(el('rect',{x:0,y:top,width:left,height,fill:'white',stroke:'#eeeae4'}),heading);rowHeadings.push({node:heading,top,bottom:top+height,height:78});
   grid.append(el('rect',{x:left,y:top,width:width-left,height,fill:'#f7fbff'}),el('line',{x1:0,x2:width,y1:top+height,y2:top+height,stroke:'#e8e5e0'}));y+=height;continue;
  }
  const top=y,group=scale.visible.filter(i=>row(i)===key),calls=group.filter(i=>i.track==='execution'&&!i.terminal),stepLabels=[];
  const name=({human:'User',external:'External','system-message':'System messages',system:'System'}[key]||names[key]||key);
  const main=group.filter(i=>!['action','model'].includes(i.track)),layout=pack(main,top);
  for(const p of layout.placed)card(p,calls,name);y=layout.bottom;
  for(const call of calls.filter(i=>expanded.has(inv(i)))){
   const children=group.filter(i=>['action','model'].includes(i.track)&&inv(i)===inv(call));
   if(!children.length)continue;
   stepLabels.push(el('text',{x:12,y:y+20,fill:'#73518e','class':'overview-count'},'Run '+(calls.indexOf(call)+1)+' steps'));
   const childLayout=pack(children,y+22);for(const p of childLayout.placed)card(p,calls,name);y=childLayout.bottom;
   for(const failure of failureChains(call.tools||[])){
    const from=cardAnchors.get(failure.item),to=cardAnchors.get(failure.successful);if(!from||!to||from===to)continue;const a=from.end,b=to.start;
    const path=el('path',{d:'M '+a.x+' '+a.y+' C '+(a.x+25)+' '+a.y+', '+(b.x-25)+' '+b.y+', '+b.x+' '+b.y,fill:'none',stroke:'#b97770','stroke-width':1.5,'stroke-dasharray':'5 4'});
    path.append(el('title',{},'First successful tool call after the failure'));paths.append(path);
   }
  }
  const detached=group.filter(i=>['action','model'].includes(i.track)&&!calls.some(c=>inv(c)===inv(i)));
  if(detached.length){const p=pack(detached,main.length?y:top);for(const at of p.placed)card(at,calls,name);y=p.bottom;}
  const background=el('rect',{x:0,y:top,width:left,height:y-top,fill:'white',stroke:'#eeeae4'}),heading=el('g');labels.append(background,heading,...stepLabels);
  const laneColor=['#4778d8','#a665df','#25a5d9','#52b98e','#d959a0','#e18a45','#6969ce'][index%7];
  heading.append(el('rect',{x:4,y:top+13,width:3,height:45,rx:1.5,fill:laneColor}),el('text',{x:16,y:top+27,fill:'#273955','font-weight':700,...(name.length>11?{textLength:84,lengthAdjust:'spacingAndGlyphs'}:{})},name),el('text',{x:16,y:top+48,fill:'#8490a2','class':'overview-count'},calls.length?calls.length+(calls.length===1?' run':' runs'):group.length+(group.length===1?' record':' records')));
  const commands=items.filter(i=>key==='human'&&(i.rowGroup||i.e.agent_id)===key&&!i.message&&!['execution','action','model','state'].includes(i.track));
  if(commands.length){const text=el('text',{x:12,y:top+67,fill:'#73518e','class':'overview-count'},commands.length+' actions');activate(text,'View '+commands.length+' user actions',()=>onGroup(commands));heading.append(text);}
  rowHeadings.push({node:heading,top,bottom:y,height:78});
  grid.append(el('rect',{x:0,y:top,width,height:y-top,fill:index%2?'#fbfaf7':'#fff'}),el('line',{x1:0,x2:width,y1:y,y2:y,stroke:'#e8e5e0'}));
 }
 svg.setAttribute('height',y);
 for(const gap of scale.gaps){const a=x(gap.start),b=x(gap.end);grid.append(el('rect',{x:a,y:0,width:b-a,height:y,fill:'#eee9df',opacity:.55,'class':'folded-gap'}));ruler.append(el('text',{x:(a+b)/2,y:36,'text-anchor':'middle',fill:'#806c49','class':'gap-label'},'⋯ '+Math.round(gap.duration/1000)+'s'));}
 const ticks=Math.max(3,Math.floor(scale.span/150));
 for(let n=0;n<=ticks;n++){const xx=left+scale.span*n/ticks;grid.append(el('line',{x1:xx,x2:xx,y1:0,y2:y,stroke:'#efede9'}));ruler.append(el('text',{x:xx,y:18,fill:'#57534e','text-anchor':n===ticks?'end':'start'},((scale.at(n/ticks)-origin)/1000).toFixed(3).replace(/\.?0+$/,'')+'s'));}
 const corner=el('g');corner.append(el('rect',{x:0,y:0,width:left,height:42,fill:'white',stroke:'#eeeae4'}),el('text',{x:12,y:25,fill:'#5c554d'},'Relative time'));ruler.append(corner);container.replaceChildren(svg);
 scene={svg,x,origin,end,scale,anchors,linkLayer,labels,ruler,corner,rowHeadings,recordAnchors:cardAnchors,fileLayer,fileEntries};drawFileLinks(o.onFileSelect);return scene;
}
function scroll(left,top=0){if(!scene)return;for(const h of scene.rowHeadings)h.node.setAttribute('transform','translate(0 '+Math.max(0,Math.min(top+42-h.top,h.bottom-h.top-h.height))+')');scene.labels.setAttribute('transform','translate('+left+' 0)');scene.ruler.setAttribute('transform','translate(0 '+top+')');scene.corner.setAttribute('transform','translate('+left+' 0)');}
function seek(){/* No replay mode; positions always reflect the complete recorded trace. */}
// Route through the spaces between cards; never force vertical neighbors through side ports.
function messageRoute(a,b,rects,lane=0){
 const center=r=>({x:r.x+r.width/2+Math.min(lane*12,r.width/2-10),y:r.y+r.height/2+lane*4}),A=center(a),B=center(b),pad=12+lane*6,candidates=[];
 const simplify=points=>points.filter((p,n)=>!n||p.x!==points[n-1].x||p.y!==points[n-1].y).filter((p,n,list)=>!n||n===list.length-1||!((list[n-1].x===p.x&&p.x===list[n+1].x)||(list[n-1].y===p.y&&p.y===list[n+1].y)));
 const add=points=>candidates.push(simplify(points));
 if(A.y===B.y){
  const direction=Math.sign(B.x-A.x)||1,start={x:direction>0?a.x+a.width:a.x,y:A.y},end={x:direction>0?b.x:b.x+b.width,y:B.y};
  add([start,end]);
  for(const y of [Math.min(a.y,b.y)-9,Math.max(a.y+a.height,b.y+b.height)+9])add([start,{x:start.x+direction*12,y:start.y},{x:start.x+direction*12,y},{x:end.x-direction*12,y},{x:end.x-direction*12,y:end.y},end]);
 }else{
  const down=B.y>A.y,start={x:A.x,y:down?a.y+a.height:a.y},end={x:B.x,y:down?b.y:b.y+b.height};
  const lo=Math.max(a.x,b.x)+8,hi=Math.min(a.x+a.width,b.x+b.width)-8;
  if(lo<=hi){const x=Math.max(lo,Math.min(hi,A.x));add([{x,y:start.y},{x,y:end.y}]);}
  const sy=start.y+(down?9:-9),ty=end.y+(down?-9:9);
  add([start,{x:start.x,y:sy},{x:end.x,y:sy},end]);
  add([start,{x:start.x,y:ty},{x:end.x,y:ty},end]);
  for(const x of [...new Set(rects.flatMap(r=>[r.x-pad,r.x+r.width+pad]))].filter(x=>x>=112))add([start,{x:start.x,y:sy},{x,y:sy},{x,y:ty},{x:end.x,y:ty},end]);
 }
 const blocked=points=>points.slice(1).some((q,n)=>rects.some(r=>{
  const p=points[n],margin=r===a||r===b?0:4,l=r.x-margin,t=r.y-margin,right=r.x+r.width+margin,bottom=r.y+r.height+margin;
  return p.x===q.x?p.x>l+.01&&p.x<right-.01&&Math.max(p.y,q.y)>t+.01&&Math.min(p.y,q.y)<bottom-.01:p.y>t+.01&&p.y<bottom-.01&&Math.max(p.x,q.x)>l+.01&&Math.min(p.x,q.x)<right-.01;
 }));
 const score=points=>points.slice(1).reduce((v,q,n)=>v+Math.abs(q.x-points[n].x)+Math.abs(q.y-points[n].y),0)+points.length*8;
 return candidates.filter(p=>!blocked(p)).sort((a,b)=>score(a)-score(b))[0]||candidates.at(-1);
}
function roundedRoute(points){
 let d='M '+points[0].x+' '+points[0].y;
 for(let n=1;n<points.length-1;n++){
  const a=points[n-1],b=points[n],c=points[n+1],before=Math.hypot(b.x-a.x,b.y-a.y),after=Math.hypot(c.x-b.x,c.y-b.y),r=Math.min(4,before/2,after/2);
  d+=' L '+(b.x-(b.x-a.x)/before*r)+' '+(b.y-(b.y-a.y)/before*r)+' Q '+b.x+' '+b.y+' '+(b.x+(c.x-b.x)/after*r)+' '+(b.y+(c.y-b.y)/after*r);
 }
 const last=points.at(-1);return d+' L '+last.x+' '+last.y;
}
function drawFileLinks(onSelect){
 const rects=[...scene.recordAnchors.values()].map(a=>a.rect).concat(scene.fileEntries.map(f=>f.anchor.rect)),badges=[],badgeNodes=[];
 for(const {file,groups,anchor:hub}of scene.fileEntries)for(const {anchor,operations}of groups){
  const counts=new Map();for(const op of operations){const label=TraceModel.fileOperationLabel(op);counts.set(label,(counts.get(label)||0)+1);}
  const label=[...counts].map(([name,count])=>name+(count>1?' ×'+count:'')).join(' / '),title=label+' · '+file.path+' (same-path association, file version not verified)';
  const points=messageRoute(anchor.rect,hub.rect,rects),d=roundedRoute(points);
  const path=el('path',{d,fill:'none',stroke:'#287cb9','stroke-width':1.8,'stroke-dasharray':'6 4','stroke-linecap':'round','class':'file-link'});path.append(el('title',{},title));scene.fileLayer.append(path);anchor.node.setAttribute('data-file-linked','true');
  const hit=el('path',{d,fill:'none',stroke:'transparent','stroke-width':12,role:'button',tabindex:0,'aria-label':title,'class':'file-link-hit'});
  hit.addEventListener('click',()=>onSelect(file,operations));hit.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();onSelect(file,operations);}});scene.fileLayer.append(hit);
  const w=Math.max(42,[...label].reduce((n,c)=>n+(/[^\x00-\xff]/.test(c)?12:7),0)+12),h=16,candidates=[];
  for(let n=1;n<points.length;n++){const a=points[n-1],b=points[n],x=(a.x+b.x)/2,y=(a.y+b.y)/2;if(a.y===b.y&&Math.abs(a.x-b.x)>w+8)candidates.unshift({x:x-w/2,y:y-h/2,width:w,height:h});else if(a.x===b.x){candidates.push({x:x+8,y:y-h/2,width:w,height:h},{x:x-w-8,y:y-h/2,width:w,height:h});}}
  const badge=candidates.find(a=>a.x>=112&&!rects.concat(badges).some(b=>a.x<b.x+b.width+2&&a.x+a.width>b.x-2&&a.y<b.y+b.height+1&&a.y+a.height>b.y-1));
  if(badge){badges.push(badge);const g=el('g',{'class':'file-link-label',role:'button',tabindex:0,'aria-label':title});g.append(el('rect',{...badge,rx:4,fill:'white',stroke:'#a9cde7'}),el('text',{x:badge.x+w/2,y:badge.y+12,'text-anchor':'middle',fill:'#215e8c'},label));g.addEventListener('click',()=>onSelect(file,operations));g.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();onSelect(file,operations);}});badgeNodes.push(g);}
 }
 scene.fileLayer.append(...badgeNodes);
}
// Selection is separate from message participation. Collapsed tools mark their execution.
function markSelection(items){
 if(!scene)return[];const chosen=new Set(),{anchors,recordAnchors}=scene;
 const add=anchor=>{if(anchor)chosen.add(anchor);};
 const record=i=>recordAnchors.get(i)||(['action','model'].includes(i.track)?anchors.get('inv:'+JSON.stringify([i.e.run_id,i.e.invocation_id])):null);
 for(const i of items){
  if(i.link){
   const l=i.link;add(anchors.get('msg:'+l.message_key));
   add(anchors.get('inv:'+JSON.stringify(i.edgeLeg==='publication'?[l.source_run_id,l.source_invocation_id]:[l.target_run_id,l.target_invocation_id])));
  }else if(i.track==='file-association'){
   add(scene.fileEntries.find(entry=>entry.file.key===i.file.key)?.anchor);
   for(const op of i.operations)add(record(op));
  }else add(record(i));
 }
 for(const anchor of [...recordAnchors.values(),...scene.fileEntries.map(entry=>entry.anchor)]){
  const on=chosen.has(anchor);anchor.node.setAttribute('data-selected',String(on));anchor.node.setAttribute('data-link-focus',String(on&&items.some(i=>i.link)));anchor.node.setAttribute('aria-pressed',String(on));
 }
 return [...chosen];
}
function drawLinks(links,onSelect,activeLinkIds=null){
 if(!scene)return{hidden:links.length};const {svg,anchors,linkLayer:layer}=scene;layer.replaceChildren();
 for(const n of svg.querySelectorAll('.record-node'))n.setAttribute('data-linked','false');
 if(!links.length)return{hidden:0};
 const seen=new Set(),hits=[],pulses=[],rects=[...scene.recordAnchors.values()].map(a=>a.rect).concat(scene.fileEntries.map(f=>f.anchor.rect)),lanes=new Map([...new Set(links.map(l=>l.message_key))].map((key,n)=>[key,n%3]));let hidden=0;
 function connect(a,b,key,label,link,leg='context'){
  if(!a||!b||seen.has(key))return;seen.add(key);
  const route=messageRoute(a.rect,b.rect,rects,lanes.get(link.message_key)),d=roundedRoute(route);
  const active=activeLinkIds===null||activeLinkIds.has(link.link_id),path=el('path',{d,fill:'none',stroke:'#75609f','stroke-width':1.7,'stroke-linecap':'round','stroke-linejoin':'round','class':'message-link','data-message-id':link.message_id,'data-active':String(active)});
  path.append(el('title',{},label));layer.append(path);
  const pulse=el('circle',{cx:0,cy:0,r:3.5,'class':'handoff-flow','data-active':String(active),role:'button',tabindex:0,'aria-label':label});
  pulse.append(el('animateMotion',{path:d,dur:'5s',repeatCount:'indefinite'}));pulse.addEventListener('click',()=>onSelect(link,leg));pulse.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();onSelect(link,leg);}});pulses.push(pulse);
  const landing=route.at(-1);layer.append(el('circle',{cx:landing.x,cy:landing.y,r:3,'class':'handoff-landing','aria-hidden':'true'}));
  const hit=el('path',{d,fill:'none',stroke:'transparent','stroke-width':12,'aria-hidden':'true','class':'message-link-hit','data-edge-leg':leg});
  hit.addEventListener('click',()=>onSelect(link,leg));hit.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();onSelect(link,leg);}});
  const end=route.at(-1),before=route.at(-2),distance=Math.hypot(end.x-before.x,end.y-before.y),offset=Math.min(9,distance/2),cx=end.x+(before.x-end.x)/distance*offset,cy=end.y+(before.y-end.y)/distance*offset;
  const handle=el('rect',{x:cx-6,y:cy-6,width:12,height:12,fill:'transparent',role:'button',tabindex:0,'aria-label':label,'class':'message-link-handle','data-edge-leg':leg});
  handle.addEventListener('click',()=>onSelect(link,leg));handle.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();onSelect(link,leg);}});
  hits.push({node:hit,handle,length:route.slice(1).reduce((sum,p,n)=>sum+Math.abs(p.x-route[n].x)+Math.abs(p.y-route[n].y),0)});
 }
 for(const l of links){
  const source=anchors.get('inv:'+JSON.stringify([l.source_run_id,l.source_invocation_id])),message=anchors.get('msg:'+l.message_key),target=anchors.get('inv:'+JSON.stringify([l.target_run_id,l.target_invocation_id]));
  if(!message||!target||l.source_invocation_id&&!source)hidden++;
  if(activeLinkIds===null||activeLinkIds.has(l.link_id))for(const a of [source,message,target])if(a)a.node.setAttribute('data-linked','true');
  if(source&&message)connect(source,message,'source:'+l.message_key,'Published message #'+(l.evidence?.included_record?.seq??l.message_id)+' (see message card for delivery time)',l,'publication');
  if(message&&target)connect(message,target,l.link_id,'Message #'+(l.evidence?.included_record?.seq??l.message_id)+' → '+target.label+' (included in context)'+(l.partial?' (partial)':''),l);
 }
 // Short branches stay clickable where several message routes share a trunk.
 for(const hit of hits.sort((a,b)=>b.length-a.length))layer.append(hit.node);
 for(const hit of hits)layer.append(hit.handle);
 layer.append(...pulses);
 return{hidden};
}
root.MazeTimeline={render,seek,failureChains,drawLinks,markSelection,timeScale,timelineAxis,scroll,messageRoute};if(typeof module!=='undefined')module.exports=root.MazeTimeline;
})(typeof globalThis!=='undefined'?globalThis:this);
