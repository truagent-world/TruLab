/* The old no-arrow contract is replaced by selected, evidence-backed message paths. */
const assert=require('node:assert/strict');
class Element{
 constructor(tag){this.tag=tag;this.attrs={};this.children=[];this.dataset={};this.style={};this.parent=null;this.clientWidth=1000;this.classes=new Set();this.classList={add:c=>this.classes.add(c)};}
 setAttribute(k,v){this.attrs[k]=String(v);}getAttribute(k){return this.attrs[k];}
 append(...nodes){for(const n of nodes){n.parent=this;this.children.push(n);}}replaceChildren(...nodes){this.children=[];this.append(...nodes);}addEventListener(type,fn){(this.handlers??={})[type]=fn;}
 remove(){if(this.parent)this.parent.children=this.parent.children.filter(n=>n!==this);}
 querySelectorAll(sel){const result=[];for(const c of this.children){const matches=sel[0]==='.'?(c.classes.has(sel.slice(1))||(c.attrs.class||'').split(' ').includes(sel.slice(1))):c.tag===sel;if(matches)result.push(c);result.push(...c.querySelectorAll(sel));}return result;}
 querySelector(s){return this.querySelectorAll(s)[0]||null;}
}
global.document={createElementNS:(_,tag)=>new Element(tag)};
global.MazeCore=require('./vendor/dsh-maze-core.js');global.TraceModel=require('./trace-model.js');
const R=require('./maze-renderer.js'),container=new Element('div');
const call=(agent,inv,start,stop)=>({e:{agent_id:agent,run_id:'r',invocation_id:inv,data:{}},track:'execution',cat:'execute',label:'Agent execution',start,stop,tools:[],nativeSteps:[],statuses:[],events:[]});
const msg={e:{agent_id:'a',run_id:'r',event_id:'m',data:{}},track:'message',cat:'message_send',label:'Message',start:25,stop:25,message:{key:'m'},statuses:[]};
const items=[call('a','a',0,20),msg,call('b','b',30,45),call('c','c',40,55)];
const links=['b','c'].map(t=>({link_id:t,message_key:'m',message_id:'m',source_run_id:'r',source_invocation_id:'a',target_run_id:'r',target_invocation_id:t}));
const render=list=>R.render({container,items:list,expanded:new Set(),origin:0,end:100,names:{a:'A',b:'B',c:'C'},onSelect(){},onGroup(){},onExpand(){},showSystem:true});
render(items);assert.equal(container.querySelectorAll('.message-link').length,0,'no all-to-all edges by default');
assert.equal(R.drawLinks(links,()=>{}).hidden,0);
assert.equal(container.querySelectorAll('.message-link').length,3,'one producer leg and two recorded consumers');
const geometry=container.querySelectorAll('.message-link').map(n=>n.attrs.d).join();
container.clientWidth=2000;render(items);R.drawLinks(links,()=>{});assert.notEqual(container.querySelectorAll('.message-link').map(n=>n.attrs.d).join(),geometry,'zoom recomputes endpoints');
render(items.filter(i=>i.e.agent_id!=='c'));assert.equal(R.drawLinks(links,()=>{}).hidden,1,'filtered target reported rather than guessed');
R.drawLinks([],()=>{});assert.equal(container.querySelectorAll('.message-link').length,0);
console.log('PASS: selected message branching, producer dedup, hidden endpoints, zoom alignment, clear selection');

render(items);
const cards=container.querySelectorAll('.record-node');
const rects=cards.map(n=>n.children[0].attrs);
for(let a=0;a<rects.length;a++)for(let b=a+1;b<rects.length;b++){
 const A=rects[a],B=rects[b];
 assert(!(Number(A.x)<Number(B.x)+Number(B.width)&&Number(B.x)<Number(A.x)+Number(A.width)&&Number(A.y)<Number(B.y)+Number(B.height)&&Number(B.y)<Number(A.y)+Number(A.height)),'readable cards must not overlap');
}
const allText=container.querySelectorAll('text').map(n=>n.textContent).join(' ');
assert(allText.includes('Run 1'));assert(allText.includes('0 tools'));
const scale=R.timeScale([{start:100000,stop:200000,track:'execution'},{start:600000,stop:650000,track:'execution'}],0,1000000,true);
assert.equal(scale.gaps.length,3);
assert(scale.span<1000000);
for(const t of [0,100000,123456,200000,300000,600000,800000,1000000])assert(Math.abs(scale.at(scale.fraction(t))-t)<.001,'compact axis preserves and inverts timestamps');
assert(!scale.gaps.some(g=>g.start<200000&&g.end>100000),'active execution intervals are never compressed');
assert.equal(R.timeScale([],0,1000000,false).span,1000000);
console.log('PASS: non-overlapping typed cards, compact interval boundaries and reversible timestamps');

