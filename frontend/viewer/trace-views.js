// The same time scale positions executions, operations and both ends of a handoff.
(function(root){
'use strict';
const labels = {message:'Message',read:'Read',write:'Write',rejected:'Rejected',tool:'Tool',failed:'Failed',event:'Event',model:'Model'};
const invocation = i => JSON.stringify([i.e.run_id,i.e.invocation_id]);
const agent = i => i.agentId || i.e.agent_id || i.rowGroup || 'system';
function kind(i) {
  if (i.message) return 'message';
  if (i.e.type === 'message.submit_failed' || i.e.type === 'operation.failed') return 'failed';
  if (i.track === 'model') return 'model';
  if (i.track === 'action' || ['world.tool_called','resource.service_called'].includes(i.e.type)) {
    const service = ['resource.service_called','world.tool_called'].includes(i.e.type);
    if (i.error || i.e.data?.ok === false) return service ? 'rejected' : 'failed';
    if (['file_read','file_list'].includes(i.cat)) return 'read';
    if (['file_write','file_delete'].includes(i.cat)) return 'write';
    return 'tool';
  }
  if (i.track === 'state' || i.track === 'configuration' || i.track === 'interaction' || i.e.type === 'scenario.event_fired') return 'event';
  return null;
}
function svg(tag,props={},text) {
  const node=document.createElementNS('http://www.w3.org/2000/svg',tag);
  for (const [k,v] of Object.entries(props)) node.setAttribute(k,v);
  if (text!=null) node.textContent=text;
  return node;
}
function icon(type) {
  const g=svg('g',{class:'metro-icon '+type});
  if (type==='message') g.append(svg('rect',{x:-4.5,y:-4.5,width:9,height:9,rx:1.6,transform:'rotate(45)'}));
  else if (type==='model') g.append(svg('path',{d:'M-5 0 L-2.5 -4.5 H2.5 L5 0 L2.5 4.5 H-2.5 Z'}));
  else if (type==='tool') g.append(svg('rect',{x:-4.5,y:-4.5,width:9,height:9,rx:2}));
  else if (type==='event') g.append(svg('path',{d:'M0 -6 L6 5 H-6 Z'}));
  else {
    const error=type==='rejected'||type==='failed';
    g.append(svg('circle',{r:error?6:type==='read'?4.3:5}));
    if (error) g.append(svg('path',{d:type==='failed'?'M-2.4 -2.4 L2.4 2.4 M-2.4 2.4 L2.4 -2.4':'M-3 0 H3',stroke:'white','stroke-width':1.8}));
  }
  return g;
}
function action(node,label,fn) {
  node.setAttribute('role','button');
  node.setAttribute('tabindex',0);
  node.setAttribute('aria-label',label);
  node.append(svg('title',{},label));
  node.addEventListener('click',fn);
  node.addEventListener('keydown',e=>{
    if (e.key==='Enter'||e.key===' ') {e.preventDefault();fn();}
  });
}
// Group nearby like marks only within one invocation. Keep distinct kinds on separate tracks.
function pack(records,x) {
  const last=new Map(),marks=[],ends=[];
  for (const i of records) {
    const type=kind(i),px=x(i.start),key=JSON.stringify([type,invocation(i)]);
    const prior=last.get(key);
    if (prior && px-prior.x<(records.length>30 && type!=='message'?50:17)) {prior.items.push(i);continue;}
    let line=ends.findIndex(end=>px-end>=17);
    if (line<0) line=ends.length;
    ends[line]=px;
    const mark={x:px,line,type,items:[i]};
    marks.push(mark);
    last.set(key,mark);
  }
  return {marks,lines:Math.max(1,ends.length)};
}
const seconds=ms=>Number((ms/1000).toFixed(3))+'s';
function renderMetro(container,{items,links=[],files=[],names={},origin,end,zoom=1,presentation,
                               onSelect,onGroupSelect,onLinkSelect,onFileSelect}) {
  const previous=container.querySelector('.metro-scroll');
  const left=previous?.scrollLeft||0,top=previous?.scrollTop||0;
  container.replaceChildren();
  const rows=new Map(), external=presentation?.external;
  const note=i=>presentation?.notes?.[i.e.event_id]?.title;
  const fallbackNames=new Map([['human',external||'User'],['external',external||'External'],['system','System'],['system-message','System']]);
  const name=id=>Object.hasOwn(names,id)?names[id]:fallbackNames.get(id)||id;
  const ordered=items.filter(i=>Number.isFinite(i.start)).sort((a,b)=>a.start-b.start);
  for (const i of ordered) {
    const call=i.track==='execution'&&!i.terminal;
    if (!call&&!kind(i)) continue;
    const id=agent(i);
    if (!rows.has(id)) rows.set(id,{id,calls:[],points:[]});
    rows.get(id)[call?'calls':'points'].push(i);
  }
  if (!rows.size) {
    container.textContent='No activity matches these filters.';
    return null;
  }
  const order=['human','external',...(presentation?.agents||[])];
  const rank=id=>order.includes(id)?order.indexOf(id):order.length;
  const lanes=[...rows.values()].sort((a,b)=>rank(a.id)-rank(b.id));
  const span=Math.max(1,end-origin),available=container.clientWidth;
  const inset=available<640?118:166, gutter=available<640?12:26;
  const width=Math.round(Math.max(560,available-inset-gutter*2-28)*zoom);
  const x=t=>Math.max(0,Math.min(1,(t-origin)/span))*width;
  let bottom=43;
  const anchors=new Map(),entries=new Map(),messages=new Map(),types=new Set();
  for (const row of lanes) {
    const {marks,lines}=pack(row.points,x);
    row.marks=marks;
    row.top=bottom;
    row.height=64+16*(lines-1);
    row.y=bottom+39+8*(lines-1);
    bottom+=row.height;
    for (const call of row.calls) {
      const p={x:x(call.start),y:row.y,item:call};
      anchors.set(call,p);
      entries.set(invocation(call),p);
    }
    for (const m of marks) {
      m.y=row.y+16*(m.line%2 ? -Math.ceil(m.line/2) : m.line/2)+(lines%2 ? 0 : 8);
      types.add(m.type);
      for (const i of m.items) {
        anchors.set(i,m);
        if (i.message) messages.set(i.message.key,m);
      }
    }
  }
  const hubs=files.map(file=>({file,ops:file.operations.filter(i=>anchors.has(i))})).filter(h=>h.ops.length);
  const height=bottom+1+hubs.length*36;
  const scroll=document.createElement('div');
  scroll.className='metro-scroll';
  const axis=svg('svg',{class:'metro-names',width:inset,height,'aria-hidden':true});
  const plot=svg('svg',{class:'metro-svg',width:width+28,height,role:'group','aria-label':'Agent activity by elapsed time'});
  const chart=svg('g',{transform:'translate(14 0)'});
  const bars=svg('g'),paths=svg('g'),points=svg('g');
  const controls=[];
  const rule=y=>svg('line',{class:'metro-rule',x1:0,x2:inset,y1:y,y2:y});
  axis.append(svg('text',{class:'metro-time',y:28},'Time'));
  const raw=span/Math.max(2,Math.round(width/145)),unit=10**Math.floor(Math.log10(raw));
  const step=[1,1.5,2,2.5,3,4,5,6,10].map(n=>n*unit).find(n=>n>=raw)||unit*10;
  const ticks=[0];
  for (let t=step;t<span && x(origin+t)<width-62;t+=step) ticks.push(t);
  ticks.push(span);
  for (const t of ticks) {
    const px=x(origin+t);
    chart.append(svg('line',{class:'metro-gridline',x1:px,x2:px,y1:43,y2:bottom}),
      svg('text',{class:'metro-time',x:px,y:28,'text-anchor':t===span?'end':'middle'},seconds(t)));
  }
  function bind(node,records,label) {
    action(node,label,()=>records.length===1?onSelect(records[0]):onGroupSelect(records,label));
    controls.push({node,records});
  }
  for (const row of lanes) {
    const title=String(name(row.id)),limit=Math.floor((inset-10)/7.6);
    const text=svg('text',{class:'metro-name',y:row.top+row.height/2+5},title.length>limit?title.slice(0,limit-1)+'…':title);
    text.append(svg('title',{},title));
    axis.append(text,rule(row.top+row.height));
    chart.append(svg('line',{class:'metro-rule',x1:-14,x2:width,y1:row.top+row.height,y2:row.top+row.height}));
    for (const [idx,call] of row.calls.entries()) {
      const start=x(call.start),known=Number.isFinite(call.stop),w=known?Math.max(1,x(call.stop)-start):0;
      const duration=known?seconds(Math.round((call.stop-call.start)/100)*100 || call.stop-call.start):'End time unknown';
      const caption=note(call)||duration;
      const bar=svg('g',{class:'metro-call',transform:'translate('+start+' '+row.y+')'});
      bind(bar,[call],[title,note(call),seconds(call.start-origin),duration].filter(Boolean).join(' · '));
      if (known) {
        const h=row.height-40;
        bar.append(svg('rect',{class:'metro-bar',y:-h/2,width:w,height:h,rx:Math.min(7,w/2)}),
          svg('path',{class:'metro-baseline',d:'M0 0 H'+w}));
      } else bar.append(svg('path',{class:'metro-unknown',d:'M0 -10 V10'}));
      bar.append(svg('rect',{fill:'transparent',x:-2,y:-14,width:Math.max(10,w+4),height:28}));
      const space=(row.calls[idx+1]?x(row.calls[idx+1].start):width)-start;
      if (space>caption.length*7+5 && (note(call)||w>38))
        bar.append(svg('text',{class:'metro-caption',y:row.top+19-row.y},caption));
      bars.append(bar);
    }
    for (const m of row.marks) {
      const i=m.items[0],n=m.items.length;
      const label=n>1?n+' × '+labels[m.type]:note(i)||i.e.data?.op||i.label||labels[m.type];
      const g=svg('g',{class:'metro-point',transform:'translate('+m.x+' '+m.y+')'});
      const time=seconds(i.start-origin)+(n>1?' – '+seconds(m.items[n-1].start-origin):'');
      bind(g,m.items,[title,time,labels[m.type],label].join(' · '));
      g.append(svg('circle',{r:8,fill:'transparent'}));
      if (n>1) g.append(svg('circle',{class:'metro-cluster',r:7.4}));
      g.append(icon(m.type));
      if (external && !i.e.agent_id && i.message && presentation.request && m.x+presentation.request.length*8<width)
        g.append(svg('text',{class:'metro-request',x:12,y:5},presentation.request));
      points.append(g);
    }
  }
  const routes=[];
  for (const link of links) {
    const a=messages.get(link.message_key),b=entries.get(JSON.stringify([link.target_run_id,link.target_invocation_id]));
    if (!a||!b||link.source_agent_id===link.target_agent_id) continue;
    const mid=(a.y+b.y)/2;
    const path=svg('g',{class:'metro-link'});
    const d='M'+a.x+' '+a.y+' C'+a.x+' '+mid+' '+b.x+' '+mid+' '+b.x+' '+b.y;
    path.append(svg('path',{class:'metro-line',d}),svg('path',{class:'metro-hit',d}));
    action(path,'Message to '+name(link.target_agent_id)+' · '+seconds(b.item.start-origin),()=>onLinkSelect(link));
    routes.push({path,link});
    paths.append(path);
  }
  hubs.forEach(({file,ops},idx)=>{
    const y=bottom+22+36*idx;
    const px=ops.reduce((total,i)=>total+anchors.get(i).x,0)/ops.length;
    const hub=svg('g',{class:'metro-file'});
    const label=file.path.split('/').pop();
    for (const p of new Set(ops.map(i=>anchors.get(i))))
      hub.append(svg('path',{d:'M'+p.x+' '+p.y+' L'+px+' '+y,class:'metro-file-line'}));
    hub.append(svg('text',{x:px,y:y+4,'text-anchor':px<100?'start':px>width-100?'end':'middle'},label.length>28?label.slice(0,25)+'…':label));
    action(hub,file.path,()=>onFileSelect(file,ops));
    paths.append(hub);
  });
  chart.append(bars,paths,points);
  plot.append(chart);
  scroll.append(axis,plot);
  const legend=document.createElement('div');
  legend.className='metro-key';
  for (const [type,label] of Object.entries(labels)) {
    if (!types.has(type)) continue;
    const item=document.createElement('span'),sample=svg('svg',{width:18,height:18,viewBox:'-9 -9 18 18','aria-hidden':true});
    sample.append(icon(type));item.append(sample,label);legend.append(item);
  }
  container.append(scroll,legend);
  scroll.scrollLeft=left;scroll.scrollTop=top;
  return function highlight(selection,visibleLinks,activeIds) {
    const chosen=new Set(selection),ids=new Set(visibleLinks.map(l=>l.link_id));
    for (const {node,records} of controls)
      node.setAttribute('aria-pressed',String(records.some(i=>chosen.has(i))));
    let shown=0;
    for (const {link,path} of routes) {
      const visible=ids.has(link.link_id);
      path.style.display=visible?'':'none';
      path.classList.toggle('muted',!!activeIds?.size&&!activeIds.has(link.link_id));
      if (visible) shown++;
    }
    return {hidden:ids.size-shown};
  };
}
root.TraceViews={renderMetro,kind,pack};
if (typeof module!=='undefined') module.exports=root.TraceViews;
})(typeof globalThis!=='undefined'?globalThis:this);
