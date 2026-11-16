/* The old no-arrow contract is replaced by selected, evidence-backed message paths. */
const assert=require('node:assert/strict');
class Element{
 constructor(tag){this.tag=tag;this.attrs={};this.children=[];this.dataset={};this.style={};this.parent=null;this.clientWidth=1000;this.classes=new Set();this.classList={add:c=>this.classes.add(c)};}
 setAttribute(k,v){this.attrs[k]=String(v);}getAttribute(k){return this.attrs[k];}
 append(...nodes){for(const n of nodes){n.parent=this;this.children.push(n);}}replaceChildren(...nodes){this.children=[];this.append(...nodes);}addEventListener(){}
 remove(){if(this.parent)this.parent.children=this.parent.children.filter(n=>n!==this);}
 querySelectorAll(sel){const result=[];for(const c of this.children){const matches=sel[0]==='.'?(c.classes.has(sel.slice(1))||(c.attrs.class||'').split(' ').includes(sel.slice(1))):c.tag===sel;if(matches)result.push(c);result.push(...c.querySelectorAll(sel));}return result;}
 querySelector(s){return this.querySelectorAll(s)[0]||null;}
}
global.document={createElementNS:(_,tag)=>new Element(tag)};
global.MazeCore=require('./vendor/dsh-maze-core.js');global.TraceModel=require('./trace-model.js');
const R=require('./maze-renderer.js'),container=new Element('div');
const call=(agent,inv,start,stop)=>({e:{agent_id:agent,run_id:'r',invocation_id:inv,data:{}},track:'execution',cat:'execute',label:'Agent 执行',start,stop,tools:[],nativeSteps:[],statuses:[],events:[]});
const msg={e:{agent_id:'a',run_id:'r',event_id:'m',data:{}},track:'message',cat:'message_send',label:'消息',start:25,stop:25,message:{key:'m'},statuses:[]};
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