container.clientWidth=1200;
render(items);
assert(Number(container.querySelector('svg').getAttribute('height'))<=400);
assert.equal(container.querySelectorAll('.record-node').length,4,'compact timeline keeps every execution and message');
for(const node of container.querySelectorAll('.record-node')){assert.equal(Number(node.children[0].attrs.width),100);assert.equal(Number(node.children[0].attrs.height),60);}
assert.equal(R.drawLinks(links,()=>{}).hidden,0);assert.equal(container.querySelectorAll('.message-link').length,3);
console.log('PASS: compact timeline retains overview-sized nodes, every record and clickable message endpoints');

const denseCalls=[call('a','x',1000,1001),call('a','y',1002,1003),call('a','z',1004,1005)];
const rawDense=JSON.stringify(denseCalls),axis=R.timelineAxis(denseCalls,denseCalls,new Set(),0,2000,false,1200);
for(let n=1;n<denseCalls.length;n++)assert((axis.fraction(denseCalls[n].start)-axis.fraction(denseCalls[n-1].start))*axis.span>=144-.001,'dense calls retain card width plus 44px space');
for(const t of [0,1000,1001,1002,1005,2000])assert(Math.abs(axis.at(axis.fraction(t))-t)<.001);
assert.equal(JSON.stringify(denseCalls),rawDense);
const parent=call('a','parent',0,10000),children=Array.from({length:20},(_,n)=>({...call('a','parent',n*2+1,n*2+2),track:'action',label:'Read · file'+n}));
const collapsed=R.timelineAxis([parent,...children],[parent,...children],new Set(),0,10000,true,1200);
const expandedAxis=R.timelineAxis([parent,...children],[parent,...children],new Set([JSON.stringify(['r','parent'])]),0,10000,true,1200);
assert(expandedAxis.width>collapsed.width+2000,'expanding many tools lengthens the axis instead of squeezing cards');
assert.equal(expandedAxis.visible.length,21);
render(items);R.scroll(400,120);
assert.equal(container.querySelector('.fixed-agent-labels').getAttribute('transform'),'translate(400 0)');
assert.equal(container.querySelector('.fixed-time-ruler').getAttribute('transform'),'translate(0 120)');
console.log('PASS: compact axis grows with dense events, preserves timestamps, spaces cards and pins labels while dragging');

// Closely aligned records must use top/bottom ports; skipped rows must route around cards.
const box=(x,y)=>({x,y,width:100,height:60});
const top=box(150,50),middle=box(150,128),lower=box(150,206),bottom=box(150,284),far=box(450,128);
assert.deepEqual(R.messageRoute(top,middle,[top,middle]),[{x:200,y:110},{x:200,y:128}]);
assert.deepEqual(R.messageRoute(top,box(294,50),[top]),[{x:250,y:80},{x:294,y:80}]);
const obstacles=[top,middle,lower,bottom,far];
for(const [a,b]of [[bottom,top],[lower,top],[top,far],[bottom,far]]){
 const points=R.messageRoute(a,b,obstacles);
 for(let n=1;n<points.length;n++){
  const p=points[n-1],q=points[n];assert(p.x===q.x||p.y===q.y,'routes use clean horizontal/vertical segments');
  for(const r of obstacles)assert(!(p.x===q.x?p.x>r.x&&p.x<r.x+r.width&&Math.max(p.y,q.y)>r.y&&Math.min(p.y,q.y)<r.y+r.height:p.y>r.y&&p.y<r.y+r.height&&Math.max(p.x,q.x)>r.x&&Math.min(p.x,q.x)<r.x+r.width),'route must not pass through any card');
 }
}
console.log('PASS: side-by-side and vertical ports, skipped rows and multi-agent paths avoid card interiors');

// One shared-file hub, with one labelled association per participating execution.
const sharedCalls=[call('a','file-a',10,20),call('b','file-b',30,40),call('c','file-c',50,60)];
const sharedOps=sharedCalls.map((parent,n)=>({...parent,e:{...parent.e,event_id:'op'+n,data:{name:['write','read','edit'][n]}},track:'action',cat:n===1?'file_read':'file_write',end:{},error:n===2,start:parent.start+1,label:['Write','Read','Edit'][n]}));
const sharedFile={key:'shared',path:'/shared/report.md',agents:['a','b','c'],operations:sharedOps};
const sharedItems=[...sharedCalls,...sharedOps],original=JSON.stringify(sharedItems);
R.render({container,items:sharedItems,expanded:new Set(),origin:0,end:100,names:{a:'A',b:'B',c:'C'},files:[sharedFile],onSelect(){},onFileSelect(){}});
assert.equal(container.querySelectorAll('.file-object-node').length,1);
assert.equal(container.querySelectorAll('.file-link').length,3,'shared file is a hub, not an all-to-all agent mesh');
for(const path of container.querySelectorAll('.file-link')){assert.equal(path.attrs.stroke,'#287cb9');assert.equal(path.attrs['stroke-dasharray'],'6 4');assert(!path.attrs['marker-end'],'shared paths do not imply data/version direction');}
const fileText=container.querySelectorAll('.file-link-label').flatMap(g=>g.querySelectorAll('text').map(n=>n.textContent)).join(' ');
assert(fileText.includes('Write')&&fileText.includes('Read')&&fileText.includes('Edit failed'));
R.drawLinks([],()=>{});assert.equal(container.querySelectorAll('.file-link').length,3,'message selection does not erase file associations');
assert.equal(JSON.stringify(sharedItems),original);
R.render({container,items:sharedItems.filter(i=>i.e.agent_id!=='b'),origin:0,end:100,names:{},files:[sharedFile],onSelect(){},onFileSelect(){}});
assert.equal(container.querySelectorAll('.file-link').length,2,'filtered operations do not leave phantom endpoints');
render(items);const selectedLegs=[];R.drawLinks(links,(_l,leg)=>selectedLegs.push(leg));
const hits=container.querySelectorAll('.message-link-hit');hits.find(n=>n.attrs['data-edge-leg']==='publication').handlers.click();hits.find(n=>n.attrs['data-edge-leg']==='context').handlers.click();
assert.deepEqual(selectedLegs,['publication','context'],'each message segment reports its own pair of endpoints');
console.log('PASS: shared-file hub, read/write/failure labels, filtered endpoints, immutable records and distinct message legs');

for(const h of container.querySelectorAll(".message-link-handle")){assert(Number(h.attrs.width)>=12&&Number(h.attrs.height)>=12,"even straight and short arrows have a nonzero click target");}

const secondFile={...sharedFile,key:'shared-2',path:'/shared/other.md'};
R.render({container,items:sharedItems,origin:0,end:100,names:{},files:[sharedFile,secondFile],onSelect(){},onFileSelect(){}});
const fileNodes=container.querySelectorAll('.file-object-node');
assert.equal(fileNodes.length,2);assert.equal(container.querySelectorAll('.file-link').length,6,'every shared file retains every participating endpoint');
const [f1,f2]=fileNodes.map(n=>n.children[0].attrs);
assert(Number(f1.x)+Number(f1.width)<=Number(f2.x)||Number(f1.y)+Number(f1.height)<=Number(f2.y),'file summary cards do not overlap');
assert.equal(JSON.stringify(sharedItems),original,'all-file rendering leaves original trace records unchanged');
console.log('PASS: multiple independent file hubs, complete associations and non-overlapping summaries');

// A selected group is not the set of endpoints participating in its message links.
render(items);R.drawLinks(links,()=>{});let marked=R.markSelection([items[2]]);
assert.equal(marked.length,1);assert.equal(marked[0].node.attrs['data-selected'],'true');
assert.equal(container.querySelectorAll('.record-node').filter(n=>n.attrs['data-selected']==='true').length,1);
assert(container.querySelectorAll('.record-node').some(n=>n.attrs['data-linked']==='true'&&n.attrs['data-selected']==='false'));
R.markSelection([items[0],items[2]]);assert.equal(container.querySelectorAll('.record-node').filter(n=>n.attrs['aria-pressed']==='true').length,2);
R.markSelection([]);assert(container.querySelectorAll('.record-node').every(n=>n.attrs['aria-pressed']==='false'));
R.render({container,items:sharedItems,origin:0,end:100,names:{},onSelect(){}});
assert.equal(R.markSelection([sharedOps[0],sharedOps[0],sharedOps[1]]).length,2,'collapsed tools map to distinct containing executions, without duplicates');
R.render({container,items:sharedItems,expanded:new Set([JSON.stringify(['r','file-a'])]),origin:0,end:100,names:{},onSelect(){}});
assert.equal(R.markSelection([sharedOps[0]])[0].node.attrs['data-event-id'],'op0','an expanded tool is selected directly');
const taskState={...sharedCalls[0],track:'state',cat:'state',label:'Task state',start:18,stop:18,e:{...sharedCalls[0].e,event_id:'task-done'}};
let stateScene=R.render({container,items:[...sharedItems,taskState],origin:0,end:100,names:{},onSelect(){}});assert(!stateScene.recordAnchors.has(taskState));
stateScene=R.render({container,items:[...sharedItems,taskState],revealed:[taskState],origin:0,end:100,names:{},onSelect(){}});
assert(stateScene.recordAnchors.has(taskState));assert.equal(R.markSelection([taskState])[0].node.attrs['data-event-id'],'task-done');
assert.equal(JSON.stringify(sharedItems),original);
console.log('PASS: explicit selection differs from linked endpoints, grouped selections, collapsed/expanded tool mapping and revealed task states');
